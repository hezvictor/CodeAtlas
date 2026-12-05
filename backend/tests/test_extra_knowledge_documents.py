"""知识库文档路由补充测试。

覆盖上传提交失败回滚与对象清理、同名冲突改名循环、重复 upload_token 的
竞态分支、summary 的全部计数分支、无版本文档的 404、重试的各类 409，
以及若干只能通过直接调用内部函数才能命中的异常路径。

约定：外部对象存储使用真实 MinIO（测试桶），队列派发一律 monkeypatch，
不产生任何真实 worker 调用。
"""

import hashlib
import io
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from starlette.datastructures import Headers, UploadFile

from app.config import DOCUMENT_MIME_TYPES, get_settings
from app.models import Document, DocumentJob, DocumentVersion
from app.routers import knowledge_documents as kd
from app.schemas import DocumentKindUpdate

pytestmark = pytest.mark.integration

BASE = "/api/v1/knowledge/documents"


# --------------------------------------------------------------------------- #
# 辅助构造
# --------------------------------------------------------------------------- #
def _upload_file(filename: str, content: bytes, content_type: str | None = None) -> UploadFile:
    mime = content_type or DOCUMENT_MIME_TYPES.get(
        "." + filename.rsplit(".", 1)[-1].lower(), "application/octet-stream"
    )
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": mime}),
    )


def _new_document(user_id, *, kind="material", filename=None, title="文档", **kwargs) -> Document:
    suffix = uuid.uuid4().hex[:8]
    return Document(
        user_id=user_id,
        kind=kind,
        filename=filename or f"doc-{suffix}.md",
        title=title,
        **kwargs,
    )


def _new_version(document, *, no=1, filename=None, status="indexed", **kwargs) -> DocumentVersion:
    return DocumentVersion(
        document_id=document.id,
        version_no=no,
        original_filename=filename or document.filename or "doc.md",
        mime_type="text/markdown",
        extension=kwargs.pop("extension", ".md"),
        size_bytes=1,
        sha256=kwargs.pop("sha256", hashlib.sha256(uuid.uuid4().bytes).hexdigest()),
        object_key=f"objects/{uuid.uuid4().hex}.md",
        status=status,
        **kwargs,
    )


async def _noop_dispatch(job_id: str) -> None:
    return None


class _FakeStorage:
    """记录 put/delete 调用的替身 S3 客户端。"""

    def __init__(self, *, put_error=None, delete_error=None):
        self.put_error = put_error
        self.delete_error = delete_error
        self.put = []
        self.deleted = []

    async def put_bytes(self, key, data, mime_type):
        if self.put_error:
            raise self.put_error
        self.put.append((key, data, mime_type))

    async def delete(self, key):
        self.deleted.append(key)
        if self.delete_error:
            raise self.delete_error


# --------------------------------------------------------------------------- #
# 上传辅助函数与错误对象
# --------------------------------------------------------------------------- #
async def test_upload_policy_and_kind_validation_are_stable():
    """上传策略公开扩展名/大小上限，kind 只接受 material 与 code。"""
    policy = kd.upload_policy()
    assert policy["extensions"] == sorted(DOCUMENT_MIME_TYPES)
    assert policy["max_size_bytes"] == get_settings().max_upload_size_bytes
    assert "Markdown" in policy["format_description"]
    assert kd.validate_kind(" CODE ") == "code"
    assert kd.validate_kind(None) == "material"

    with pytest.raises(Exception) as invalid:
        kd.validate_kind("notes")
    assert invalid.value.status_code == 422
    assert invalid.value.detail["code"] == "UNKNOWN_KNOWLEDGE_KIND"


