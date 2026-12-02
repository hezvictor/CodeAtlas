"""知识库文档 API 集成测试。

覆盖上传校验与去重、版本管理、预览/下载、删除清理、任务重试/重建索引、
汇总与确认，以及用户隔离。所有用例依赖隔离测试库与 MinIO。
"""

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import PurePath

import httpx
import pytest
from sqlalchemy import func, select, text

from app.config import DOCUMENT_MIME_TYPES, get_settings, validate_embedding_dimension
from app.models import Document, DocumentChunk, DocumentJob, DocumentVersion
from app.routers import knowledge_documents
from app.storage.s3 import S3Storage

pytestmark = pytest.mark.integration

BASE = "/api/v1/knowledge/documents"
GROUPS = "/api/v1/knowledge/groups"


def _mime_for(filename: str) -> str:
    return DOCUMENT_MIME_TYPES.get(PurePath(filename).suffix.lower(), "application/octet-stream")


def _random_name(suffix: str = ".md") -> str:
    return f"doc-{uuid.uuid4().hex[:12]}{suffix}"


def _random_bytes(tag: str = "知识库文档") -> bytes:
    return f"# {tag} {uuid.uuid4().hex}\n\n这是用于测试的唯一正文内容。\n".encode()


def _expire(session) -> None:
    """丢弃测试会话里的旧对象，确保后续查询读到接口刚提交的数据。"""
    session.expire_all()


