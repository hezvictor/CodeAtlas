"""retrieval_service、document_lifecycle 与 model_configs 服务层补充测试。"""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import get_settings
from app.models import (
    Citation,
    Conversation,
    Document,
    DocumentChunk,
    DocumentJob,
    DocumentVersion,
    Message,
    ModelConfig,
    User,
)
from app.rag.tokenizer import searchable_text
from app.retrieval import RankedChunk
from app.services import document_lifecycle, model_configs, retrieval_service

pytestmark = pytest.mark.integration

DIMENSIONS = get_settings().embedding_dimensions
VECTOR = [1.0] + [0.0] * (DIMENSIONS - 1)


class FakeEmbedding:
    def __init__(self):
        self.queries: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return VECTOR


async def _user(session, name="doc") -> User:
    user = User(
        email=f"{name}-{uuid.uuid4().hex[:10]}@example.com",
        nickname=name,
        password_hash="x",
    )
    session.add(user)
    await session.flush()
    return user


async def _indexed_document(session, user_id, contents, kind="material"):
    document = Document(user_id=user_id, title="doc", filename="a.md", kind=kind)
    session.add(document)
    await session.flush()

    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        original_filename="a.md",
        mime_type="text/markdown",
        extension=".md",
        sha256=uuid.uuid4().hex,
        object_key=f"tests/{uuid.uuid4().hex}.md",
        status="indexed",
    )
    session.add(version)
    await session.flush()

    job = DocumentJob(document_version_id=version.id, stage="indexed", status="completed")
    session.add(job)
    await session.flush()

    version.active_index_job_id = job.id
    document.current_version_id = version.id
    for ordinal, content in enumerate(contents):
        session.add(
            DocumentChunk(
                document_version_id=version.id,
                index_job_id=job.id,
                ordinal=ordinal,
                content=content,
                content_hash=hashlib.sha256(content.encode()).hexdigest(),
                token_count=len(content.split()),
                locator={"line_start": ordinal + 1},
                embedding=VECTOR,
                search_vector=func.to_tsvector("simple", searchable_text("doc", None, content)),
            )
        )
    await session.commit()
    return document, version, job


class TestRetrievalHelpers:
    async def test_pool_size_counts_authorized_chunks(self, session):
        user = await _user(session)
        await _indexed_document(session, user.id, ["one", "two", "three"])

        assert await retrieval_service.pool_size(session, user.id, "material") == 3
        assert await retrieval_service.pool_size(session, user.id, "code") == 0

    async def test_enrich_documents_returns_early_without_version_ids(self, session):
        chunk = RankedChunk(uuid.uuid4(), "content", 0.1, document_version_id=None)

        result = await retrieval_service.enrich_documents(session, [chunk])

        assert result == [chunk]
        assert result[0].document_title is None

    async def test_enrich_documents_leaves_unknown_versions_untouched(self, session):
        missing = RankedChunk(uuid.uuid4(), "content", 0.1, document_version_id=uuid.uuid4())

        result = await retrieval_service.enrich_documents(session, [missing])

        assert result == [missing]
        assert result[0].kind == "material"

    async def test_enrich_documents_attaches_metadata(self, session):
        user = await _user(session)
        _document, version, _job = await _indexed_document(session, user.id, ["content"])
        row = await session.scalar(
            select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
        )
        chunk = RankedChunk(row.id, row.content, 0.1, document_version_id=version.id)

        result = await retrieval_service.enrich_documents(session, [chunk])

        assert result[0].document_id == _document.id
        assert result[0].document_title == "doc"
        assert result[0].file_name == "a.md"
        assert result[0].kind == "material"

    async def test_retrieve_returns_empty_without_indexed_chunks(self, session):
        user = await _user(session)

        results = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "algorithm", embedding_provider=FakeEmbedding()
        )

        assert results == []

    async def test_read_context_returns_empty_for_unknown_chunk(self, session):
        user = await _user(session)
        await _indexed_document(session, user.id, ["content"])

        context = await retrieval_service.read_context(
            session, user.id, "material", str(uuid.uuid4())
        )

        assert context == []

    async def test_read_context_includes_neighbours(self, session):
        user = await _user(session)
        _document, version, job = await _indexed_document(
            session, user.id, ["first", "second", "third"]
        )
        middle = await session.scalar(
            select(DocumentChunk).where(
                DocumentChunk.document_version_id == version.id,
                DocumentChunk.ordinal == 1,
            )
        )

        context = await retrieval_service.read_context(
            session, user.id, "material", str(middle.id)
        )

        assert len(context) == 1
        assert "first" in context[0].context_content
        assert "third" in context[0].context_content

    async def test_retrieve_handles_query_without_lexemes(self, session):
        user = await _user(session)
        await _indexed_document(session, user.id, ["algorithm guide"])
        provider = FakeEmbedding()

        results = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "!!!", limit=5, embedding_provider=provider
        )

        assert provider.queries == ["!!!"]
        assert [item.content for item in results] == ["algorithm guide"]
        assert results[0].context_content is not None

    async def test_retrieve_without_neighbor_context_keeps_plain_content(
        self, session, monkeypatch
    ):
        user = await _user(session)
        await _indexed_document(session, user.id, ["algorithm guide"])

        async def _no_neighbors(*args, **kwargs):
            return []

        monkeypatch.setattr(retrieval_service, "read_context", _no_neighbors)

        results = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "algorithm",
            limit=5, embedding_provider=FakeEmbedding(),
        )

        assert results
        assert all(item.context_content is None for item in results)