async def test_validate_upload_rejects_oversize_and_allows_text_mime_variant(monkeypatch):
    """直接调用 _validate_upload 覆盖大小上限与 text/* 互相兼容的分支。"""
    settings = get_settings()
    monkeypatch.setattr(
        kd,
        "get_settings",
        lambda: settings.model_copy(update={"max_upload_size_bytes": 4}),
    )
    with pytest.raises(Exception) as too_large:
        kd._validate_upload("notes.md", "text/markdown", b"12345")
    assert too_large.value.status_code == 413
    assert too_large.value.detail["code"] == "FILE_TOO_LARGE"

    # text/plain 声明对 .md 是允许的（两个 text/* 兼容），返回真实 MIME。
    extension, mime = kd._validate_upload("notes.md", "text/plain", b"tiny")
    assert (extension, mime) == (".md", "text/markdown")

    # 非 text/* 的声明仍然拒绝。
    with pytest.raises(Exception) as mismatch:
        kd._validate_upload("notes.md", "application/pdf", b"tiny")
    assert mismatch.value.status_code == 400
    assert mismatch.value.detail["code"] == "MIME_MISMATCH"

    # DOCX/HTML 头部校验（注意上面把大小上限降到了 4 字节，这里用短内容）。
    with pytest.raises(Exception) as docx:
        kd._validate_upload("a.docx", DOCUMENT_MIME_TYPES[".docx"], b"no")
    assert docx.value.detail["code"] == "INVALID_FILE_HEADER"
    with pytest.raises(Exception) as html:
        kd._validate_upload("a.html", "text/html", b"no")
    assert html.value.detail["code"] == "INVALID_FILE_HEADER"


async def test_owned_document_and_lock_document_missing(session, user):
    """不存在的文档在 owned_document / _lock_document 都抛 404。"""
    with pytest.raises(Exception) as owned:
        await kd.owned_document(uuid.uuid4(), user.id, session)
    assert owned.value.status_code == 404

    ghost = SimpleNamespace(id=uuid.uuid4(), user_id=user.id)
    with pytest.raises(Exception) as locked:
        await kd._lock_document(ghost, session)
    assert locked.value.status_code == 404


