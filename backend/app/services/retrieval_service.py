from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Document, DocumentChunk, DocumentVersion
from ..providers.embedding import UserEmbeddingProvider
from ..rag.tokenizer import tsquery
from ..retrieval import RankedChunk, assemble_neighbor_context, rerank_chunks_async, rrf_merge


def authorized_chunks(user_id, kind: str):
    """Chunks of one knowledge bucket that may be read by this user."""
    return select(DocumentChunk).join(DocumentVersion, DocumentChunk.document_version_id == DocumentVersion.id).join(Document, DocumentVersion.document_id == Document.id).where(
        Document.user_id == user_id, Document.kind == kind, Document.deleted_at.is_(None),
        DocumentVersion.status == "indexed", Document.current_version_id == DocumentVersion.id,
        DocumentChunk.index_job_id.is_not_distinct_from(DocumentVersion.active_index_job_id),
    )


def ranked(row):
    return RankedChunk(row.id, row.content, 0.0, row.locator, "knowledge", row.document_version_id, row.ordinal, kind="material")


async def pool_size(session: AsyncSession, user_id: UUID, kind: str) -> int:
    return int(await session.scalar(select(func.count()).select_from(authorized_chunks(user_id, kind).subquery())) or 0)


async def enrich_documents(session: AsyncSession, chunks: list[RankedChunk]) -> list[RankedChunk]:
    """Attach document identity/title/filename to ranked chunks (one query)."""
    version_ids = {chunk.document_version_id for chunk in chunks if chunk.document_version_id}
    if not version_ids:
        return chunks
    rows = (await session.execute(
        select(DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.original_filename, Document.title, Document.kind)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.id.in_(version_ids))
    )).all()
    metadata = {row[0]: row[1:] for row in rows}
    for chunk in chunks:
        found = metadata.get(chunk.document_version_id) if chunk.document_version_id else None
        if found:
            chunk.document_id, chunk.file_name, chunk.document_title, chunk.kind = found
    return chunks


async def read_context(session, user_id, kind, evidence_id, radius=1):
    anchor = await session.scalar(authorized_chunks(user_id, kind).where(DocumentChunk.id == UUID(evidence_id)))
    if not anchor:
        return []
    neighbors = list((await session.scalars(authorized_chunks(user_id, kind).where(
        DocumentChunk.document_version_id == anchor.document_version_id,
        DocumentChunk.ordinal.between(max(0, anchor.ordinal - radius), anchor.ordinal + radius),
    ).order_by(DocumentChunk.ordinal))).all())
    result = ranked(anchor)
    result.context_content = assemble_neighbor_context(result, [ranked(row) for row in neighbors])
    return [result]


async def retrieve_chunks(session: AsyncSession, user_id: UUID, kind: str, query: str, limit=10,
                          embedding_provider=None, queries=None, reranker=None):
    if not await session.scalar(authorized_chunks(user_id, kind).limit(1)):
        return []
    keyword, vector = [], []
    provider = embedding_provider or UserEmbeddingProvider(session, user_id)
    for search_query in list(dict.fromkeys([query, *(queries or [])]))[:3]:
        lexemes = tsquery(search_query)
        if lexemes:
            ts_query = func.to_tsquery("simple", lexemes)
            rows = (await session.scalars(authorized_chunks(user_id, kind).where(
                DocumentChunk.search_vector.op("@@")(ts_query)
            ).order_by(func.ts_rank_cd(DocumentChunk.search_vector, ts_query).desc()).limit(limit * 2))).all()
            keyword.extend(ranked(row) for row in rows)
        query_vector = await provider.embed_query(search_query)
        rows = (await session.scalars(authorized_chunks(user_id, kind).where(DocumentChunk.embedding.is_not(None))
                                    .order_by(DocumentChunk.embedding.cosine_distance(query_vector)).limit(limit * 2))).all()
        vector.extend(ranked(row) for row in rows)
    selected = (await rerank_chunks_async(query, rrf_merge(keyword, vector, min(limit * 2, 20)), reranker))[:limit]
    for item in selected:
        item.kind = kind
        neighbors = await read_context(session, user_id, kind, str(item.chunk_id))
        if neighbors:
            item.context_content = neighbors[0].prompt_content
    return await enrich_documents(session, selected)
