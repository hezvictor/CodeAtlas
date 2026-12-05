"""引用持久化/读取与检索重排的补充测试。"""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest

from app.citations import citation_sources, persist_citations, validate_citations
from app.models import (
    Citation,
    Conversation,
    Document,
    DocumentChunk,
    DocumentJob,
    DocumentVersion,
    Message,
    User,
)
from app.retrieval import RankedChunk, rerank_chunks, rerank_chunks_async

pytestmark = pytest.mark.integration


async def _seed_document(session, user_id) -> tuple[Document, DocumentVersion, list[DocumentChunk]]:
    document = Document(user_id=user_id, title="算法笔记", filename="notes.md", kind="material")
    session.add(document)
    await session.flush()

    version = DocumentVersion(
        document_id=document.id, version_no=1, original_filename="notes.md", mime_type="text/markdown",
        extension=".md", sha256=uuid.uuid4().hex, object_key=f"tests/{uuid.uuid4().hex}.md",
        status="indexed", indexed_at=datetime.now(UTC),
    )
    session.add(version)
    await session.flush()

    job = DocumentJob(document_version_id=version.id, stage="indexed", status="completed")
    session.add(job)
    await session.flush()
    version.active_index_job_id = job.id
    document.current_version_id = version.id

    chunks = []
    for ordinal, content in enumerate(["第一个切片内容", "第二个切片内容", "第三个切片内容"]):
        chunk = DocumentChunk(
            document_version_id=version.id, index_job_id=job.id, ordinal=ordinal, content=content,
            content_hash=hashlib.sha256(content.encode()).hexdigest(), token_count=1,
            locator={"ordinal": ordinal},
        )
        session.add(chunk)
        chunks.append(chunk)
    await session.commit()
    return document, version, chunks


async def _seed_conversation(session, user_id) -> tuple[Conversation, Message]:
    conversation = Conversation(user_id=user_id, title="引用测试", mode="normal")
    session.add(conversation)
    await session.flush()
    message = Message(conversation_id=conversation.id, role="assistant", content="回答")
    session.add(message)
    await session.commit()
    return conversation, message


async def _new_user(session) -> User:
    user = User(email=f"cite-{uuid.uuid4().hex[:10]}@example.com", nickname="c", password_hash="x")
    session.add(user)
    await session.commit()
    return user


class TestValidateCitations:
    def test_unknown_identifier_is_removed_and_known_kept(self):
        """不在白名单里的切片 ID 必须从正文删除，合法引用原样保留。"""
        allowed = {"known-id"}

        cleaned, valid = validate_citations("结论 [cite:known-id] 与 [cite:evil-id]。", allowed)

        assert cleaned == "结论 [cite:known-id] 与 。"
        assert valid == ["known-id"]


class TestPersistCitations:
    async def test_metadata_snapshots_cover_all_resolution_paths(self, session):
        """三种来源都要落快照：已带元数据、按 version 补查、查不到文档。"""
        user = await _new_user(session)
        document, version, chunks = await _seed_document(session, user.id)
        _, message = await _seed_conversation(session, user.id)

        retrieved = [
            RankedChunk(
                chunk_id=chunks[0].id, content="第一个切片内容", score=0.9,
                document_id=None, document_version_id=None, locator={"ordinal": 0},
            ),
            RankedChunk(
                chunk_id=chunks[1].id, content="第二个切片内容", score=0.8,
                document_id=None, document_version_id=version.id, locator={"ordinal": 1},
            ),
            RankedChunk(
                chunk_id=chunks[2].id, content="第三个切片内容", score=0.7,
                document_id=None, document_version_id=uuid.uuid4(), locator={"ordinal": 2},
            ),
        ]
        text = (
            f"[cite:{chunks[0].id}] [cite:{chunks[1].id}] [cite:{chunks[2].id}]"
            " [cite:not-allowed]"
        )

        cleaned, records = await persist_citations(session, message.id, text, retrieved)
        await session.commit()

        assert "not-allowed" not in cleaned
        assert len(records) == 3
        assert [record.rank for record in records] == [1, 2, 3]
        assert records[0].document_id_snapshot is None
        assert records[0].document_title_snapshot is None
        assert records[0].quote == "第一个切片内容"

        assert records[1].document_id_snapshot == document.id
        assert records[1].document_title_snapshot == document.title
        assert records[1].original_filename_snapshot == version.original_filename
        assert records[1].document_kind_snapshot == "material"

        assert records[2].document_id_snapshot is None
        assert records[2].document_title_snapshot is None
        assert records[2].original_filename_snapshot is None


