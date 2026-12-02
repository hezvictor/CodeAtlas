"""临时文件 API 测试：列表/上传/删除、格式与容量校验，以及 fakeredis 中的用户+会话隔离。"""

import json
from urllib.parse import quote

import pytest

from app.config import get_settings

pytestmark = pytest.mark.integration


async def _create_conversation(client, headers, title="临时文件会话"):
    response = await client.post(
        "/api/v1/conversations", headers=headers, json={"title": title}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _upload(client, headers, cid, filename, data):
    extra = {"X-File-Name": quote(filename, safe="")} if filename is not None else {}
    return await client.post(
        f"/api/v1/conversations/{cid}/temporary-files",
        headers={**headers, **extra},
        content=data,
    )


async def test_list_temporary_files_starts_empty(client, session, user):
    """新建会话没有任何临时文件，列表返回空数组。"""
    cid = await _create_conversation(client, user.headers)

    response = await client.get(
        f"/api/v1/conversations/{cid}/temporary-files", headers=user.headers
    )

    assert response.status_code == 200
    assert response.json() == []


async def test_upload_then_list_and_delete(client, session, user, runtime):
    """上传文本后可按 id 列出，删除后列表清空且 fakeredis 中的键被删除。"""
    cid = await _create_conversation(client, user.headers)
    expected_text = "# 标题\n\n正文内容"

    upload = await _upload(
        client, user.headers, cid, "笔记.md", expected_text.encode("utf-8")
    )

    assert upload.status_code == 201, upload.text
    created = upload.json()
    assert created["original_filename"] == "笔记.md"
    assert created["extension"] == ".md"
    assert created["status"] == "ready"
    assert created["characters"] == len(expected_text)
    assert created["id"]

    listing = await client.get(
        f"/api/v1/conversations/{cid}/temporary-files", headers=user.headers
    )
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [created["id"]]

    # 临时内容确实只存放在 fakeredis 的 (user, conversation) 键内。
    key = f"codeatlas:ephemeral:context:{user.id}:{cid}"
    raw = await runtime.ephemeral.get(key)
    assert raw is not None
    stored = json.loads(raw)
    assert stored[0]["id"] == created["id"]
    assert stored[0]["text"] == expected_text
    assert str(user.id) in key and cid in key

    delete = await client.delete(
        f"/api/v1/conversations/{cid}/temporary-files/{created['id']}",
        headers=user.headers,
    )
    assert delete.status_code == 204

    empty = await client.get(
        f"/api/v1/conversations/{cid}/temporary-files", headers=user.headers
    )
    assert empty.json() == []
    assert await runtime.ephemeral.get(key) is None


async def test_upload_rejects_unsupported_extension(client, session, user):
    """不在允许清单内的后缀返回 422，错误码为 TEMPORARY_UNSUPPORTED_FORMAT。"""
    cid = await _create_conversation(client, user.headers)

    response = await _upload(client, user.headers, cid, "archive.zip", b"PK\x03\x04data")

    assert response.status_code == 422
    assert response.json()["code"] == "TEMPORARY_UNSUPPORTED_FORMAT"


async def test_upload_rejects_empty_document(client, session, user):
    """只有空白的文本文件没有可提取正文，返回 422 TEMPORARY_EMPTY_DOCUMENT。"""
    cid = await _create_conversation(client, user.headers)

    response = await _upload(client, user.headers, cid, "empty.txt", b"   \n\t\r\n")

    assert response.status_code == 422
    assert response.json()["code"] == "TEMPORARY_EMPTY_DOCUMENT"


async def test_upload_rejects_non_utf8_text(client, session, user):
    """非 UTF-8 编码的文本文件返回 422 TEMPORARY_REQUIRES_UTF8。"""
    cid = await _create_conversation(client, user.headers)

    response = await _upload(client, user.headers, cid, "binary.txt", b"\xff\xfe\x00\x01")

    assert response.status_code == 422
    assert response.json()["code"] == "TEMPORARY_REQUIRES_UTF8"


async def test_upload_rejects_file_over_limit(client, session, user):
    """超过 max_upload_size_bytes 的请求体返回 413，不进入解析流程。"""
    cid = await _create_conversation(client, user.headers)
    maximum = get_settings().max_upload_size_bytes

    response = await _upload(client, user.headers, cid, "big.txt", b"a" * (maximum + 1))

    assert response.status_code == 413
    assert response.json()["message"] == "临时文件超过上传容量"


@pytest.mark.parametrize(
    "filename",
    ["../escape.md", "nested/notes.md", "", None],
)
async def test_upload_rejects_illegal_filename(client, session, user, filename):
    """文件名必须是纯文件名：缺失、空串或带路径分隔符都返回 422。"""
    cid = await _create_conversation(client, user.headers)

    response = await _upload(client, user.headers, cid, filename, b"content")

    assert response.status_code == 422
    assert response.json()["message"] == "文件名不合法"


async def test_temporary_files_isolated_per_user_and_conversation(
    client, session, user, other_user, runtime
):
    """临时资料按 user+conversation 隔离：别的会话/别的用户都看不到，且只存在 fakeredis。"""
    user_cid = await _create_conversation(client, user.headers, "我的会话")
    other_cid = await _create_conversation(client, user.headers, "同一用户的另一个会话")
    foreign_cid = await _create_conversation(client, other_user.headers, "他人会话")

    mine = await _upload(client, user.headers, user_cid, "mine.md", b"only-mine")
    assert mine.status_code == 201, mine.text
    theirs = await _upload(client, other_user.headers, foreign_cid, "theirs.md", b"only-theirs")
    assert theirs.status_code == 201, theirs.text

    own_list = await client.get(
        f"/api/v1/conversations/{user_cid}/temporary-files", headers=user.headers
    )
    assert [item["id"] for item in own_list.json()] == [mine.json()["id"]]

    sibling_list = await client.get(
        f"/api/v1/conversations/{other_cid}/temporary-files", headers=user.headers
    )
    assert sibling_list.json() == []

    # 他人既不能列出我的会话，也不能向我的会话上传。
    stolen_list = await client.get(
        f"/api/v1/conversations/{user_cid}/temporary-files", headers=other_user.headers
    )
    assert stolen_list.status_code == 404
    stolen_upload = await _upload(
        client, other_user.headers, user_cid, "evil.md", b"evil"
    )
    assert stolen_upload.status_code == 404

    # fakeredis 中正好两个键，分别对应 (user, user_cid) 与 (other_user, foreign_cid)。
    keys = set(await runtime.ephemeral.keys("codeatlas:ephemeral:context:*"))
    assert keys == {
        f"codeatlas:ephemeral:context:{user.id}:{user_cid}",
        f"codeatlas:ephemeral:context:{other_user.id}:{foreign_cid}",
    }

    # 直接清掉我的键后列表立即为空，证明没有额外的数据库副本兜底。
    await runtime.ephemeral.delete(f"codeatlas:ephemeral:context:{user.id}:{user_cid}")
    gone = await client.get(
        f"/api/v1/conversations/{user_cid}/temporary-files", headers=user.headers
    )
    assert gone.json() == []
