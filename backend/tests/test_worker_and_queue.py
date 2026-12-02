"""Worker 注册表与文档任务派发/恢复的测试。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import queue as queue_module
from app.models import Document, DocumentJob, DocumentVersion, ModelConfig, User
from app.worker import WorkerSettings

pytestmark = pytest.mark.integration


class TestWorkerSettings:
    def test_registers_document_and_chat_entrypoints(self):
        """worker 必须同时注册文档处理与聊天运行两个入口。"""
        names = [function.__name__ for function in WorkerSettings.functions]
        assert names == ["process_document", "process_chat_run"]

    def test_cron_covers_dispatch_cleanup_and_recovery(self):
        tasks = {job.name.removeprefix("cron:") for job in WorkerSettings.cron_jobs}
        assert {"dispatch_chat_runs", "cleanup_chat_runs", "dispatch_pending_document_jobs",
                "resume_waiting_embedding_jobs", "recover_stale_document_jobs", "cleanup_deleted_document_objects",
                "cleanup_refresh_tokens"} <= tasks

    def test_bounded_concurrency_and_timeouts(self):
        assert WorkerSettings.max_jobs == 4
        assert WorkerSettings.job_timeout > 0
        assert WorkerSettings.max_tries > 0


async def _make_job(session, *, status="queued", available_at=None, last_dispatch_at=None) -> DocumentJob:
    """在测试库里铺一条最小可用的文档任务链：user → document → version → job。"""
    user = User(email=f"worker-{uuid.uuid4().hex[:8]}@example.com", nickname="w", password_hash="x")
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
        status="uploaded",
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


class TestResumeWaitingEmbedding:
    async def test_requeues_waiting_jobs_only_after_embedding_card_is_enabled(self, session, monkeypatch):
        job = await _make_job(session, status="waiting_embedding")
        version = await session.get(DocumentVersion, job.document_version_id)
        document = await session.get(Document, version.document_id)
        dispatched: list[str] = []

        async def fake_dispatch(job_id: str) -> None:
            dispatched.append(job_id)

        monkeypatch.setattr(queue_module, "dispatch_document_job", fake_dispatch)
        assert await queue_module.resume_waiting_embedding_jobs() == 0

        session.add(ModelConfig(
            user_id=document.user_id, kind="embedding", name="embedding",
            base_url="https://api.example.com/v1", model_name="text-embedding-v3",
            api_key_ciphertext="ciphertext", api_key_nonce="nonce", enabled=True, status="verified",
        ))
        await session.commit()

        assert await queue_module.resume_waiting_embedding_jobs() == 1
        await session.refresh(job)
        await session.refresh(version)
        assert job.status == "queued"
        assert version.status == "queued"
        assert dispatched == [str(job.id)]


class TestDispatchPendingJobs:
    async def test_dispatches_due_jobs_only(self, session, monkeypatch):
        """只派发到期的 queued 任务：未来的和刚派发过的都要跳过。"""
        due = await _make_job(session)
        future = await _make_job(session, available_at=datetime.now(UTC) + timedelta(hours=1))
        recently_dispatched = await _make_job(session, last_dispatch_at=datetime.now(UTC))
        running = await _make_job(session, status="running")

        dispatched: list[str] = []

        async def fake_dispatch(job_id: str) -> None:
            dispatched.append(job_id)

        monkeypatch.setattr(queue_module, "dispatch_document_job", fake_dispatch)
        result = await queue_module.dispatch_pending_document_jobs()

        assert dispatched == [str(due.id)]
        assert result == {"dispatched": 1, "failed": 0}
        assert str(future.id) not in dispatched
        assert str(recently_dispatched.id) not in dispatched
        assert str(running.id) not in dispatched

    async def test_dispatch_failure_is_counted_not_raised(self, session, monkeypatch):
        """单个任务派发失败不影响其它任务，且计入 failed。"""
        await _make_job(session)

        async def failing_dispatch(job_id: str) -> None:
            raise RuntimeError("queue down")

        monkeypatch.setattr(queue_module, "dispatch_document_job", failing_dispatch)
        assert await queue_module.dispatch_pending_document_jobs() == {"dispatched": 0, "failed": 1}


class TestDispatchRecording:
    async def test_successful_dispatch_records_attempt(self, session, monkeypatch):
        job = await _make_job(session)

        async def fake_enqueue(job_id: str) -> None:
            return None

        monkeypatch.setattr(queue_module, "enqueue_document_job", fake_enqueue)
        await queue_module.dispatch_document_job(str(job.id))

        await session.refresh(job)
        assert job.dispatch_attempts == 1
        assert job.last_dispatch_at is not None
        assert job.last_dispatch_error is None

    async def test_failed_dispatch_records_error_and_reraises(self, session, monkeypatch):
        """入队失败要留下可诊断的错误信息，并把异常抛给调用方决定重试。"""
        job = await _make_job(session)

        async def broken_enqueue(job_id: str) -> None:
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr(queue_module, "enqueue_document_job", broken_enqueue)
        with pytest.raises(RuntimeError, match="redis unavailable"):
            await queue_module.dispatch_document_job(str(job.id))

        await session.refresh(job)
        assert job.dispatch_attempts == 1
        assert "redis unavailable" in (job.last_dispatch_error or "")

    async def test_enqueue_uses_arq_pool_and_closes_it(self, monkeypatch):
        """入队后必须关闭连接池，避免每次派发泄漏连接。"""
        calls = {"enqueued": [], "closed": False}

        class FakePool:
            async def enqueue_job(self, name, *args, **kwargs):
                calls["enqueued"].append((name, args, kwargs))

            async def aclose(self):
                calls["closed"] = True

        async def fake_create_pool(settings):
            return FakePool()

        monkeypatch.setattr(queue_module, "create_pool", fake_create_pool)
        await queue_module.enqueue_document_job("job-1")

        assert calls["enqueued"][0][0] == "process_document"
        assert calls["enqueued"][0][1] == ("job-1",)
        assert calls["enqueued"][0][2]["_job_id"].startswith("document-job:job-1:")
        assert calls["closed"] is True


class TestRecoverStaleJobs:
    async def test_stale_running_job_is_requeued(self, session):
        """租约过期的 running 任务要回到队列，否则文档会永远卡住。"""
        stale = await _make_job(session, status="running")
        stale.locked_at = datetime.now(UTC) - timedelta(days=1)
        stale.locked_by = "dead-worker"
        await session.commit()

        recovered = await queue_module.recover_stale_document_jobs()

        await session.refresh(stale)
        assert recovered == 1
        assert stale.status == "queued"
        assert stale.locked_at is None
        assert stale.locked_by is None

    async def test_fresh_running_job_is_untouched(self, session):
        fresh = await _make_job(session, status="running")
        fresh.locked_at = datetime.now(UTC)
        fresh.locked_by = "alive-worker"
        await session.commit()

        assert await queue_module.recover_stale_document_jobs() == 0

        await session.refresh(fresh)
        assert fresh.status == "running"
        assert fresh.locked_by == "alive-worker"
