"""文档处理任务与清理任务的补充测试（真实数据库 + 真实 MinIO）。"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from botocore.exceptions import BotoCoreError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Document, DocumentChunk, DocumentJob, DocumentVersion, ModelConfig, User
from app.security.provider_credentials import encrypt_secret
from app.storage.s3 import S3Storage
from app.tasks import document_tasks

pytestmark = pytest.mark.integration

DIMENSIONS = get_settings().embedding_dimensions


class FakeEmbeddingProvider:
    """替身向量服务：返回固定维度的零向量。"""

    def __init__(self, session, user_id):
        self.session = session
        self.user_id = user_id

    async def embed_documents(self, texts):
        return [[0.0] * DIMENSIONS for _ in texts]


class NoneVectorEmbeddingProvider(FakeEmbeddingProvider):
    """写入空向量，用来验证索引完整性检查。"""

    async def embed_documents(self, texts):
        return [None for _ in texts]


async def _seed(session, *, content: bytes = b"# Title\n\nhello world", extension: str = ".md",
                mime_type: str = "text/markdown", with_embedding_config: bool = True,
                object_exists: bool = True, available_at: datetime | None = None,
                version_status: str = "uploaded", current_version: bool = False):
    """铺一条待处理文档链，返回 (user, document, version, job)。"""
    user = User(email=f"task-e-{uuid.uuid4().hex[:10]}@example.com", nickname="t", password_hash="x")
    session.add(user)
    await session.flush()

    if with_embedding_config:
        encrypted = encrypt_secret("sk-embedding-key")
        session.add(
            ModelConfig(
                user_id=user.id, kind="embedding", name="embedding",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model_name="text-embedding-v3", api_key_ciphertext=encrypted.ciphertext,
                api_key_nonce=encrypted.nonce, enabled=True, status="verified",
            )
        )

    document = Document(user_id=user.id, title="doc", filename=f"a{extension}", kind="material")
    session.add(document)
    await session.flush()

    key = f"tests/{uuid.uuid4().hex}{extension}"
    version = DocumentVersion(
        document_id=document.id, version_no=1, original_filename=f"a{extension}",
        mime_type=mime_type, extension=extension, sha256=uuid.uuid4().hex,
        object_key=key, status=version_status,
    )
    session.add(version)
    await session.flush()

    if object_exists:
        await S3Storage().put_bytes(key, content, mime_type)
    if current_version:
        document.current_version_id = version.id

    job = DocumentJob(
        document_version_id=version.id, stage="parsing", status="queued",
        available_at=available_at or (datetime.now(UTC) - timedelta(seconds=1)),
    )
    session.add(job)
    await session.commit()
    return user, document, version, job


class TestProcessDocumentEdgeCases:
    async def test_job_scheduled_in_future_is_deferred(self, session):
        """未到可执行时间的任务不能被提前处理。"""
        _, _, _, job = await _seed(session, available_at=datetime.now(UTC) + timedelta(hours=1))

        result = await document_tasks.process_document(None, str(job.id))

        assert result == {"status": "deferred", "job_id": str(job.id)}
        await session.refresh(job)
        assert job.status == "queued"

    async def test_missing_version_returns_missing(self, session):
        """任务指向的版本已被删除时返回 missing，而不是抛数据库错误。"""
        _, _, _, job = await _seed(session)
        original_get = AsyncSession.get

        async def fake_get(self, entity, ident, **kwargs):
            if entity is DocumentVersion:
                return None
            return await original_get(self, entity, ident, **kwargs)

        with patch.object(AsyncSession, "get", fake_get):
            result = await document_tasks.process_document(None, str(job.id))

        assert result == {"status": "missing", "job_id": str(job.id)}

    async def test_text_over_limit_fails(self, session, monkeypatch):
        """抽取文本超过配置上限时给出可读错误并失败。"""
        _, _, _, job = await _seed(session)
        settings = get_settings().model_copy(update={"max_extracted_text_chars": 1})
        monkeypatch.setattr(document_tasks, "get_settings", lambda: settings)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        assert job.error_code == "INVALID_DOCUMENT"
        assert "提取文本超出处理长度限制" in (job.error_message or "")

    async def test_no_indexable_chunks_fails(self, session, monkeypatch):
        """切块结果为空时必须失败，不能把空文档标记成已索引。"""
        _, _, _, job = await _seed(session)
        monkeypatch.setattr(document_tasks, "chunk_document", lambda parsed: [])
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        assert "无法提取可索引文本" in (job.error_message or "")

    async def test_incomplete_embeddings_fail(self, session, monkeypatch):
        """向量数量与切块数量不一致时索引不能启用。"""
        _, _, _, job = await _seed(session)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", NoneVectorEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        assert "向量数据不完整" in (job.error_message or "")
        assert (
            await session.scalars(select(DocumentChunk).where(DocumentChunk.index_job_id == job.id))
        ).all() == []

    async def test_reindexing_current_version_keeps_single_version(self, session, monkeypatch):
        """当前版本原地重建时不重复写 extracted_text，最终仍成功索引。"""
        _, document, version, job = await _seed(session, current_version=True)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "indexed"
        await session.refresh(version)
        await session.refresh(document)
        assert version.status == "indexed"
        assert version.extracted_text is not None
        assert document.current_version_id == version.id

    async def test_indexed_version_status_is_not_downgraded(self, session, monkeypatch):
        """已索引版本重新处理时，_stage 不能把状态改回 parsing。"""
        _, _, version, job = await _seed(session, version_status="indexed")
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "indexed"
        await session.refresh(version)
        assert version.status == "indexed"

    async def test_new_version_marks_previous_version_for_cleanup(self, session, monkeypatch):
        """新版本索引成功时旧版本标记为待清理，文档清理状态置 pending。"""
        _, document, version, job = await _seed(session)
        old = DocumentVersion(
            document_id=document.id, version_no=0, original_filename="old.md",
            mime_type="text/markdown", extension=".md", sha256=uuid.uuid4().hex,
            object_key=f"tests/{uuid.uuid4().hex}.md", status="indexed",
        )
        session.add(old)
        await session.flush()
        document.current_version_id = old.id
        await session.commit()
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "indexed"
        await session.refresh(old)
        await session.refresh(document)
        assert old.cleanup_pending is True
        assert document.current_version_id == version.id
        assert document.cleanup_status == "pending"


class TestProcessDocumentFailureRecovery:
    async def test_retryable_error_on_current_version_does_not_change_status(self, session, monkeypatch):
        """当前版本遇到可重试故障时只重新排队，不把版本状态改成 retry_wait。"""
        _, _, version, job = await _seed(session, object_exists=False, current_version=True)

        class BrokenStorage:
            async def get_bytes(self, key):
                raise BotoCoreError()

        monkeypatch.setattr(document_tasks, "S3Storage", BrokenStorage)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "retry_scheduled"
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "queued"
        assert version.status == "parsing"

    async def test_permanent_error_on_current_version_keeps_version_status(self, session):
        """当前版本遇到永久错误时任务失败，但版本状态不被改成 failed。"""
        _, _, version, job = await _seed(session, object_exists=False, current_version=True)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "failed"
        assert version.status == "parsing"

    async def test_checkpoint_after_storage_fetch_cancels_stale_job(self, session, monkeypatch):
        """任务在解析前被别人取消（状态变化）时，checkpoint 必须停止处理。"""
        _, _, _, job = await _seed(session)

        class CancellingStorage:
            async def get_bytes(self, key):
                async with document_tasks.session_factory() as other:
                    row = await other.get(DocumentJob, job.id)
                    row.status = "failed"
                    await other.commit()
                return b"# Title\n\nhello world"

        monkeypatch.setattr(document_tasks, "S3Storage", CancellingStorage)

        result = await document_tasks.process_document(None, str(job.id))

        assert result == {"status": "cancelled", "job_id": str(job.id)}
        await session.refresh(job)
        assert job.status == "failed"

    async def test_recovery_checkpoint_cancelled_returns_cancelled(self, session, monkeypatch):
        """处理失败后恢复阶段若发现任务已失效，应返回 cancelled 而不是覆盖状态。"""
        _, _, _, job = await _seed(session)
        real_checkpoint = document_tasks._checkpoint
        calls = {"count": 0}

        async def flaky_checkpoint(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] >= 2:
                raise document_tasks.JobCancelled()
            return await real_checkpoint(*args, **kwargs)

        def broken_chunk(parsed):
            raise ValueError("chunk failed")

        monkeypatch.setattr(document_tasks, "_checkpoint", flaky_checkpoint)
        monkeypatch.setattr(document_tasks, "chunk_document", broken_chunk)

        result = await document_tasks.process_document(None, str(job.id))

        assert result == {"status": "cancelled", "job_id": str(job.id)}
        assert calls["count"] == 2


class TestCleanupDeletedDocumentObjectsEdgeCases:
    async def _pending_version(self, session, *, storage_deleted: bool = False):
        _, document, version, _ = await _seed(session)
        version.cleanup_pending = True
        version.status = "archived"
        if storage_deleted:
            version.storage_deleted_at = datetime.now(UTC)
        document.current_version_id = None
        await session.commit()
        return document, version

    async def test_version_removed_between_queries_is_skipped(self, session):
        """查询到待清理版本后该行被并发删除时跳过，不抛错。"""
        _, version = await self._pending_version(session)
        original_get = AsyncSession.get

        async def fake_get(self, entity, ident, **kwargs):
            if entity is DocumentVersion and ident == version.id:
                return None
            return await original_get(self, entity, ident, **kwargs)

        with patch.object(AsyncSession, "get", fake_get):
            cleaned = await document_tasks.cleanup_deleted_document_objects()

        assert cleaned == 0

    async def test_already_deleted_storage_object_is_not_deleted_again(self, session, monkeypatch):
        """对象已删除时只清理数据库记录，不能再次调用 S3 删除。"""
        document, version = await self._pending_version(session, storage_deleted=True)
        deleted_at = version.storage_deleted_at

        class NeverStorage:
            def __init__(self, *args, **kwargs):
                pass

            async def delete(self, key):
                raise AssertionError("storage delete should not be called")

        monkeypatch.setattr(document_tasks, "S3Storage", NeverStorage)

        cleaned = await document_tasks.cleanup_deleted_document_objects()

        assert cleaned == 1
        await session.refresh(version)
        await session.refresh(document)
        assert version.cleanup_pending is False
        assert version.storage_deleted_at == deleted_at
        assert version.content_deleted_at is not None
        assert version.status == "archived"

    async def test_cleanup_failure_is_recorded_for_retry(self, session, monkeypatch):
        """清理抛错时记录失败原因并把文档收敛到 failed，等待下一轮重试。"""
        document, version = await self._pending_version(session)

        async def broken_purge(*args, **kwargs):
            raise RuntimeError("purge failed")

        monkeypatch.setattr(document_tasks, "purge_chunks", broken_purge)

        cleaned = await document_tasks.cleanup_deleted_document_objects()

        assert cleaned == 0
        await session.refresh(version)
        await session.refresh(document)
        assert version.cleanup_pending is True
        assert version.storage_delete_attempts == 1
        assert version.storage_delete_error == "原文件清理失败，系统将自动重试"
        assert document.cleanup_status == "failed"
        assert document.cleanup_error == version.storage_delete_error

    async def test_remaining_versions_keep_document_pending(self, session):
        """同一文档还有待清理版本时，处理一个后状态回到 pending。"""
        _, document, version, _ = await _seed(session)
        second = DocumentVersion(
            document_id=document.id, version_no=2, original_filename="b.md",
            mime_type="text/markdown", extension=".md", sha256=uuid.uuid4().hex,
            object_key=f"tests/{uuid.uuid4().hex}.md", status="archived",
        )
        session.add(second)
        await session.flush()
        version.cleanup_pending = True
        second.cleanup_pending = True
        version.status = "archived"
        document.current_version_id = None
        await session.commit()

        cleaned = await document_tasks.cleanup_deleted_document_objects()

        assert cleaned == 2
        await session.refresh(document)
        assert document.cleanup_status == "completed"
