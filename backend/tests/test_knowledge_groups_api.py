"""知识分组 API 测试：创建/列表/更新/删除、名称规范化与删除分组后的文档保留。"""

import uuid

import pytest
from sqlalchemy import select

from app.models import Document, KnowledgeGroup

pytestmark = pytest.mark.integration


async def _create_group(client, headers, name, description=None):
    payload = {"name": name}
    if description is not None:
        payload["description"] = description
    return await client.post("/api/v1/knowledge/groups", headers=headers, json=payload)


async def test_create_group_normalizes_name_and_description(client, session, user):
    """创建分组会去掉名称与描述的首尾空白，并归属当前用户。"""
    response = await _create_group(client, user.headers, "  Algorithms  ", "  常用算法  ")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "Algorithms"
    assert body["description"] == "常用算法"
    assert body["user_id"] == str(user.id)
    assert body["id"] and body["created_at"] and body["updated_at"]

    stored = await session.scalar(select(KnowledgeGroup).where(KnowledgeGroup.id == uuid.UUID(body["id"])))
    assert stored is not None and stored.name == "Algorithms"


async def test_create_group_blank_name_becomes_empty_string(client, user):
    """现状记录：纯空白名称经 strip 后变成空字符串仍被接受（仅报告，不修改实现）。"""
    response = await _create_group(client, user.headers, "   ", "   ")

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == ""
    assert body["description"] == ""


async def test_list_groups_is_scoped_to_user_and_sorted_by_update(client, session, user, other_user):
    """列表只返回本人的分组，并按 updated_at 倒序：刚更新的分组排到最前。"""
    first = (await _create_group(client, user.headers, "First")).json()
    second = (await _create_group(client, user.headers, "Second")).json()
    await _create_group(client, other_user.headers, "Foreign")

    await client.patch(
        f"/api/v1/knowledge/groups/{first['id']}",
        headers=user.headers,
        json={"name": "First Updated", "description": None},
    )

    response = await client.get("/api/v1/knowledge/groups", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [first["id"], second["id"]]
    assert body[0]["name"] == "First Updated"


async def test_update_group_changes_name_and_description(client, user):
    """PATCH 分组会同时替换名称与描述，并沿用 schema 的空白清理。"""
    created = (await _create_group(client, user.headers, "Before", "old")).json()

    response = await client.patch(
        f"/api/v1/knowledge/groups/{created['id']}",
        headers=user.headers,
        json={"name": "  After  ", "description": "  new  "},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "After"
    assert body["description"] == "new"
    assert body["id"] == created["id"]


async def test_update_group_requires_name(client, user):
    """现状记录：PATCH 规范是整体替换，只给 description 会因缺少 name 返回 422。"""
    created = (await _create_group(client, user.headers, "Needs Name", "old")).json()

    response = await client.patch(
        f"/api/v1/knowledge/groups/{created['id']}",
        headers=user.headers,
        json={"description": "only description"},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_create_group_duplicate_name_conflicts_per_user(client, session, user, other_user):
    """同一用户下分组名唯一：重名返回 409；不同用户可以使用相同名称。"""
    first = await _create_group(client, user.headers, "Algorithms")
    assert first.status_code == 201

    duplicate = await _create_group(client, user.headers, "Algorithms")
    assert duplicate.status_code == 409
    assert duplicate.json()["message"] == "A knowledge group with this name already exists"

    other = await _create_group(client, other_user.headers, "Algorithms")
    assert other.status_code == 201


async def test_update_group_to_duplicate_name_conflicts(client, user):
    """把分组改成同用户另一个分组的名字返回 409，且原分组保持旧名称。"""
    alpha = (await _create_group(client, user.headers, "Alpha")).json()
    beta = (await _create_group(client, user.headers, "Beta")).json()

    response = await client.patch(
        f"/api/v1/knowledge/groups/{beta['id']}",
        headers=user.headers,
        json={"name": "Alpha", "description": None},
    )
    assert response.status_code == 409

    listing = await client.get("/api/v1/knowledge/groups", headers=user.headers)
    names = {item["id"]: item["name"] for item in listing.json()}
    assert names[alpha["id"]] == "Alpha"
    assert names[beta["id"]] == "Beta"


async def test_delete_group_keeps_documents_and_clears_group_id(client, session, user):
    """删除分组不会级联删除文档：关联文档保留，group_id 被置为 NULL。"""
    created = (await _create_group(client, user.headers, "To Delete")).json()
    document = Document(
        id=uuid.uuid4(),
        user_id=user.id,
        group_id=uuid.UUID(created["id"]),
        title="规则笔记",
        filename="notes.md",
    )
    session.add(document)
    await session.commit()

    response = await client.delete(
        f"/api/v1/knowledge/groups/{created['id']}", headers=user.headers
    )
    assert response.status_code == 204

    await session.refresh(document)
    assert document.group_id is None
    assert document.title == "规则笔记"

    groups = await client.get("/api/v1/knowledge/groups", headers=user.headers)
    assert groups.json() == []


async def test_cannot_operate_other_users_group(client, session, user, other_user):
    """他人分组不可见也不可改删：列表里没有，PATCH/DELETE 均返回 404。"""
    foreign = (await _create_group(client, other_user.headers, "Foreign Group")).json()

    listing = await client.get("/api/v1/knowledge/groups", headers=user.headers)
    assert listing.json() == []

    update = await client.patch(
        f"/api/v1/knowledge/groups/{foreign['id']}",
        headers=user.headers,
        json={"name": "Hacked", "description": None},
    )
    assert update.status_code == 404

    delete = await client.delete(
        f"/api/v1/knowledge/groups/{foreign['id']}", headers=user.headers
    )
    assert delete.status_code == 404

    theirs = await client.get("/api/v1/knowledge/groups", headers=other_user.headers)
    assert [item["id"] for item in theirs.json()] == [foreign["id"]]
    assert theirs.json()[0]["name"] == "Foreign Group"


async def test_delete_unknown_group_returns_404(client, user):
    """删除不存在的分组返回 404，而不是静默成功。"""
    response = await client.delete(
        f"/api/v1/knowledge/groups/{uuid.uuid4()}", headers=user.headers
    )

    assert response.status_code == 404
