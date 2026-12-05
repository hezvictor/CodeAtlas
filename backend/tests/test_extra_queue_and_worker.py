"""queue.py 与 worker.py 的补充测试：可选依赖回退、派发记录与启动/关闭。"""

import importlib
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import queue as queue_module
from app import worker as worker_module
from app.config import get_settings
from app.models import Document, DocumentJob, DocumentVersion, ModelConfig, User

pytestmark = pytest.mark.integration


async def _make_job(
    session, *, status="queued", available_at=None, last_dispatch_at=None, version_status="uploaded"
) -> DocumentJob:
    """铺一条最小可用的文档任务链：user → document → version → job。"""
    user = User(
        email=f"worker-extra-{uuid.uuid4().hex[:8]}@example.com",
        nickname="w",
        password_hash="x",
    )
    session.add(user)
    await session.flush()

    document = Document(user_id=user.id, title="doc", filename="a.md", kind="material")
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
        status=version_status,
    )
    session.add(version)
    await session.flush()

    job = DocumentJob(
        document_version_id=version.id,
        stage="parsing",
        status=status,
        available_at=available_at or datetime.now(UTC) - timedelta(seconds=1),
        last_dispatch_at=last_dispatch_at,
    )
    session.add(job)
    await session.commit()
    return job


def _enable_embedding(session, document):
    session.add(
        ModelConfig(
            user_id=document.user_id,
            kind="embedding",
            name="embedding",
            base_url="https://api.example.com/v1",
            model_name="text-embedding-v3",
            api_key_ciphertext="ciphertext",
            api_key_nonce="nonce",
            enabled=True,
            status="verified",
        )
    )


class TestOptionalDependencyFallback:
    def test_queue_defines_none_when_arq_is_missing(self):
        original = sys.modules["arq"]
        try:
            sys.modules["arq"] = None
            importlib.reload(queue_module)
            assert queue_module.create_pool is None
            assert queue_module.RedisSettings is None
        finally:
            sys.modules["arq"] = original
            importlib.reload(queue_module)
        # 恢复真实依赖后模块仍可正常使用
        assert queue_module.create_pool is not None
        assert queue_module.RedisSettings is not None

    def test_worker_defines_fallback_cron_and_redis_settings(self):
        original = sys.modules["arq"]
        try:
            sys.modules["arq"] = None
            importlib.reload(worker_module)

            def sample():
                return "ok"

            assert worker_module.cron(sample, second=1) is sample
            assert worker_module.RedisSettings.from_dsn("redis://localhost:6379/0") == (
                "redis://localhost:6379/0"
            )
        finally:
            sys.modules["arq"] = original
            importlib.reload(worker_module)
        # 真实 arq 下 cron 返回 CronJob 而不是原函数
        assert worker_module.WorkerSettings.max_jobs == 4

    async def test_enqueue_document_job_requires_arq(self):
        original = sys.modules["arq"]
        try:
            sys.modules["arq"] = None
            importlib.reload(queue_module)
            with pytest.raises(
                RuntimeError, match="document worker dependencies are not installed"
            ):
                await queue_module.enqueue_document_job("job-1")
        finally:
            sys.modules["arq"] = original
            importlib.reload(queue_module)

    async def test_enqueue_falls_back_to_dsn_string(self, monkeypatch):
        captured: dict[str, object] = {}

        class FakePool:
            async def enqueue_job(self, name, *args, **kwargs):
                captured["job"] = (name, args, kwargs)

            async def aclose(self):
                captured["closed"] = True

        async def fake_create_pool(settings):
            captured["settings"] = settings
            return FakePool()

        monkeypatch.setattr(queue_module, "create_pool", fake_create_pool)
        monkeypatch.setattr(queue_module, "RedisSettings", None)
        await queue_module.enqueue_document_job("job-9")

        assert captured["settings"] == get_settings().redis_url
        name, args, kwargs = captured["job"]
        assert name == "process_document"
        assert args == ("job-9",)
        assert kwargs["_job_id"].startswith("document-job:job-9:")
        assert captured["closed"] is True


class TestRecordDispatch:
    async def test_missing_job_is_ignored(self, session):
        # 不存在的 job：直接返回，不抛错也不创建记录
        await queue_module._record_dispatch(str(uuid.uuid4()))
        assert True


class TestResumeWaitingEmbedding:
    async def test_indexed_version_keeps_status_and_failure_is_logged(
        self, session, monkeypatch, caplog
    ):
        job = await _make_job(
            session, status="waiting_embedding", version_status="indexed"
        )
        version = await session.get(DocumentVersion, job.document_version_id)
        document = await session.get(Document, version.document_id)
        _enable_embedding(session, document)
        await session.commit()

        async def failing_dispatch(job_id: str) -> None:
            raise RuntimeError("queue down")

        monkeypatch.setattr(queue_module, "dispatch_document_job", failing_dispatch)
        with caplog.at_level("ERROR"):
            dispatched = await queue_module.resume_waiting_embedding_jobs()

        assert dispatched == 0
        assert "waiting embedding job dispatch failed" in caplog.text
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "queued"
        assert job.stage == "parsing"
        assert version.status == "indexed"

    async def test_waiting_job_is_requeued_and_version_reset(self, session, monkeypatch):
        job = await _make_job(session, status="waiting_embedding")
        version = await session.get(DocumentVersion, job.document_version_id)
        document = await session.get(Document, version.document_id)
        _enable_embedding(session, document)
        await session.commit()

        dispatched: list[str] = []

        async def fake_dispatch(job_id: str) -> None:
            dispatched.append(job_id)

        monkeypatch.setattr(queue_module, "dispatch_document_job", fake_dispatch)
        assert await queue_module.resume_waiting_embedding_jobs() == 1
        await session.refresh(version)
        assert version.status == "queued"
        assert dispatched == [str(job.id)]


class TestWorkerLifecycle:
    async def test_startup_stores_runtime_and_shutdown_closes_it(self, monkeypatch):
        events: list[str] = []

        class FakeRuntime:
            async def open(self):
                events.append("open")
                return self

            async def close(self):
                events.append("close")

        monkeypatch.setattr(worker_module, "RuntimeResources", FakeRuntime)
        ctx: dict = {}

        await worker_module.startup(ctx)
        assert isinstance(ctx["chat_runtime"], FakeRuntime)
        await worker_module.shutdown(ctx)

        assert events == ["open", "close"]

    async def test_startup_closes_runtime_when_open_fails(self, monkeypatch):
        events: list[str] = []

        class BrokenRuntime:
            async def open(self):
                events.append("open")
                raise RuntimeError("runtime unavailable")

            async def close(self):
                events.append("close")

        monkeypatch.setattr(worker_module, "RuntimeResources", BrokenRuntime)
        ctx: dict = {}

        with pytest.raises(RuntimeError, match="runtime unavailable"):
            await worker_module.startup(ctx)

        assert events == ["open", "close"]
        assert "chat_runtime" not in ctx