async def test_responses_empty_and_grouped(session, user):
    """responses 对空列表短路；有版本/任务时返回最新版本与最近任务。"""
    assert await kd.responses(session, []) == []

    document = _new_document(user.id, filename="grouped.md")
    session.add(document)
    await session.flush()
    first = _new_version(document, no=1)
    second = _new_version(document, no=2, status="queued")
    session.add_all([first, second])
    await session.flush()
    document.current_version_id = first.id
    old_job = DocumentJob(
        document_version_id=first.id, stage="parsing", status="completed",
        created_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    new_job = DocumentJob(document_version_id=second.id, stage="parsing", status="queued")
    session.add_all([old_job, new_job])
    await session.commit()

    document = await session.get(Document, document.id, populate_existing=True)
    [response] = await kd.responses(session, [document])
    assert response.latest_version.id == second.id
    assert response.active_version.id == first.id
    assert response.operation.id == new_job.id
    assert response.operation.status == "queued"

    single = await kd.response_for(session, document)
    assert single.id == document.id


# --------------------------------------------------------------------------- #
# summary 全分支
# --------------------------------------------------------------------------- #
async def test_knowledge_summary_covers_every_counting_branch(session, user):
    """summary 对已删除/清理态/任务态/确认态分别计数，且只收集未确认任务 id。"""
    now = datetime.now(UTC)
    docs = {
        "deleted_failed": _new_document(user.id, title="删除失败", deleted_at=now, cleanup_status="failed"),
        "deleted_pending": _new_document(user.id, title="删除中", deleted_at=now, cleanup_status="pending"),
        "ready_only": _new_document(user.id, title="只有版本"),
        "cleanup_running_waiting": _new_document(user.id, title="清理中等待", cleanup_status="running"),
        "queued_pending": _new_document(user.id, title="排队清理中", cleanup_status="pending"),
        "queued_job": _new_document(user.id, title="排队任务"),
        "failed_cleanup_failed": _new_document(user.id, title="失败清理失败", cleanup_status="failed"),
        "completed_unacked": _new_document(user.id, title="完成未确认"),
        "completed_acked": _new_document(user.id, title="完成已确认"),
        "no_job": _new_document(user.id, title="无任务"),
    }
    session.add_all(docs.values())
    await session.flush()

    versions = {}
    for key, document in docs.items():
        version = _new_version(document, status="indexed")
        versions[key] = version
        session.add(version)
        await session.flush()
        if key in {"ready_only", "cleanup_running_waiting"}:
            document.current_version_id = version.id

    jobs = {
        "cleanup_running_waiting": DocumentJob(
            document_version_id=versions["cleanup_running_waiting"].id,
            stage="indexing", status="waiting_embedding",
        ),
        "queued_pending": DocumentJob(
            document_version_id=versions["queued_pending"].id, stage="parsing", status="queued",
        ),
        "queued_job": DocumentJob(
            document_version_id=versions["queued_job"].id, stage="parsing", status="running",
        ),
        "failed_cleanup_failed": DocumentJob(
            document_version_id=versions["failed_cleanup_failed"].id, stage="parsing", status="failed",
        ),
        "completed_unacked": DocumentJob(
            document_version_id=versions["completed_unacked"].id, stage="indexed", status="completed",
        ),
        "completed_acked": DocumentJob(
            document_version_id=versions["completed_acked"].id, stage="indexed", status="completed",
            acknowledged_at=now,
        ),
    }
    session.add_all(jobs.values())
    await session.commit()

    result = await kd.knowledge_summary(user_id=user.id, session=session)

    # 已删除：failed 归 failed，其余归 processing。
    # 未删除：清理失败计 failed；清理中计 processing；任务排队计 processing。
    assert result["failed"] == 2
    assert result["processing"] == 4
    assert result["waiting"] == 1
    assert result["ready"] == 2
    assert result["completed"] == 1
    assert result["completed_job_ids"] == [str(jobs["completed_unacked"].id)]


# --------------------------------------------------------------------------- #
# 上传：token 幂等与竞态
# --------------------------------------------------------------------------- #
async def test_upload_token_replay_returns_existing_document(client, user, session, monkeypatch):
    """同一 upload_token 重放直接返回已有文档，不产生新版本或新任务。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    upload = _upload_file("token.md", b"# token\n\nbody\n")
    first = await kd.upload_document(
        kind="material", title=None, file=upload, upload_token=None,
        user_id=user.id, session=session,
    )
    assert first.latest_version.version_no == 1

    token = uuid.uuid4()
    first_token = _upload_file("token-a.md", b"# a\n")
    created = await kd.upload_document(
        kind="material", title=None, file=first_token, upload_token=token,
        user_id=user.id, session=session,
    )
    replay = await kd.upload_document(
        kind="material", title=None,
        file=_upload_file("token-b.md", b"different body"),
        upload_token=token, user_id=user.id, session=session,
    )
    assert replay.id == created.id

    versions = (
        await session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == created.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(versions) == 1


async def test_upload_token_second_check_catches_concurrent_commit(session, user, monkeypatch):
    """首个 token 查询未命中、加锁后再查命中时返回已存在文档（防止并发双写）。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    token = uuid.uuid4()

    document = _new_document(user.id, filename="race.md")
    session.add(document)
    await session.flush()
    version = _new_version(document, upload_token=token)
    session.add(version)
    await session.commit()

    real_scalar = session.scalar
    state = {"token_queries": 0}

    async def flaky_scalar(statement, *args, **kwargs):
        # 第一次 upload_token 查询返回 None，制造“加锁前未命中”的竞态；
        # 加锁后的第二次查询走真实逻辑并命中已提交版本。
        if "upload_token" in str(statement):
            state["token_queries"] += 1
            if state["token_queries"] == 1:
                return None
        return await real_scalar(statement, *args, **kwargs)

    monkeypatch.setattr(session, "scalar", flaky_scalar)

    result = await kd.upload_document(
        kind="material", title=None, file=_upload_file("race.md", b"race body"),
        upload_token=token, user_id=user.id, session=session,
    )
    assert result.id == document.id
    assert state["token_queries"] == 2

    stored = (
        await session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(stored) == 1


# --------------------------------------------------------------------------- #
# 上传：同名冲突改名循环
# --------------------------------------------------------------------------- #
async def test_upload_conflict_rename_sequence_loop(session, user, monkeypatch):
    """同名不同内容时按时间戳改名；改名结果也冲突时递增序号直到唯一。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    monkeypatch.setattr(
        kd, "timestamp_filename", lambda filename, now, sequence=0: f"renamed-{sequence}.md"
    )

    original = _new_document(user.id, filename="conflict.md")
    session.add(original)
    await session.flush()
    original_version = _new_version(original, sha256=hashlib.sha256(b"old").hexdigest())
    session.add(original_version)
    await session.flush()
    original.current_version_id = original_version.id

    block_name = "renamed-0.md"
    blocker = _new_document(user.id, filename=block_name)
    session.add(blocker)
    await session.flush()
    session.add(_new_version(blocker, filename=block_name))
    await session.commit()

    result = await kd.upload_document(
        kind="material", title=None,
        file=_upload_file("conflict.md", b"new content"),
        upload_token=None, user_id=user.id, session=session,
    )
    assert result.latest_version.original_filename == "renamed-2.md"
    assert result.id != original.id


# --------------------------------------------------------------------------- #
# 上传：存储/提交/派发失败
# --------------------------------------------------------------------------- #
async def test_upload_storage_failure_cleans_object_and_rolls_back(session, user, monkeypatch):
    """对象写入失败时回滚未提交版本并删除已写对象，不留下文档记录。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    fake = _FakeStorage(put_error=RuntimeError("minio down"))
    monkeypatch.setattr(kd, "S3Storage", lambda: fake)

    with pytest.raises(RuntimeError, match="minio down"):
        await kd.upload_document(
            kind="material", title=None, file=_upload_file("boom.md", b"# boom"),
            upload_token=None, user_id=user.id, session=session,
        )

    # 版本尚未提交，删除对象且数据库没有文档。
    assert fake.deleted
    assert (
        await session.scalar(
            select(Document.id).where(Document.user_id == user.id).execution_options(populate_existing=True)
        )
    ) is None


async def test_upload_commit_failure_discards_object(session, user, monkeypatch):
    """提交事务失败但对象已写入时，_discard_uncommitted_upload 会删除对象。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    fake = _FakeStorage()
    monkeypatch.setattr(kd, "S3Storage", lambda: fake)

    async def failing_commit():
        raise RuntimeError("commit lost")

    monkeypatch.setattr(session, "commit", failing_commit)

    with pytest.raises(RuntimeError, match="commit lost"):
        await kd.upload_document(
            kind="material", title=None, file=_upload_file("lost.md", b"# lost"),
            upload_token=None, user_id=user.id, session=session,
        )
    assert fake.deleted


async def test_discard_uncommitted_upload_branches():
    """_discard_uncommitted_upload 的已提交/验证异常/删除异常三个早退分支。"""
    deleted = []

    class Storage:
        async def delete(self, key):
            deleted.append(key)

    class Session:
        def __init__(self, *, committed=False, fail=False):
            self.committed = committed
            self.fail = fail

        async def rollback(self):
            if self.fail:
                raise RuntimeError("rollback failed")

        async def scalar(self, _statement):
            return uuid.uuid4() if self.committed else None

    version_id = uuid.uuid4()
    await kd._discard_uncommitted_upload(Session(), Storage(), "key-a", version_id)
    assert deleted == ["key-a"]

    await kd._discard_uncommitted_upload(Session(committed=True), Storage(), "key-b", version_id)
    assert deleted == ["key-a"]

    await kd._discard_uncommitted_upload(Session(fail=True), Storage(), "key-c", version_id)
    assert deleted == ["key-a"]

    class FailingStorage(Storage):
        async def delete(self, key):
            raise RuntimeError("cannot delete")

    await kd._discard_uncommitted_upload(Session(), FailingStorage(), "key-d", version_id)
    assert deleted == ["key-a"]


async def test_upload_dispatch_failure_is_swallowed(client, user, session, monkeypatch):
    """提交后派发任务失败只记录日志，上传本身仍返回 202 且任务留在 queued。"""

    async def boom(job_id: str) -> None:
        raise RuntimeError("queue down")

    monkeypatch.setattr(kd, "dispatch_document_job", boom)
    response = await client.post(
        BASE,
        headers=user.headers,
        files={"file": ("queued.md", b"# queued", "text/markdown")},
        data={"kind": "material"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["operation"]["status"] == "queued"
    session.expire_all()
    stored = await session.get(DocumentJob, uuid.UUID(body["operation"]["id"]), populate_existing=True)
    assert stored.status == "queued"


# --------------------------------------------------------------------------- #
# 重试 / 全量重建
# --------------------------------------------------------------------------- #
async def test_document_without_versions_returns_404(session, user):
    """没有版本记录的文档在 status/preview/retry 都返回 404。"""
    document = _new_document(user.id, filename="empty.md")
    session.add(document)
    await session.commit()

    for call in (
        lambda: kd.document_status(document.id, user_id=user.id, session=session),
        lambda: kd.preview_document(document.id, user_id=user.id, session=session),
        lambda: kd.retry_document(document.id, user_id=user.id, session=session),
    ):
        with pytest.raises(Exception) as error:
            await call()
        assert error.value.status_code == 404


async def test_retry_rejects_unsupported_extension_and_cleanup_pending(session, user):
    """扩展名不在白名单或标记清理中的版本不能重新处理。"""
    for kwargs, expected in (
        ({"extension": ".zip"}, "不支持重新处理"),
        ({"cleanup_pending": True}, "不支持重新处理"),
    ):
        document = _new_document(user.id, filename=f"retry-{uuid.uuid4().hex[:6]}.md")
        session.add(document)
        await session.flush()
        version = _new_version(document, status="indexed", **kwargs)
        session.add(version)
        await session.flush()
        document.current_version_id = version.id
        await session.commit()

        with pytest.raises(Exception) as error:
            await kd.retry_document(document.id, user_id=user.id, session=session)
        assert error.value.status_code == 409
        assert expected in str(error.value.detail)
        await session.rollback()


async def test_retry_dispatch_failure_is_logged(session, user, monkeypatch):
    """重试提交成功后派发失败只记录日志，仍返回 queued 版本。"""
    document = _new_document(user.id, filename="dispatch.md")
    session.add(document)
    await session.flush()
    version = _new_version(document, status="failed")
    session.add(version)
    await session.flush()
    document.current_version_id = version.id
    await session.commit()

    async def boom(job_id: str) -> None:
        raise RuntimeError("queue down")

    monkeypatch.setattr(kd, "dispatch_document_job", boom)
    result = await kd.retry_document(document.id, user_id=user.id, session=session)
    assert result.status == "queued"

    jobs = (
        await session.scalars(
            select(DocumentJob)
            .where(DocumentJob.document_version_id == version.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [job.status for job in jobs] == ["queued"]


async def test_reindex_all_continues_when_one_document_conflicts(session, user, monkeypatch):
    """全量重建遇到无法重排的文档时回滚该条并继续处理其它文档。"""
    dispatched = []

    async def fake_dispatch(job_id: str) -> None:
        dispatched.append(job_id)

    monkeypatch.setattr(kd, "dispatch_document_job", fake_dispatch)

    good = _new_document(user.id, filename="good.md")
    bad = _new_document(user.id, filename="bad.md")
    session.add_all([good, bad])
    await session.flush()
    good_version = _new_version(good, status="indexed")
    bad_version = _new_version(bad, status="indexed")
    session.add_all([good_version, bad_version])
    await session.flush()
    good.current_version_id = good_version.id
    bad.current_version_id = bad_version.id
    good_version_id, bad_version_id = good_version.id, bad_version.id
    # bad 文档已有活动任务，_reset_latest 会抛 409。
    session.add(DocumentJob(document_version_id=bad_version_id, stage="parsing", status="queued"))
    await session.commit()

    result = await kd.reindex_all_documents(user_id=user.id, session=session)
    assert result == {"queued": 1}
    good_jobs = (
        await session.scalars(
            select(DocumentJob)
            .where(DocumentJob.document_version_id == good_version_id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(good_jobs) == 1 and good_jobs[0].status == "queued"
    assert dispatched == [str(good_jobs[0].id)]


# --------------------------------------------------------------------------- #
# 移动 / 预检 / 列表的 HTTP 行为
# --------------------------------------------------------------------------- #
async def test_move_document_updates_kind(session, user):
    """移动文档到代码桶并持久化。"""
    document = _new_document(user.id, filename="move.md")
    session.add(document)
    await session.commit()

    moved = await kd.move_document(
        document.id, DocumentKindUpdate(kind="code"), user_id=user.id, session=session
    )
    assert moved.kind == "code"
    stored = await session.get(Document, document.id, populate_existing=True)
    assert stored.kind == "code"


async def test_preflight_returns_conflicts(client, user, session):
    """preflight 直接查询同名候选并区分内容是否相同。"""
    content = b"# preflight\n"
    created = await client.post(
        BASE,
        headers=user.headers,
        files={"file": ("preflight.md", content, "text/markdown")},
        data={"kind": "material"},
    )
    assert created.status_code == 202

    payload = kd.PreflightRequest(
        filename="preflight.md", sha256=hashlib.sha256(content).hexdigest(), kind="material"
    )
    result = await kd.preflight(payload, user_id=user.id, session=session)
    assert [item["document_id"] for item in result["conflicts"]] == [uuid.UUID(created.json()["id"])]
    assert result["conflicts"][0]["same_content"] is True

    # 列表包含该文档，且可以按 kind 过滤。
    listing = await kd.list_documents(kind="material", user_id=user.id, session=session)
    assert [item.id for item in listing] == [uuid.UUID(created.json()["id"])]


# --------------------------------------------------------------------------- #
# 其余端点与边界分支
# --------------------------------------------------------------------------- #
async def test_summary_counts_unacknowledged_failed_job_without_cleanup(session, user):
    """清理状态为空但任务失败的文档在 summary 里计一次 failed。"""
    document = _new_document(user.id, filename="failed-only.md")
    session.add(document)
    await session.flush()
    version = _new_version(document, status="failed")
    session.add(version)
    await session.flush()
    session.add(DocumentJob(document_version_id=version.id, stage="parsing", status="failed"))
    await session.commit()

    result = await kd.knowledge_summary(user_id=user.id, session=session)
    assert result["failed"] == 1


async def test_acknowledge_marks_only_completed_owned_jobs(session, user):
    """acknowledge 只给本人已完成任务写确认时间。"""
    first = _new_document(user.id, filename="ack-1.md")
    second = _new_document(user.id, filename="ack-2.md")
    session.add_all([first, second])
    await session.flush()
    first_version = _new_version(first)
    second_version = _new_version(second)
    session.add_all([first_version, second_version])
    await session.flush()
    completed = DocumentJob(
        document_version_id=first_version.id, stage="indexed", status="completed"
    )
    queued = DocumentJob(document_version_id=second_version.id, stage="parsing", status="queued")
    session.add_all([completed, queued])
    await session.commit()
    completed_id, queued_id = completed.id, queued.id

    response = await kd.acknowledge_jobs(
        kd.JobAcknowledgement(job_ids=[completed_id, queued_id]),
        user_id=user.id,
        session=session,
    )
    assert response is None

    session.expire_all()
    assert (
        await session.get(DocumentJob, completed_id, populate_existing=True)
    ).acknowledged_at is not None
    assert (
        await session.get(DocumentJob, queued_id, populate_existing=True)
    ).acknowledged_at is None


async def test_upload_rejects_unsupported_extension_and_oversize_read(monkeypatch):
    """_validate_upload 覆盖未知扩展名，read_limited_upload 覆盖流式超限。"""
    with pytest.raises(Exception) as unsupported:
        kd._validate_upload("archive.exe", "application/octet-stream", b"MZ")
    assert unsupported.value.status_code == 400
    assert unsupported.value.detail["code"] == "UNSUPPORTED_EXTENSION"

    settings = get_settings()
    monkeypatch.setattr(
        kd, "get_settings", lambda: settings.model_copy(update={"max_upload_size_bytes": 4})
    )
    upload = _upload_file("big.txt", b"0123456789")
    with pytest.raises(Exception) as too_large:
        await kd.read_limited_upload(upload)
    assert too_large.value.status_code == 413
    assert too_large.value.detail["code"] == "FILE_TOO_LARGE"

    policy = await kd.get_upload_policy()
    assert policy["max_size_bytes"] == 4


async def test_upload_identical_content_is_idempotent(session, user, monkeypatch):
    """同名同内容的第二次上传直接返回原文档，不新增版本。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    content = b"# same\n"
    first = await kd.upload_document(
        kind="material", title=None, file=_upload_file("same.md", content),
        upload_token=None, user_id=user.id, session=session,
    )
    second = await kd.upload_document(
        kind="material", title=None, file=_upload_file("same.md", content),
        upload_token=None, user_id=user.id, session=session,
    )
    assert first.id == second.id

    versions = (
        await session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == first.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(versions) == 1


async def test_upload_dispatch_failure_is_logged_direct(session, user, monkeypatch):
    """直接调用上传时派发异常被吞掉，返回的任务仍是 queued。"""
    async def boom(job_id: str) -> None:
        raise RuntimeError("queue down")

    monkeypatch.setattr(kd, "dispatch_document_job", boom)
    result = await kd.upload_document(
        kind="material", title=None, file=_upload_file("dispatch-direct.md", b"# body"),
        upload_token=None, user_id=user.id, session=session,
    )
    assert result.operation.status == "queued"


async def test_get_status_preview_and_delete_endpoints(session, user, monkeypatch):
    """get/status/preview/delete 的成功路径返回真实版本与文本并完成软删除。"""
    monkeypatch.setattr(kd, "dispatch_document_job", _noop_dispatch)
    created = await kd.upload_document(
        kind="material", title="详情", file=_upload_file("detail.md", b"# detail"),
        upload_token=None, user_id=user.id, session=session,
    )
    document_id = created.id
    version_id = created.latest_version.id

    # 标记为已索引并提供抽取文本。
    version = await session.get(DocumentVersion, version_id, populate_existing=True)
    version.status, version.extracted_text = "indexed", "# detail"
    document = await session.get(Document, document_id, populate_existing=True)
    document.current_version_id = version.id
    await session.commit()

    detail = await kd.get_document(document_id, user_id=user.id, session=session)
    assert detail.id == document_id and detail.active_version.id == version_id

    status = await kd.document_status(document_id, user_id=user.id, session=session)
    assert status.version_no == 1

    preview = await kd.preview_document(document_id, user_id=user.id, session=session)
    assert preview.text == "# detail"
    assert preview.version.id == version_id

    deleted = await kd.delete_document(document_id, user_id=user.id, session=session)
    assert deleted is None
    session.expire_all()
    stored = await session.get(Document, document_id, populate_existing=True)
    assert stored.deleted_at is not None
    assert stored.cleanup_status == "pending"