class TestDocumentLifecycle:
    async def test_archive_chunk_citations_fills_snapshots(self, session):
        user = await _user(session)
        document, version, job = await _indexed_document(session, user.id, ["content"])
        chunk = await session.scalar(
            select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
        )
        conversation = Conversation(user_id=user.id, title="c")
        session.add(conversation)
        await session.flush()
        message = Message(conversation_id=conversation.id, role="assistant", content="x")
        session.add(message)
        await session.flush()
        citation = Citation(message_id=message.id, chunk_id=chunk.id, quote="q")
        session.add(citation)
        await session.commit()

        await document_lifecycle.archive_chunk_citations(
            session, DocumentChunk.id == chunk.id
        )

        assert citation.chunk_id_snapshot == chunk.id
        assert citation.document_id_snapshot == document.id
        assert citation.document_title_snapshot == "doc"
        assert citation.original_filename_snapshot == "a.md"
        assert citation.document_kind_snapshot == "material"

    async def test_purge_chunks_archives_then_deletes(self, session):
        user = await _user(session)
        _document, version, _job = await _indexed_document(session, user.id, ["content"])
        chunk = await session.scalar(
            select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
        )
        conversation = Conversation(user_id=user.id, title="c")
        session.add(conversation)
        await session.flush()
        message = Message(conversation_id=conversation.id, role="assistant", content="x")
        session.add(message)
        await session.flush()
        citation = Citation(message_id=message.id, chunk_id=chunk.id, quote="q")
        session.add(citation)
        await session.commit()

        await document_lifecycle.purge_chunks(
            session, DocumentChunk.document_version_id == version.id
        )
        await session.commit()

        assert citation.chunk_id_snapshot == chunk.id
        remaining = await session.scalars(
            select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
        )
        assert remaining.all() == []

    async def test_mark_document_deleted_missing_document_is_noop(self, session):
        assert await document_lifecycle.mark_document_deleted(session, uuid.uuid4()) is None

    async def test_mark_document_deleted_cleans_versions_and_jobs(self, session):
        user = await _user(session)
        document, version, _job = await _indexed_document(session, user.id, ["content"])
        active = DocumentJob(
            document_version_id=version.id, stage="indexing", status="queued"
        )
        session.add(active)
        await session.commit()

        await document_lifecycle.mark_document_deleted(session, document.id)
        await session.refresh(document)
        await session.refresh(version)
        await session.refresh(active)

        assert document.deleted_at is not None
        assert document.current_version_id is None
        assert document.cleanup_status == "pending"
        assert document.cleanup_error is None
        assert version.cleanup_pending is True
        assert active.status == "cancelled"
        assert active.finished_at is not None
        assert active.locked_at is None
        assert active.locked_by is None

    async def test_mark_document_deleted_keeps_first_deletion_time(self, session):
        user = await _user(session)
        document, _version, _job = await _indexed_document(session, user.id, ["content"])
        first = datetime(2026, 1, 1, tzinfo=UTC)
        document.deleted_at = first
        await session.commit()

        await document_lifecycle.mark_document_deleted(session, document.id)
        await session.refresh(document)

        assert document.deleted_at == first


def _model_config(user, *, kind="chat", enabled=False, status_value="verified") -> ModelConfig:
    return ModelConfig(
        user_id=user.id,
        kind=kind,
        name="card",
        base_url="https://api.example.com/v1",
        model_name="m",
        api_key_ciphertext="cipher",
        api_key_nonce="nonce",
        enabled=enabled,
        status=status_value,
    )


class TestModelConfigs:
    async def test_get_active_model_config_is_scoped_and_enabled(self, session):
        user = await _user(session)
        other = await _user(session)
        active = _model_config(user, enabled=True)
        disabled = _model_config(user)
        session.add_all([active, disabled, _model_config(other, enabled=True)])
        await session.commit()

        found = await model_configs.get_active_model_config(session, user.id, "chat")

        assert found is not None
        assert found.id == active.id
        assert await model_configs.get_active_model_config(session, user.id, "embedding") is None

    async def test_require_active_chat_config_rejects_missing_card(self, session):
        user = await _user(session)

        with pytest.raises(HTTPException) as error:
            await model_configs.require_active_chat_config(session, user.id)

        assert error.value.status_code == 409
        assert "请先在模型配置中启用一个聊天模型" in str(error.value.detail)

    async def test_require_active_chat_config_rejects_unverified_card(self, session):
        user = await _user(session)
        session.add(_model_config(user, enabled=True, status_value="unverified"))
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await model_configs.require_active_chat_config(session, user.id)

        assert error.value.status_code == 409
        assert "尚未通过连接测试" in str(error.value.detail)

    @pytest.mark.parametrize("status_value", ["verified", "unsupported"])
    async def test_require_active_chat_config_accepts_ready_statuses(
        self, session, status_value
    ):
        user = await _user(session)
        config = _model_config(user, enabled=True, status_value=status_value)
        session.add(config)
        await session.commit()

        found = await model_configs.require_active_chat_config(session, user.id)

        assert found.id == config.id
        assert found.status == status_value