async def _create_group(client, user, name: str | None = None) -> dict:
    response = await client.post(
        GROUPS,
        headers=user.headers,
        json={"name": name or f"分组-{uuid.uuid4().hex[:8]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _upload(
    client,
    user,
    *,
    filename: str | None = None,
    content: bytes | None = None,
    content_type: str | None = None,
    group_id: str | None = None,
    title: str | None = None,
    conflict_action: str | None = None,
    target_document_id: str | None = None,
    upload_token: str | None = None,
):
    filename = filename or _random_name()
    content = content if content is not None else _random_bytes()
    data: dict[str, str] = {}
    if group_id is not None:
        data["group_id"] = str(group_id)
    if title is not None:
        data["title"] = title
    if conflict_action is not None:
        data["conflict_action"] = conflict_action
    if target_document_id is not None:
        data["target_document_id"] = str(target_document_id)
    if upload_token is not None:
        data["upload_token"] = str(upload_token)
    return await client.post(
        BASE,
        headers=user.headers,
        files={"file": (filename, content, content_type or _mime_for(filename))},
        data=data,
    )


async def _get_document_row(session, document_id: str) -> Document | None:
    return await session.get(Document, uuid.UUID(document_id), populate_existing=True)


async def _get_version_rows(session, document_id: str) -> list[DocumentVersion]:
    rows = await session.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == uuid.UUID(document_id))
        .order_by(DocumentVersion.version_no.desc())
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def _get_job_rows(session, document_id: str) -> list[DocumentJob]:
    rows = await session.scalars(
        select(DocumentJob)
        .join(DocumentVersion, DocumentJob.document_version_id == DocumentVersion.id)
        .where(DocumentVersion.document_id == uuid.UUID(document_id))
        .order_by(DocumentJob.created_at)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def _set_state(
    session,
    document_id: str,
    *,
    job_status: str,
    version_status: str | None = None,
    extracted_text: str | None = None,
    current: bool = False,
    acknowledged: bool = False,
    error_code: str | None = None,
    error_message: str | None = None,
    storage_deleted_at: datetime | None = None,
) -> tuple[DocumentVersion, DocumentJob]:
    """直接改库模拟 worker 的处理结果，避免测试真的访问 Embedding 服务。"""
    version = await session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == uuid.UUID(document_id))
        .order_by(DocumentVersion.version_no.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    assert version is not None
    job = await session.scalar(
        select(DocumentJob)
        .where(DocumentJob.document_version_id == version.id)
        .order_by(DocumentJob.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    assert job is not None
    job.status = job_status
    if job_status == "completed":
        job.stage = "indexed"
        job.finished_at = datetime.now(UTC)
        version.indexed_at = datetime.now(UTC)
    elif job_status in {"failed", "cancelled"}:
        job.finished_at = datetime.now(UTC)
    if acknowledged:
        job.acknowledged_at = datetime.now(UTC)
    job.error_code, job.error_message = error_code, error_message
    if version_status is not None:
        version.status = version_status
    if extracted_text is not None:
        version.extracted_text = extracted_text
    if storage_deleted_at is not None:
        version.storage_deleted_at = storage_deleted_at
    document = await session.get(Document, uuid.UUID(document_id), populate_existing=True)
    assert document is not None
    if current:
        document.current_version_id = version.id
        document.filename = version.original_filename
        document.updated_at = datetime.now(UTC)
    await session.commit()
    return version, job


@pytest.mark.parametrize(
    ("suffix", "content", "content_type"),
    [
        (".md", b"# title\n\nbody\n", "text/markdown"),
        (".markdown", b"# title\n\nbody\n", "text/markdown"),
        (".txt", b"plain text body\n", "text/plain"),
        (".html", b"<html><body>hello</body></html>", "text/html"),
        (".htm", b"<html><body>hello</body></html>", "text/html"),
        (".py", b"print('hello')\n", "text/x-python"),
        (".java", b"class Main {}\n", "text/x-java-source"),
        (".c", b"int main(void) { return 0; }\n", "text/x-c"),
        (".cc", b"int main() { return 0; }\n", "text/x-c++src"),
        (".cpp", b"int main() { return 0; }\n", "text/x-c++src"),
        (".h", b"int main(void);\n", "text/x-c"),
        (".hpp", b"int main();\n", "text/x-c++hdr"),
        (".docx", b"PK\x03\x04test-docx-body", DOCUMENT_MIME_TYPES[".docx"]),
    ],
)
async def test_upload_accepts_supported_formats(client, user, suffix, content, content_type):
    """允许的扩展名都能入库：版本记录扩展名/MIME/大小/摘要与上传内容一致。"""
    filename = _random_name(suffix)
    response = await _upload(
        client, user, filename=filename, content=content, content_type=content_type
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["scope"] == "long_term"
    assert body["title"] == PurePath(filename).stem
    assert body["active_version"] is None
    assert body["cleanup_status"] is None
    version = body["latest_version"]
    assert version["version_no"] == 1
    assert version["original_filename"] == filename
    assert version["extension"] == suffix
    assert version["mime_type"] == content_type
    assert version["size_bytes"] == len(content)
    assert version["sha256"] == hashlib.sha256(content).hexdigest()
    assert version["status"] == "queued"
    assert version["error_code"] is None


async def test_upload_creates_queued_version_and_job(client, user, session, monkeypatch):
    """上传后版本与解析任务都是 queued，并把任务派发到队列；对象真实写入存储。"""
    dispatched: list[str] = []

    async def fake_dispatch(job_id: str) -> None:
        dispatched.append(job_id)

    monkeypatch.setattr(knowledge_documents, "dispatch_document_job", fake_dispatch)

    content = _random_bytes("派发测试")
    response = await _upload(client, user, title="  自定义标题  ", content=content)
    assert response.status_code == 202, response.text
    body = response.json()

    assert body["title"] == "自定义标题"
    assert body["operation"]["status"] == "queued"
    assert body["operation"]["stage"] == "parsing"
    assert body["operation"]["attempts"] == 0
    assert body["operation"]["id"] == dispatched[0]

    versions = await _get_version_rows(session, body["id"])
    jobs = await _get_job_rows(session, body["id"])
    assert [version.version_no for version in versions] == [1]
    assert jobs[0].id == uuid.UUID(dispatched[0])
    assert jobs[0].status == "queued"
    assert jobs[0].attempts == 0

    stored = await S3Storage().get_bytes(versions[0].object_key)
    assert stored == content


async def test_upload_rejects_unsupported_extension(client, user, session):
    """不在白名单的扩展名直接 400，且不会产生任何文档记录。"""
    response = await _upload(client, user, filename=_random_name(".exe"), content=b"MZ binary")

    assert response.status_code == 400
    assert response.json()["code"] == "UNSUPPORTED_EXTENSION"
    _expire(session)
    assert (await session.scalar(select(Document.id).where(Document.user_id == user.id))) is None


async def test_upload_rejects_oversize_file(client, user, monkeypatch, session):
    """超过 max_upload_size_bytes 的上传返回 413（上传流只读取 limit+1 字节）。"""
    original = get_settings()

    def small_settings():
        return original.model_copy(update={"max_upload_size_bytes": 16})

    monkeypatch.setattr(knowledge_documents, "get_settings", small_settings)

    response = await _upload(client, user, filename=_random_name(".txt"), content=b"x" * 17)
    assert response.status_code == 413
    assert response.json()["code"] == "FILE_TOO_LARGE"
    _expire(session)
    assert (await session.scalar(select(Document.id).where(Document.user_id == user.id))) is None


@pytest.mark.parametrize(
    ("suffix", "content", "content_type", "code"),
    [
        (".md", b"# hi\n", "application/pdf", "MIME_MISMATCH"),
        (".docx", b"not-a-zip", DOCUMENT_MIME_TYPES[".docx"], "INVALID_FILE_HEADER"),
        (".html", b"plain text without tags", "text/html", "INVALID_FILE_HEADER"),
    ],
)
async def test_upload_rejects_mime_or_header_mismatch(
    client, user, suffix, content, content_type, code
):
    """MIME 与扩展名冲突、DOCX/HTML 文件头不合法时按稳定错误码拒绝。"""
    response = await _upload(
        client, user, filename=_random_name(suffix), content=content, content_type=content_type
    )

    assert response.status_code == 400
    assert response.json()["code"] == code


async def test_upload_deduplicates_identical_content_in_group(client, user, session):
    """同分组内文件名与内容都相同的重复上传返回已有文档，不会产生新版本/任务。"""
    group = await _create_group(client, user)
    filename = _random_name()
    content = _random_bytes("去重")

    first = await _upload(client, user, filename=filename, content=content, group_id=group["id"])
    assert first.status_code == 202
    second = await _upload(client, user, filename=filename, content=content, group_id=group["id"])
    assert second.status_code == 202
    assert second.json()["id"] == first.json()["id"]

    versions = await _get_version_rows(session, first.json()["id"])
    jobs = await _get_job_rows(session, first.json()["id"])
    assert len(versions) == 1
    assert len(jobs) == 1


async def test_upload_same_content_different_filename_is_not_deduplicated(client, user, session):
    """去重按"文件名 + 内容"匹配：同内容但文件名不同仍会创建独立文档。"""
    group = await _create_group(client, user)
    content = _random_bytes("同内容")
    first = await _upload(
        client, user, filename=_random_name(), content=content, group_id=group["id"]
    )
    second = await _upload(
        client, user, filename=_random_name(), content=content, group_id=group["id"]
    )
    assert first.status_code == 202 and second.status_code == 202
    assert second.json()["id"] != first.json()["id"]

    _expire(session)
    count = await session.scalar(
        select(func.count()).select_from(Document).where(Document.user_id == user.id)
    )
    assert count == 2


async def test_upload_name_conflict_requires_explicit_action(client, user, session):
    """同名不同内容先 409 并给出候选；首个任务处理中时追加版本同样被 409 拒绝。"""
    group = await _create_group(client, user)
    filename = _random_name()
    first = await _upload(
        client, user, filename=filename, content=_random_bytes("v1"), group_id=group["id"]
    )
    assert first.status_code == 202
    document_id = first.json()["id"]

    conflict = await _upload(
        client, user, filename=filename, content=_random_bytes("v2"), group_id=group["id"]
    )
    assert conflict.status_code == 409
    body = conflict.json()
    assert body["code"] == "NAME_CONFLICT"
    candidates = body["details"]["conflicts"]
    assert [candidate["document_id"] for candidate in candidates] == [document_id]
    assert candidates[0]["same_content"] is False

    blocked = await _upload(
        client,
        user,
        filename=filename,
        content=_random_bytes("v2"),
        group_id=group["id"],
        conflict_action="new_version",
        target_document_id=document_id,
    )
    assert blocked.status_code == 409
    assert (await _get_version_rows(session, document_id))[0].version_no == 1


async def test_upload_new_version_conflict_appends_version(client, user, session):
    """同名冲突显式 new_version 时在原文档上追加第 2 个版本（不传新标题）。"""
    group = await _create_group(client, user)
    filename = _random_name()
    first = await _upload(
        client, user, filename=filename, content=_random_bytes("base"), group_id=group["id"]
    )
    assert first.status_code == 202
    document_id = first.json()["id"]
    await _set_state(
        session, document_id, job_status="completed", version_status="indexed", current=True
    )

    response = await _upload(
        client,
        user,
        filename=filename,
        content=_random_bytes("next"),
        group_id=group["id"],
        conflict_action="new_version",
        target_document_id=document_id,
    )
    assert response.status_code == 202, response.text
    assert response.json()["id"] == document_id
    assert response.json()["latest_version"]["version_no"] == 2

    versions = await _get_version_rows(session, document_id)
    assert [version.version_no for version in versions] == [2, 1]


async def test_upload_new_version_conflict_with_title_currently_returns_500(
    client, user, session
):
    """锁定已知实现缺陷：new_version 分支带新标题时提交成功但响应序列化失败（500）。

    期望行为应是返回 202 并在原文档上追加第 2 个版本；当前实现里带标题会触发
    document 的 UPDATE，``_upload_version`` 提交后 ``document.updated_at`` 因
    onupdate 被过期，``response_for`` 在异步会话中惰性加载该属性触发
    MissingGreenlet，接口返回 500。若实现修复，本用例应改为断言 202。
    这里同时验证版本提交已真实落库。
    """
    group = await _create_group(client, user)
    filename = _random_name()
    first = await _upload(
        client, user, filename=filename, content=_random_bytes("base"), group_id=group["id"]
    )
    assert first.status_code == 202
    document_id = first.json()["id"]
    await _set_state(
        session, document_id, job_status="completed", version_status="indexed", current=True
    )

    from app.main import app as fastapi_app

    transport = httpx.ASGITransport(app=fastapi_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as raw_client:
        response = await _upload(
            raw_client,
            user,
            filename=filename,
            content=_random_bytes("next"),
            group_id=group["id"],
            conflict_action="new_version",
            target_document_id=document_id,
            title="新的标题",
        )

    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    versions = await _get_version_rows(session, document_id)
    assert [version.version_no for version in versions] == [2, 1]
    jobs = await _get_job_rows(session, document_id)
    assert jobs[-1].status == "queued"


async def test_upload_independent_action_renames_conflicting_file(client, user, session):
    """conflict_action=independent 时为同名冲突另建文档并加上时间戳文件名。"""
    group = await _create_group(client, user)
    filename = _random_name()
    first = await _upload(
        client, user, filename=filename, content=_random_bytes("原文档"), group_id=group["id"]
    )
    assert first.status_code == 202

    independent = await _upload(
        client,
        user,
        filename=filename,
        content=_random_bytes("独立文档"),
        group_id=group["id"],
        conflict_action="independent",
    )
    assert independent.status_code == 202
    body = independent.json()
    assert body["id"] != first.json()["id"]
    assert body["latest_version"]["original_filename"] != filename
    assert " · " in body["latest_version"]["original_filename"]
    assert body["group_id"] == group["id"]

    _expire(session)
    documents = list(
        await session.scalars(
            select(Document).where(
                Document.user_id == user.id, Document.group_id == uuid.UUID(group["id"])
            )
        )
    )
    assert len(documents) == 2


async def test_upload_token_makes_upload_idempotent(client, user, session):
    """重复使用同一 upload_token 的请求直接返回已有文档，不会重复落库。"""
    token = str(uuid.uuid4())
    first = await _upload(client, user, upload_token=token)
    assert first.status_code == 202

    replay = await _upload(client, user, content=_random_bytes("不同内容"), upload_token=token)
    assert replay.status_code == 202
    assert replay.json()["id"] == first.json()["id"]

    versions = await _get_version_rows(session, first.json()["id"])
    jobs = await _get_job_rows(session, first.json()["id"])
    assert len(versions) == 1
    assert len(jobs) == 1


async def test_policy_lists_extensions_and_size_limit(client):
    """上传策略端点公开全部允许扩展名与后端大小上限。"""
    response = await client.get(f"{BASE}/policy")
    assert response.status_code == 200
    body = response.json()
    assert body["extensions"] == sorted(DOCUMENT_MIME_TYPES)
    assert body["max_size_bytes"] == get_settings().max_upload_size_bytes
    assert "Markdown" in body["format_description"]


async def test_preflight_finds_conflicts_and_validates_group(client, user, other_user):
    """preflight 返回同名候选与 same_content 标记；越权/不存在分组返回 404。"""
    group = await _create_group(client, user)
    filename = _random_name()
    content = _random_bytes("preflight")
    created = await _upload(client, user, filename=filename, content=content, group_id=group["id"])
    assert created.status_code == 202
    document_id = created.json()["id"]

    same = await client.post(
        f"{BASE}/preflight",
        headers=user.headers,
        json={
            "filename": filename,
            "sha256": hashlib.sha256(content).hexdigest(),
            "group_id": group["id"],
        },
    )
    assert same.status_code == 200
    conflicts = same.json()["conflicts"]
    assert [conflict["document_id"] for conflict in conflicts] == [document_id]
    assert conflicts[0]["same_content"] is True

    different = await client.post(
        f"{BASE}/preflight",
        headers=user.headers,
        json={
            "filename": filename,
            "sha256": hashlib.sha256(b"other").hexdigest(),
            "group_id": group["id"],
        },
    )
    assert different.status_code == 200
    assert different.json()["conflicts"][0]["same_content"] is False

    no_conflict = await client.post(
        f"{BASE}/preflight",
        headers=user.headers,
        json={"filename": _random_name(), "sha256": "a" * 64},
    )
    assert no_conflict.status_code == 200
    assert no_conflict.json()["conflicts"] == []

    foreign_group = await _create_group(client, other_user)
    forbidden = await client.post(
        f"{BASE}/preflight",
        headers=user.headers,
        json={"filename": filename, "sha256": "a" * 64, "group_id": foreign_group["id"]},
    )
    assert forbidden.status_code == 404

    foreign_upload = await _upload(
        client, user, group_id=foreign_group["id"], content=_random_bytes("越权分组")
    )
    assert foreign_upload.status_code == 404


async def test_list_documents_filters_group_and_scope(client, user, session):
    """列表只返回当前用户 long_term 文档，并可按分组过滤。"""
    group = await _create_group(client, user)
    grouped = await _upload(client, user, group_id=group["id"], content=_random_bytes("分组"))
    loose = await _upload(client, user, content=_random_bytes("散落"))
    assert grouped.status_code == 202 and loose.status_code == 202
    grouped_id, loose_id = grouped.json()["id"], loose.json()["id"]

    listing = await client.get(BASE, headers=user.headers)
    assert listing.status_code == 200
    assert {item["id"] for item in listing.json()} == {grouped_id, loose_id}
    for item in listing.json():
        assert item["latest_version"]["version_no"] == 1
        assert item["operation"]["status"] == "queued"

    filtered = await client.get(BASE, headers=user.headers, params={"group_id": group["id"]})
    assert [item["id"] for item in filtered.json()] == [grouped_id]

    # 其他 scope 的文档不应出现在长期知识库列表中。
    session.add(Document(user_id=user.id, scope="short_term", title="临时", filename="tmp.md"))
    await session.commit()
    after = await client.get(BASE, headers=user.headers)
    assert {item["id"] for item in after.json()} == {grouped_id, loose_id}

    empty = await client.get(BASE, headers=user.headers, params={"group_id": str(uuid.uuid4())})
    assert empty.json() == []


async def test_get_document_status_and_versions(client, user):
    """文档详情、状态与版本列表返回同一份最新版本；未知 id 返回 404。"""
    uploaded = await _upload(client, user, content=_random_bytes("详情"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]

    detail = await client.get(f"{BASE}/{document_id}", headers=user.headers)
    assert detail.status_code == 200
    assert detail.json()["latest_version"]["id"] == uploaded.json()["latest_version"]["id"]

    status = await client.get(f"{BASE}/{document_id}/status", headers=user.headers)
    assert status.status_code == 200
    assert status.json()["version_no"] == 1

    versions = await client.get(f"{BASE}/{document_id}/versions", headers=user.headers)
    assert versions.status_code == 200
    assert [version["version_no"] for version in versions.json()] == [1]

    missing = str(uuid.uuid4())
    assert (await client.get(f"{BASE}/{missing}", headers=user.headers)).status_code == 404
    assert (await client.get(f"{BASE}/{missing}/status", headers=user.headers)).status_code == 404
    assert (await client.get(f"{BASE}/{missing}/versions", headers=user.headers)).status_code == 404


async def test_preview_and_download_serve_stored_content(client, user, session):
    """预览使用提取文本；下载返回可访问的预签名 URL，内容与原文件一致。"""
    content = "# 预览测试\n\n存储对象内容。\n".encode()
    uploaded = await _upload(client, user, content=content)
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    version_id = uploaded.json()["latest_version"]["id"]

    preview = await client.get(f"{BASE}/{document_id}/preview", headers=user.headers)
    assert preview.status_code == 200
    assert preview.json()["version"]["id"] == version_id
    assert preview.json()["text"] == ""

    extracted = "# 预览测试\n\n存储对象内容。\n"
    await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text=extracted,
        current=True,
    )
    after = await client.get(f"{BASE}/{document_id}/preview", headers=user.headers)
    assert after.json()["text"] == extracted
    assert after.json()["document"]["active_version"]["id"] == version_id

    _expire(session)
    stored_version = await session.get(DocumentVersion, uuid.UUID(version_id))
    assert await S3Storage().get_bytes(stored_version.object_key) == content

    download = await client.get(f"{BASE}/{document_id}/download", headers=user.headers)
    assert download.status_code == 200
    payload = download.json()
    assert payload["expires_in"] == 300
    assert payload["url"].startswith("http")
    async with httpx.AsyncClient(trust_env=False, timeout=30) as external:
        fetched = await external.get(payload["url"])
    assert fetched.status_code == 200
    assert fetched.content == content

    await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        storage_deleted_at=datetime.now(UTC),
    )
    gone = await client.get(f"{BASE}/{document_id}/download", headers=user.headers)
    assert gone.status_code == 410


async def test_delete_marks_cleanup_and_hides_document(client, user, session):
    """删除是软删除：立即 404，活动任务被取消，清理完成后才从列表消失。"""
    uploaded = await _upload(client, user, content=_random_bytes("删除"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    job_id = uploaded.json()["operation"]["id"]

    deleted = await client.delete(f"{BASE}/{document_id}", headers=user.headers)
    assert deleted.status_code == 204

    assert (await client.get(f"{BASE}/{document_id}", headers=user.headers)).status_code == 404
    assert (await client.delete(f"{BASE}/{document_id}", headers=user.headers)).status_code == 404

    document = await _get_document_row(session, document_id)
    assert document.deleted_at is not None
    assert document.current_version_id is None
    assert document.cleanup_status == "pending"
    versions = await _get_version_rows(session, document_id)
    assert versions[0].cleanup_pending is True
    jobs = await _get_job_rows(session, document_id)
    assert jobs[0].id == uuid.UUID(job_id)
    assert jobs[0].status == "cancelled"

    # 清理尚未完成时列表仍会显示该文档（带 deleted_at），供前端提示清理进度。
    listing = await client.get(BASE, headers=user.headers)
    listed = {item["id"]: item for item in listing.json()}
    assert document_id in listed
    assert listed[document_id]["deleted_at"] is not None
    assert listed[document_id]["cleanup_status"] == "pending"
    pending_summary = await client.get(f"{BASE}/summary", headers=user.headers)
    assert pending_summary.json()["processing"] == 1

    # 模拟清理 worker 收尾：标记清理完成后列表不再出现。
    document = await _get_document_row(session, document_id)
    document.cleanup_status = "completed"
    version = (await _get_version_rows(session, document_id))[0]
    version.cleanup_pending = False
    version.status = "deleted"
    version.storage_deleted_at = datetime.now(UTC)
    await session.commit()

    final_listing = await client.get(BASE, headers=user.headers)
    assert document_id not in {item["id"] for item in final_listing.json()}
    summary = await client.get(f"{BASE}/summary", headers=user.headers)
    assert summary.json()["processing"] == 0


async def test_summary_reflects_job_state_transitions(client, user, session):
    """summary 能区分处理中、等待 Embedding、失败、已完成与可检索文档。"""
    empty = await client.get(f"{BASE}/summary", headers=user.headers)
    assert empty.status_code == 200
    assert empty.json() == {
        "processing": 0,
        "waiting": 0,
        "failed": 0,
        "completed": 0,
        "ready": 0,
        "completed_job_ids": [],
    }

    uploaded = await _upload(client, user, content=_random_bytes("汇总"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]

    processing = (await client.get(f"{BASE}/summary", headers=user.headers)).json()
    assert processing["processing"] == 1
    assert processing["ready"] == 0

    await _set_state(
        session, document_id, job_status="waiting_embedding", version_status="waiting_embedding"
    )
    waiting = (await client.get(f"{BASE}/summary", headers=user.headers)).json()
    assert waiting["waiting"] == 1
    assert waiting["processing"] == 0

    await _set_state(
        session,
        document_id,
        job_status="failed",
        version_status="failed",
        error_code="INVALID_FILE_HEADER",
        error_message="处理失败",
    )
    failed = (await client.get(f"{BASE}/summary", headers=user.headers)).json()
    assert failed["failed"] == 1
    assert failed["waiting"] == 0

    _, job = await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
    )
    completed = (await client.get(f"{BASE}/summary", headers=user.headers)).json()
    assert completed["completed"] == 1
    assert completed["ready"] == 1
    assert completed["completed_job_ids"] == [str(job.id)]


async def test_acknowledge_only_marks_owned_completed_jobs(client, user, other_user, session):
    """确认接口只清除本人已完成任务的未读标记，越权 id 静默忽略。"""
    uploaded = await _upload(client, user)
    document_id = uploaded.json()["id"]
    _, job = await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
    )

    other_upload = await _upload(client, other_user)
    other_document_id = other_upload.json()["id"]
    _, other_job = await _set_state(
        session,
        other_document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
    )

    response = await client.post(
        f"{BASE}/acknowledge",
        headers=user.headers,
        json={"job_ids": [str(job.id), str(other_job.id)]},
    )
    assert response.status_code == 204

    job_id, other_job_id = job.id, other_job.id
    _expire(session)
    stored = await session.get(DocumentJob, job_id, populate_existing=True)
    assert stored.acknowledged_at is not None
    other_stored = await session.get(DocumentJob, other_job_id, populate_existing=True)
    assert other_stored.acknowledged_at is None

    summary = (await client.get(f"{BASE}/summary", headers=user.headers)).json()
    assert summary["completed"] == 0
    assert summary["ready"] == 1


async def test_upload_version_appends_and_updates_document(client, user, session):
    """追加版本接口生成递增 version_no，并同步文档标题与最新版本。"""
    uploaded = await _upload(client, user, content=_random_bytes("第一版"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    await _set_state(session, document_id, job_status="completed", version_status="indexed", current=True)

    second_content = _random_bytes("第二版")
    response = await client.post(
        f"{BASE}/{document_id}/versions",
        headers=user.headers,
        files={"file": (_random_name(".txt"), second_content, "text/plain")},
        data={"title": "新版标题"},
    )
    assert response.status_code == 202, response.text
    version = response.json()
    assert version["version_no"] == 2
    assert version["extension"] == ".txt"
    assert version["sha256"] == hashlib.sha256(second_content).hexdigest()

    versions = await client.get(f"{BASE}/{document_id}/versions", headers=user.headers)
    assert [item["version_no"] for item in versions.json()] == [2, 1]

    detail = (await client.get(f"{BASE}/{document_id}", headers=user.headers)).json()
    assert detail["latest_version"]["version_no"] == 2
    assert detail["active_version"]["version_no"] == 1
    assert detail["title"] == "新版标题"
    assert detail["operation"]["status"] == "queued"


async def test_upload_version_rejected_while_job_active(client, user):
    """上一版本仍在处理（queued/running）时追加版本返回 409。"""
    uploaded = await _upload(client, user)
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]

    response = await client.post(
        f"{BASE}/{document_id}/versions",
        headers=user.headers,
        files={"file": (_random_name(".md"), b"# next\n", "text/markdown")},
    )
    assert response.status_code == 409


async def test_retry_resets_failed_version_and_requeues_job(client, user, session, monkeypatch):
    """retry 清空错误、把版本重置为 queued，并创建新的解析任务。"""
    dispatched: list[str] = []

    async def fake_dispatch(job_id: str) -> None:
        dispatched.append(job_id)

    monkeypatch.setattr(knowledge_documents, "dispatch_document_job", fake_dispatch)

    uploaded = await _upload(client, user, content=_random_bytes("重试"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    await _set_state(
        session,
        document_id,
        job_status="failed",
        version_status="failed",
        error_code="DOCUMENT_PROCESSING_FAILED",
        error_message="处理失败",
    )
    jobs_before = await _get_job_rows(session, document_id)

    response = await client.post(f"{BASE}/{document_id}/retry", headers=user.headers)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["version_no"] == 1
    assert body["status"] == "queued"
    assert body["error_code"] is None
    assert body["error_message"] is None

    jobs_after = await _get_job_rows(session, document_id)
    assert len(jobs_after) == len(jobs_before) + 1
    newest = jobs_after[-1]
    assert newest.status == "queued"
    assert newest.stage == "parsing"
    assert newest.attempts == 0
    assert dispatched[-1] == str(newest.id)

    # 新任务处于活动状态时不允许再次 retry。
    again = await client.post(f"{BASE}/{document_id}/retry", headers=user.headers)
    assert again.status_code == 409


async def test_retry_rejects_version_with_cleaned_storage(client, user, session):
    """原文件已清理（storage_deleted_at 非空）的版本不允许重试。"""
    uploaded = await _upload(client, user, content=_random_bytes("清理"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
        storage_deleted_at=datetime.now(UTC),
    )

    response = await client.post(f"{BASE}/{document_id}/retry", headers=user.headers)
    assert response.status_code == 409
    assert "不支持重新处理" in response.json()["message"]


async def test_reindex_queues_job_for_current_version(client, user, session, monkeypatch):
    """reindex 针对当前版本重新入队，索引状态保留但错误被清空。"""
    dispatched: list[str] = []

    async def fake_dispatch(job_id: str) -> None:
        dispatched.append(job_id)

    monkeypatch.setattr(knowledge_documents, "dispatch_document_job", fake_dispatch)

    uploaded = await _upload(client, user, content=_random_bytes("重建索引"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    version, _ = await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
    )
    version_id = version.id

    response = await client.post(f"{BASE}/{document_id}/reindex", headers=user.headers)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["id"] == str(version_id)
    assert body["status"] == "indexed"
    assert body["error_code"] is None

    jobs = await _get_job_rows(session, document_id)
    assert jobs[-1].status == "queued"
    assert jobs[-1].stage == "parsing"
    assert dispatched[-1] == str(jobs[-1].id)

    again = await client.post(f"{BASE}/{document_id}/reindex", headers=user.headers)
    assert again.status_code == 409


async def test_documents_are_isolated_between_users(client, user, other_user, session):
    """其他用户对文档的所有读写端点都返回 404，列表与汇总也不可见。"""
    uploaded = await _upload(client, user, content=_random_bytes("隔离"))
    assert uploaded.status_code == 202
    document_id = uploaded.json()["id"]
    job_id = uploaded.json()["operation"]["id"]

    endpoints = [
        ("GET", f"{BASE}/{document_id}"),
        ("GET", f"{BASE}/{document_id}/status"),
        ("GET", f"{BASE}/{document_id}/versions"),
        ("GET", f"{BASE}/{document_id}/preview"),
        ("GET", f"{BASE}/{document_id}/download"),
        ("DELETE", f"{BASE}/{document_id}"),
        ("POST", f"{BASE}/{document_id}/retry"),
        ("POST", f"{BASE}/{document_id}/reindex"),
    ]
    for method, url in endpoints:
        response = await client.request(method, url, headers=other_user.headers)
        assert response.status_code == 404, f"{method} {url} -> {response.status_code}"

    upload_version = await client.post(
        f"{BASE}/{document_id}/versions",
        headers=other_user.headers,
        files={"file": (_random_name(".md"), b"# hijack\n", "text/markdown")},
    )
    assert upload_version.status_code == 404

    assert (await client.get(BASE, headers=other_user.headers)).json() == []
    other_summary = (await client.get(f"{BASE}/summary", headers=other_user.headers)).json()
    assert other_summary["processing"] == 0

    await _set_state(
        session,
        document_id,
        job_status="completed",
        version_status="indexed",
        extracted_text="ok",
        current=True,
    )
    acknowledge = await client.post(
        f"{BASE}/acknowledge", headers=other_user.headers, json={"job_ids": [job_id]}
    )
    assert acknowledge.status_code == 204
    _expire(session)
    stored = await session.get(DocumentJob, uuid.UUID(job_id))
    assert stored.status == "completed"
    assert stored.acknowledged_at is None


async def test_embedding_dimension_matches_database_column(session):
    """Embedding 维度配置必须与 document_chunks.embedding 的实际列类型一致。"""
    database_type = await session.scalar(
        text(
            """
            SELECT format_type(a.atttypid, a.atttypmod)
            FROM pg_attribute AS a
            JOIN pg_class AS c ON c.oid = a.attrelid
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = 'document_chunks'
              AND a.attname = 'embedding' AND NOT a.attisdropped
            """
        )
    )
    assert get_settings().embedding_dimensions == 1024
    assert database_type == "vector(1024)"
    assert DocumentChunk.__table__.c.embedding.type.dim == 1024
    validate_embedding_dimension(1024, database_type)
    with pytest.raises(RuntimeError):
        validate_embedding_dimension(768, database_type)
