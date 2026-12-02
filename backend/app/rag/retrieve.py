"""Pool-aware retrieval with a deterministic fallback chain."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from ..retrieval import RankedChunk
from ..services.retrieval_service import retrieve_chunks


@dataclass
class PoolOutcome:
    chunks: list[RankedChunk] = field(default_factory=list)
    candidates: int = 0
    reranked: bool = False
    fallback: str = "none"
    status: str = "ok"


def limit_per_document(chunks: list[RankedChunk], cap: int) -> list[RankedChunk]:
    """Keep at most ``cap`` chunks per document so one long file cannot fill the context."""
    if cap <= 0:
        return chunks
    counts: dict[object, int] = {}
    kept: list[RankedChunk] = []
    for chunk in chunks:
        key = chunk.document_id or chunk.document_version_id
        if counts.get(key, 0) >= cap:
            continue
        counts[key] = counts.get(key, 0) + 1
        kept.append(chunk)
    return kept


async def retrieve_pool(
    session: AsyncSession,
    user_id,
    kind: str,
    queries: list[str],
    *,
    limit: int,
    candidate_limit: int,
    per_document: int,
    embedding_provider=None,
    reranker=None,
    fallback: list[str] | None = None,
) -> PoolOutcome:
    if not queries:
        return PoolOutcome(status="no_hit")
    try:
        chunks = await retrieve_chunks(
            session, user_id, kind, queries[0], limit=candidate_limit,
            embedding_provider=embedding_provider, queries=queries[1:], reranker=reranker,
        )
    except Exception:
        return PoolOutcome(status="failed")
    candidates = len(chunks)
    fallback_used = "none"
    if not chunks and fallback:
        try:
            chunks = await retrieve_chunks(
                session, user_id, kind, fallback[0], limit=candidate_limit,
                embedding_provider=embedding_provider, queries=fallback[1:], reranker=None,
            )
            fallback_used = "problem_query"
            candidates = len(chunks)
        except Exception:
            return PoolOutcome(status="failed", reranked=bool(reranker), fallback="problem_query")
    chunks = limit_per_document(chunks, per_document)[:limit]
    return PoolOutcome(
        chunks=chunks,
        candidates=candidates,
        reranked=bool(reranker),
        fallback=fallback_used,
        status="ok" if chunks else "no_hit",
    )
