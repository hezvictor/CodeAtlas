"""文档处理任务与令牌清理任务的集成测试（真实数据库 + 真实 MinIO）。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import tasks as tasks_package  # noqa: F401
from app.config import get_settings
from app.models import (
    Document,
    DocumentChunk,
    DocumentJob,
    DocumentVersion,
    ModelConfig,
    RefreshToken,
    User,
)
from app.security.provider_credentials import encrypt_secret
from app.storage.s3 import S3Storage
from app.tasks import auth_tasks, document_tasks

pytestmark = pytest.mark.integration

DIMENSIONS = get_settings().embedding_dimensions


class FakeEmbeddingProvider:
    """替身向量服务：返回固定维度的零向量，记录调用批次。"""

    calls: list[list[str]] = []

    def __init__(self, session, user_id):
        self.session = session
        self.user_id = user_id

    async def embed_documents(self, texts):
        FakeEmbeddingProvider.calls.append(list(texts))
        return [[0.0] * DIMENSIONS for _ in texts]


async def _seed_document(session, *, content: bytes = b"# Title\n\nhello world", extension=".md",
                         with_embedding_config=True, object_exists=True) -> tuple[Document, DocumentVersion, DocumentJob]:
    """铺一条完整的待处理文档链，并按需把正文写进 MinIO。"""
    user = User(email=f"task-{uuid.uuid4().hex[:8]}@example.com", nickname="t", password_hash="x")
    session.add(user)
    await session.flush()

    if with_embedding_config:
        encrypted = encrypt_secret("sk-embedding-key")
        session.add(
            ModelConfig(
                user_id=user.id,
                kind="embedding",
                name="embedding",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model_name="text-embedding-v3",
                api_key_ciphertext=encrypted.ciphertext,
                api_key_nonce=encrypted.nonce,
                enabled=True,
                status="verified",
            )
        )

    document = Document(user_id=user.id, title="doc", filename="a.md", kind="material")
    session.add(document)
    await session.flush()

    key = f"tests/{uuid.uuid4().hex}{extension}"
    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        original_filename=f"a{extension}",
        mime_type="text/markdown",
        extension=extension,
        sha256=uuid.uuid4().hex,
        object_key=key,
        status="uploaded",
    )
    session.add(version)
    await session.flush()

    if object_exists:
        await S3Storage().put_bytes(key, content, "text/markdown")

    job = DocumentJob(document_version_id=version.id, stage="parsing", status="queued",
                      available_at=datetime.now(UTC) - timedelta(seconds=1))
    session.add(job)
    await session.commit()
    return document, version, job


class TestProcessDocument:
    async def test_happy_path_indexes_chunks_with_embeddings(self, session, monkeypatch):
        """解析→切块→向量化→提交，最终版本进入 indexed 且切块带向量。"""
        document, version, job = await _seed_document(session)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "indexed"
        assert result["chunks"] > 0

        await session.refresh(job)
        await session.refresh(version)
        await session.refresh(document)
        assert job.status == "completed"
        assert job.stage == "indexed"
        assert version.status == "indexed"
        assert version.indexed_at is not None
        assert document.current_version_id == version.id

        chunks = (await session.scalars(select(DocumentChunk).where(DocumentChunk.index_job_id == job.id))).all()
        assert chunks
        assert all(chunk.embedding is not None for chunk in chunks)
        assert all(chunk.search_vector is not None for chunk in chunks)

    async def test_without_verified_embedding_config_waits(self, session, monkeypatch):
        """未配置 Embedding 时不能丢文件：保留原文件并进入等待配置状态。"""
        _, version, job = await _seed_document(session, with_embedding_config=False)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "waiting_embedding"
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "waiting_embedding"
        assert job.attempts == 0
        assert version.status == "waiting_embedding"

    async def test_unknown_job_returns_missing(self, session):
        job_id = str(uuid.uuid4())
        assert await document_tasks.process_document(None, job_id) == {"status": "missing", "job_id": job_id}

    async def test_already_running_job_is_duplicate(self, session):
        _, _, job = await _seed_document(session)
        job.status = "running"
        await session.commit()

        result = await document_tasks.process_document(None, str(job.id))
        assert result["status"] == "duplicate"

    async def test_transient_storage_error_schedules_retry(self, session, monkeypatch):
        """可重试的存储故障应退回队列，而不是直接标记失败。"""
        _, version, job = await _seed_document(session, object_exists=False)

        from botocore.exceptions import BotoCoreError

        class BrokenStorage:
            async def get_bytes(self, key):
                raise BotoCoreError()

        monkeypatch.setattr(document_tasks, "S3Storage", BrokenStorage)
        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "retry_scheduled"
        await session.refresh(job)
        assert job.status == "queued"
        assert job.available_at > datetime.now(UTC)
        assert job.error_code == "SOURCE_STORAGE_UNAVAILABLE"

    async def test_missing_object_fails_permanently(self, session, monkeypatch):
        """源文件 404 是确定性错误，重试没有意义。"""
        _, version, job = await _seed_document(session, object_exists=False)
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "failed"
        assert job.error_code == "SOURCE_FILE_MISSING"
        assert version.status == "failed"

    async def test_deleted_document_cancels_job(self, session, monkeypatch):
        """文档删除后残留任务必须作废，不能把内容重新写回索引。"""
        document, version, job = await _seed_document(session)
        document.deleted_at = datetime.now(UTC)
        await session.commit()
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))
        assert result["status"] == "cancelled"

        await session.refresh(job)
        assert job.status == "cancelled"

    async def test_unsupported_extension_fails_without_retry(self, session, monkeypatch):
        """白名单外的格式不再被解析，直接失败并给出可读原因。"""
        _, version, job = await _seed_document(session, extension=".bin", content=b"binary")
        monkeypatch.setattr(document_tasks, "UserEmbeddingProvider", FakeEmbeddingProvider)

        result = await document_tasks.process_document(None, str(job.id))

        assert result["status"] == "failed"
        await session.refresh(job)
        assert "不支持" in (job.error_message or "")


class TestCleanupDeletedDocumentObjects:
    async def test_purges_chunks_and_storage_then_marks_complete(self, session):
        """清理任务删除对象与文本，并把文档清理状态收敛到 completed。"""
        document, version, _ = await _seed_document(session)
        version.cleanup_pending = True
        version.status = "archived"
        document.current_version_id = None
        await session.commit()

        cleaned = await document_tasks.cleanup_deleted_document_objects()

        assert cleaned == 1
        await session.refresh(version)
        await session.refresh(document)
        assert version.cleanup_pending is False
        assert version.storage_deleted_at is not None
        assert version.content_deleted_at is not None
        assert version.status == "archived"
        assert document.cleanup_status == "completed"

        from botocore.exceptions import ClientError

        with pytest.raises(ClientError):
            await S3Storage().get_bytes(version.object_key)

    async def test_current_version_is_never_purged(self, session):
        """当前生效版本即使被误标 pending 也不能删，否则文档内容凭空消失。"""
        document, version, _ = await _seed_document(session)
        version.cleanup_pending = True
        document.current_version_id = version.id
        await session.commit()

        assert await document_tasks.cleanup_deleted_document_objects() == 0

        await session.refresh(version)
        assert version.cleanup_pending is True
        assert await S3Storage().get_bytes(version.object_key)


class TestCleanupRefreshTokens:
    async def test_removes_only_unusable_tokens(self, session):
        """过期或早已撤销的刷新令牌被清理，仍可用的保留。"""
        user = User(email=f"tok-{uuid.uuid4().hex[:8]}@example.com", nickname="t", password_hash="x")
        session.add(user)
        await session.flush()

        now = datetime.now(UTC)
        expired = RefreshToken(user_id=user.id, token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                               expires_at=now - timedelta(days=90))
        revoked = RefreshToken(user_id=user.id, token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                               expires_at=now + timedelta(days=10), revoked_at=now - timedelta(days=90))
        active = RefreshToken(user_id=user.id, token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                              expires_at=now + timedelta(days=10))
        session.add_all([expired, revoked, active])
        await session.commit()

        removed = await auth_tasks.cleanup_refresh_tokens()

        assert removed == 2
        remaining = (await session.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id))).all()
        assert [record.id for record in remaining] == [active.id]