class TestCitationSources:
    async def test_rows_join_document_metadata(self, session):
        """能关联到文档时返回真实标题/文件名/kind，且 source_deleted 为 False。"""
        user = await _new_user(session)
        document, version, chunks = await _seed_document(session, user.id)
        conversation, message = await _seed_conversation(session, user.id)
        session.add(
            Citation(
                message_id=message.id, chunk_id=chunks[0].id, chunk_id_snapshot=chunks[0].id,
                quote="第一个切片内容", score=0.9, rank=1, locator={"ordinal": 0},
            )
        )
        await session.commit()

        rows = await citation_sources(session, message.id, conversation.id, user.id)

        assert len(rows) == 1
        assert rows[0]["document_id"] == document.id
        assert rows[0]["document_title"] == document.title
        assert rows[0]["original_filename"] == version.original_filename
        assert rows[0]["kind"] == "material"
        assert rows[0]["source_deleted"] is False
        assert rows[0]["citation_marker"] == f"[cite:{chunks[0].id}]"

    async def test_deleted_document_falls_back_to_snapshots(self, session):
        """文档删除后仍返回快照，并标记 source_deleted。"""
        user = await _new_user(session)
        document, _, chunks = await _seed_document(session, user.id)
        conversation, message = await _seed_conversation(session, user.id)
        document.deleted_at = datetime.now(UTC)
        session.add(
            Citation(
                message_id=message.id, chunk_id=None, chunk_id_snapshot=uuid.uuid4(),
                quote="快照引用", score=0.5, rank=1,
                document_title_snapshot="旧标题", original_filename_snapshot="old.md",
                document_kind_snapshot="code", locator={},
            )
        )
        await session.commit()

        rows = await citation_sources(session, message.id, conversation.id, user.id)

        assert rows[0]["document_title"] == "旧标题"
        assert rows[0]["original_filename"] == "old.md"
        assert rows[0]["kind"] == "code"
        assert rows[0]["source_deleted"] is True


class TestRerankHelpers:
    def test_sync_rerank_falls_back_on_missing_input_and_errors(self):
        chunks = [RankedChunk(chunk_id=uuid.uuid4(), content="a", score=1.0)]

        assert rerank_chunks("q", chunks) is chunks
        assert rerank_chunks("q", []) == []
        assert rerank_chunks("q", chunks, lambda query, items: []) is chunks

        def boom(query, items):
            raise RuntimeError("down")

        assert rerank_chunks("q", chunks, boom) is chunks

    def test_sync_rerank_returns_provider_result(self):
        first = RankedChunk(chunk_id=uuid.uuid4(), content="a", score=1.0)
        second = RankedChunk(chunk_id=uuid.uuid4(), content="b", score=2.0)

        result = rerank_chunks("q", [first, second], lambda query, items: list(reversed(items)))

        assert result == [second, first]

    async def test_async_rerank_awaits_awaitable_provider(self):
        first = RankedChunk(chunk_id=uuid.uuid4(), content="a", score=1.0)
        second = RankedChunk(chunk_id=uuid.uuid4(), content="b", score=2.0)

        async def provider(query, items):
            return list(reversed(items))

        assert await rerank_chunks_async("q", [first, second], provider) == [second, first]

    async def test_async_rerank_falls_back_on_empty_result(self):
        chunks = [RankedChunk(chunk_id=uuid.uuid4(), content="a", score=1.0)]

        assert await rerank_chunks_async("q", chunks, lambda query, items: []) is chunks

    async def test_async_rerank_without_provider(self):
        chunks = [RankedChunk(chunk_id=uuid.uuid4(), content="a", score=1.0)]

        assert await rerank_chunks_async("q", chunks) is chunks
        assert await rerank_chunks_async("q", []) == []
