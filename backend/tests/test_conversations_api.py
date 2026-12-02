"""会话/聊天 API 集成测试。

覆盖会话 CRUD、批量 pin/unpin/delete、消息分页游标、消息重试、流式对话发起、
活跃 run 查询、run 停止/恢复与引用列表；重点验证按用户隔离、删除清理 run 数据、
非法 id 处理以及 mode / title 校验。所有模型服务调用都被替身阻断。
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app.models import (
    ChatRun,
    Citation,
    Conversation,
    Document,
    Message,
    MessageSource,
    ModelConfig,
)
from app.routers import conversations as conversations_router

pytestmark = pytest.mark.integration

API = "/api/v1/conversations"


# --------------------------------------------------------------------------- #
# 替身与种子数据
# --------------------------------------------------------------------------- #
class FakeCheckpointer:
    """记录被删除 thread 的替身 checkpoint saver（conftest 的 runtime 默认为 None）。"""

    def __init__(self):
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


async def create_conversation(client, headers, **overrides):
    """通过 API 建会话并断言 201。"""
    payload = {"title": "会话", "mode": "normal"} | overrides
    response = await client.post(API, json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def seed_model(session, user_id):
    """为指定用户建一张已测试并启用的聊天卡片（同一用户复用一张）。"""
    existing = await session.scalar(select(ModelConfig).where(
        ModelConfig.user_id == user_id, ModelConfig.kind == "chat", ModelConfig.enabled.is_(True)))
    if existing:
        return existing
    suffix = uuid.uuid4().hex[:8]
    model = ModelConfig(
        user_id=user_id,
        kind="chat",
        name=f"conn-{suffix}",
        base_url="http://127.0.0.1:9/v1",
        model_name=f"model-{suffix}",
        api_key_ciphertext="ciphertext",
        api_key_nonce="nonce",
        enabled=True,
        status="verified",
        context_window_tokens=8000,
    )
    session.add(model)
    await session.commit()
    return model


async def seed_messages(session, conversation_id, pairs):
    """按顺序插入消息（position 由数据库自增），返回 ORM 行列表。"""
    rows = []
    for pair in pairs:
        role, content = pair[0], pair[1]
        status = pair[2] if len(pair) > 2 else "completed"
        message = Message(
            conversation_id=conversation_id, role=role, content=content, status=status
        )
        session.add(message)
        await session.flush()
        rows.append(message)
    await session.commit()
    return rows


async def seed_run(
    session,
    user_id,
    conversation,
    model,
    *,
    status="running",
    owner=None,
    waiting_at=None,
    finished_at=None,
    user_message=None,
    assistant_message=None,
    user_content="历史问题",
    assistant_content="部分输出",
    assistant_status="generating",
):
    """建一条 chat run，可复用已存在的消息行。"""
    if user_message is None:
        user_message = Message(
            conversation_id=conversation.id, role="user", content=user_content, status="completed"
        )
        session.add(user_message)
    if assistant_message is None:
        assistant_message = Message(
            conversation_id=conversation.id,
            role="assistant",
            content=assistant_content,
            status=assistant_status,
        )
        session.add(assistant_message)
    await session.flush()
    run = ChatRun(
        user_id=user_id,
        conversation_id=conversation.id,
        message_id=assistant_message.id,
        user_message_id=user_message.id,
        status=status,
        owner=owner,
        locked_at=datetime.now(UTC) if status == "running" else None,
        waiting_at=waiting_at,
        finished_at=finished_at,
        event_sequence=0,
    )
    session.add(run)
    await session.commit()
    return SimpleNamespace(
        run=run, user_message=user_message, assistant=assistant_message, conversation=conversation
    )


async def reload(session, model, pk):
    """绕过 identity map 读回最新值。"""
    return await session.scalar(
        select(model).where(model.id == pk).execution_options(populate_existing=True)
    )


async def conversation_exists(session, conversation_id):
    """只查主键判断会话是否还在。"""
    return (
        await session.scalar(select(Conversation.id).where(Conversation.id == conversation_id))
        is not None
    )


async def message_ids(session, conversation_id):
    """按 position 返回会话内的消息 id 列表。"""
    rows = (
        await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.position)
            .execution_options(populate_existing=True)
        )
    ).all()
    return [row.id for row in rows]


# --------------------------------------------------------------------------- #
# 列表 / 创建 / 详情 / 更新
# --------------------------------------------------------------------------- #
async def test_conversation_endpoints_require_authentication(client):
    """未携带令牌的会话接口一律返回 401。"""
    assert (await client.get(API)).status_code == 401
    assert (await client.post(API, json={"title": "x"})).status_code == 401


async def test_create_list_and_user_isolation(client, session, user, other_user):
    """创建返回 201 并规范化标题；列表只包含当前用户自己的会话。"""
    first = await create_conversation(client, user.headers, title="  第一个会话  ")
    assert first["user_id"] == str(user.id)
    assert first["title"] == "第一个会话"
    assert first["mode"] == "normal"
    assert first["pinned"] is False

    second = await create_conversation(client, user.headers, title="ACM 分析", mode="acm_analysis")
    assert second["mode"] == "acm_analysis"

    mine = (await client.get(API, headers=user.headers)).json()
    assert {item["id"] for item in mine} == {first["id"], second["id"]}

    assert (await client.get(API, headers=other_user.headers)).json() == []
    foreign = await create_conversation(client, other_user.headers, title="他人的会话")
    assert [item["id"] for item in (await client.get(API, headers=other_user.headers)).json()] == [
        foreign["id"]
    ]
    assert {item["id"] for item in (await client.get(API, headers=user.headers)).json()} == {
        first["id"],
        second["id"],
    }


async def test_create_accepts_all_modes_and_max_length_title(client, user):
    """mode 只接受三种取值；200 字符标题边界可用。"""
    for mode in ("normal", "acm_analysis", "acm_solution"):
        created = await create_conversation(client, user.headers, title="标" * 200, mode=mode)
        assert created["mode"] == mode
        assert len(created["title"]) == 200


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "   "},
        {"title": ""},
        {"title": "x" * 201},
        {"title": "ok", "mode": "acm"},
        {"title": "ok", "unknown": 1},
    ],
)
async def test_create_validates_title_and_mode(client, user, payload):
    """空白/超长标题、非法 mode 与未知字段都在 schema 层被拒绝。"""
    response = await client.post(API, json=payload, headers=user.headers)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_list_orders_pinned_first_then_updated_at(client, session, user):
    """列表先按置顶、再按 updated_at 倒序。"""
    first = await create_conversation(client, user.headers, title="第一个")
    second = await create_conversation(client, user.headers, title="第二个")
    third = await create_conversation(client, user.headers, title="第三个")
    for conversation, moment in (
        (first, datetime(2020, 1, 1, tzinfo=UTC)),
        (second, datetime(2020, 1, 2, tzinfo=UTC)),
        (third, datetime(2020, 1, 3, tzinfo=UTC)),
    ):
        item = await session.get(Conversation, UUID(conversation["id"]))
        item.updated_at = moment
    await session.commit()

    pinned = await client.post(
        f"{API}/bulk", json={"conversation_ids": [first["id"]], "action": "pin"}, headers=user.headers
    )
    assert pinned.status_code == 200

    listed = (await client.get(API, headers=user.headers)).json()
    assert [item["id"] for item in listed] == [first["id"], third["id"], second["id"]]


async def test_get_conversation_hides_other_users(client, user, other_user):
    """他人会话与不存在的 id 都返回 404，不泄露存在性。"""
    created = await create_conversation(client, user.headers)

    mine = await client.get(f"{API}/{created['id']}", headers=user.headers)
    assert mine.status_code == 200
    assert mine.json()["id"] == created["id"]

    assert (
        await client.get(f"{API}/{created['id']}", headers=other_user.headers)
    ).status_code == 404
    assert (
        await client.get(f"{API}/{uuid.uuid4()}", headers=user.headers)
    ).status_code == 404


async def test_update_only_changes_title_and_pinned(client, session, user, other_user):
    """PATCH 只接受 title/pinned；空更新、仅 mode 与空白标题被拒绝，他人会话 404。"""
    created = await create_conversation(client, user.headers, title="原标题", mode="acm_analysis")
    cid = created["id"]

    response = await client.patch(
        f"{API}/{cid}", json={"title": "  新标题  ", "pinned": True}, headers=user.headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "新标题"
    assert body["pinned"] is True
    assert body["mode"] == "acm_analysis"

    item = await reload(session, Conversation, UUID(cid))
    assert item.title == "新标题"
    assert item.pinned is True
    assert item.mode == "acm_analysis"

    for payload in ({}, {"mode": "normal"}, {"title": "   "}):
        assert (
            await client.patch(f"{API}/{cid}", json=payload, headers=user.headers)
        ).status_code == 422

    unpinned = await client.patch(f"{API}/{cid}", json={"pinned": False}, headers=user.headers)
    assert unpinned.status_code == 200
    assert unpinned.json()["pinned"] is False

    assert (
        await client.patch(f"{API}/{cid}", json={"title": "劫持"}, headers=other_user.headers)
    ).status_code == 404
    item = await reload(session, Conversation, UUID(cid))
    assert item.title == "新标题"


# --------------------------------------------------------------------------- #
# 批量操作
# --------------------------------------------------------------------------- #
async def test_bulk_pin_unpin_scopes_to_owner_and_tolerates_bad_ids(
    client, session, user, other_user
):
    """批量 pin/unpin 只影响自己的会话，重复/不存在/他人 id 都不会报错。"""
    mine = [await create_conversation(client, user.headers, title=f"我的 {index}") for index in range(3)]
    theirs = await create_conversation(client, other_user.headers, title="他人的会话")
    ids = [item["id"] for item in mine]

    pinned = await client.post(
        f"{API}/bulk",
        json={"conversation_ids": [ids[0], ids[1], ids[0]], "action": "pin"},
        headers=user.headers,
    )
    assert pinned.status_code == 200
    assert pinned.json() == {"action": "pin", "affected": 2}
    for index in (0, 1):
        assert (await reload(session, Conversation, UUID(ids[index]))).pinned is True
    assert (await reload(session, Conversation, UUID(ids[2]))).pinned is False

    unknown = str(uuid.uuid4())
    partial = await client.post(
        f"{API}/bulk",
        json={"conversation_ids": [ids[0], unknown], "action": "pin"},
        headers=user.headers,
    )
    assert partial.json()["affected"] == 1

    foreign = await client.post(
        f"{API}/bulk",
        json={"conversation_ids": [theirs["id"], unknown], "action": "pin"},
        headers=user.headers,
    )
    assert foreign.json()["affected"] == 0
    assert (await reload(session, Conversation, UUID(theirs["id"]))).pinned is False

    unpinned = await client.post(
        f"{API}/bulk", json={"conversation_ids": ids, "action": "unpin"}, headers=user.headers
    )
    assert unpinned.json() == {"action": "unpin", "affected": 3}
    for conversation_id in ids:
        assert (await reload(session, Conversation, UUID(conversation_id))).pinned is False

    for payload in (
        {"conversation_ids": [], "action": "pin"},
        {"conversation_ids": ids, "action": "explode"},
    ):
        assert (
            await client.post(f"{API}/bulk", json=payload, headers=user.headers)
        ).status_code == 422


async def test_bulk_delete_scopes_to_owner_and_ignores_unknown_ids(
    client, session, user, other_user
):
    """批量删除只删除自己的会话，未知 id 被忽略，他人会话与消息保持完整。"""
    first = await create_conversation(client, user.headers, title="删除一")
    second = await create_conversation(client, user.headers, title="删除二")
    keep = await create_conversation(client, user.headers, title="保留")
    foreign = await create_conversation(client, other_user.headers, title="他人")
    await seed_messages(session, UUID(first["id"]), [("user", "我的消息")])
    await seed_messages(session, UUID(foreign["id"]), [("user", "他人消息")])

    response = await client.post(
        f"{API}/bulk",
        json={
            "conversation_ids": [
                first["id"],
                second["id"],
                first["id"],
                foreign["id"],
                str(uuid.uuid4()),
            ],
            "action": "delete",
        },
        headers=user.headers,
    )

    assert response.status_code == 200
    assert response.json() == {"action": "delete", "affected": 2}
    assert not await conversation_exists(session, UUID(first["id"]))
    assert not await conversation_exists(session, UUID(second["id"]))
    assert await conversation_exists(session, UUID(keep["id"]))
    assert await conversation_exists(session, UUID(foreign["id"]))
    assert (
        await session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == UUID(first["id"]))
        )
        == 0
    )
    assert (
        await session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == UUID(foreign["id"]))
        )
        == 1
    )


async def test_delete_conversation_cleans_run_data(client, session, user, runtime):
    """删除会话会级联清理消息、run、检查点、缓存事件与临时资料。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    seeded = await seed_run(session, user.id, conversation, model, status="running", owner=uuid.uuid4())
    checkpointer = FakeCheckpointer()
    runtime.checkpointer = checkpointer
    await runtime.cache.save(seeded.run.id, {"answer": "中间结果"})
    await runtime.cache.emit(seeded.run.id, 1, "run.started", {})
    await runtime.temporary.add(user.id, cid, "note.txt", "临时资料", ".txt")

    response = await client.delete(f"{API}/{created['id']}", headers=user.headers)

    assert response.status_code == 204
    assert not await conversation_exists(session, cid)
    assert (
        await session.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == cid)
        )
        == 0
    )
    assert (
        await session.scalar(
            select(func.count()).select_from(ChatRun).where(ChatRun.conversation_id == cid)
        )
        == 0
    )
    assert checkpointer.deleted == [str(seeded.run.id)]
    assert await runtime.cache.load(seeded.run.id) is None
    assert await runtime.cache.events(seeded.run.id, 0) == []
    assert await runtime.temporary.files(user.id, cid) == []
    assert (await client.delete(f"{API}/{created['id']}", headers=user.headers)).status_code == 404


# --------------------------------------------------------------------------- #
# 消息分页与重试
# --------------------------------------------------------------------------- #
async def test_message_pagination_cursor_and_limits(client, session, user, other_user):
    """分页按 position 倒序取页、页内正序，before 游标连续且不重叠。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(session, cid, [("user", f"消息 {index}") for index in range(5)])
    positions = sorted(row.position for row in rows)

    first_page = (
        await client.get(f"{API}/{cid}/messages", params={"limit": 2}, headers=user.headers)
    ).json()
    assert [item["position"] for item in first_page["items"]] == positions[3:]
    assert [item["content"] for item in first_page["items"]] == ["消息 3", "消息 4"]
    assert first_page["has_more"] is True
    assert first_page["next_before"] == positions[3]

    second_page = (
        await client.get(
            f"{API}/{cid}/messages",
            params={"limit": 2, "before": first_page["next_before"]},
            headers=user.headers,
        )
    ).json()
    assert [item["position"] for item in second_page["items"]] == positions[1:3]
    assert second_page["has_more"] is True
    assert second_page["next_before"] == positions[1]

    last_page = (
        await client.get(
            f"{API}/{cid}/messages",
            params={"limit": 2, "before": second_page["next_before"]},
            headers=user.headers,
        )
    ).json()
    assert [item["position"] for item in last_page["items"]] == positions[:1]
    assert last_page["has_more"] is False
    assert last_page["next_before"] is None

    collected = (
        [item["position"] for item in first_page["items"]]
        + [item["position"] for item in second_page["items"]]
        + [item["position"] for item in last_page["items"]]
    )
    # 每页内部 position 递增，按页从新到旧拼接后应无重叠地覆盖全部消息。
    assert collected == [positions[3], positions[4], positions[1], positions[2], positions[0]]
    assert sorted(collected) == positions

    clamped_low = (
        await client.get(f"{API}/{cid}/messages", params={"limit": 0}, headers=user.headers)
    ).json()
    assert len(clamped_low["items"]) == 1
    assert clamped_low["has_more"] is True

    clamped_high = (
        await client.get(f"{API}/{cid}/messages", params={"limit": 500}, headers=user.headers)
    ).json()
    assert len(clamped_high["items"]) == 5
    assert clamped_high["has_more"] is False

    empty = (
        await client.get(f"{API}/{cid}/messages", params={"before": 0}, headers=user.headers)
    ).json()
    assert empty == {"items": [], "has_more": False, "next_before": None}

    assert (
        await client.get(f"{API}/{cid}/messages", headers=other_user.headers)
    ).status_code == 404


async def test_retry_user_message_updates_content_and_truncates(client, session, user):
    """重试用户消息会改写内容并删除其后所有消息；不传内容时沿用原文。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(
        session,
        cid,
        [("user", "旧问题"), ("assistant", "旧回答"), ("user", "后续问题"), ("assistant", "后续回答")],
    )

    response = await client.post(
        f"{API}/{cid}/messages/{rows[0].id}/retry",
        json={"content": "  新问题  "},
        headers=user.headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["content"] == "新问题"
    assert body["mode"] == "normal"
    assert body["problem_id"] is None
    assert body["solution_language"] is None
    assert await message_ids(session, cid) == [rows[0].id]
    assert (await reload(session, Message, rows[0].id)).content == "新问题"

    await seed_messages(session, cid, [("assistant", "追加回答")])
    kept = await client.post(
        f"{API}/{cid}/messages/{rows[0].id}/retry", json={}, headers=user.headers
    )
    assert kept.status_code == 200
    assert kept.json()["content"] == "新问题"
    assert await message_ids(session, cid) == [rows[0].id]


async def test_retry_assistant_message_rules(client, session, user):
    """重试最新助手消息会删除它并复用上一条用户消息；其它情况分别 409/400/404。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(
        session,
        cid,
        [("user", "第一问"), ("assistant", "第一答"), ("user", "第二问"), ("assistant", "第二答")],
    )

    retried = await client.post(
        f"{API}/{cid}/messages/{rows[3].id}/retry", json={}, headers=user.headers
    )
    assert retried.status_code == 200
    assert retried.json()["content"] == "第二问"
    assert await message_ids(session, cid) == [rows[0].id, rows[1].id, rows[2].id]

    stale = await client.post(
        f"{API}/{cid}/messages/{rows[1].id}/retry", json={}, headers=user.headers
    )
    assert stale.status_code == 409
    assert "latest" in stale.json()["message"]

    orphan_conversation = await create_conversation(client, user.headers)
    orphan_rows = await seed_messages(
        session, UUID(orphan_conversation["id"]), [("assistant", "孤立回答")]
    )
    orphan = await client.post(
        f"{API}/{orphan_conversation['id']}/messages/{orphan_rows[0].id}/retry",
        json={},
        headers=user.headers,
    )
    assert orphan.status_code == 400

    missing = await client.post(
        f"{API}/{cid}/messages/{uuid.uuid4()}/retry", json={}, headers=user.headers
    )
    assert missing.status_code == 404


async def test_retry_rejected_while_run_is_active(client, session, user):
    """会话存在活跃 run 时，任何重试都返回 409。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(session, cid, [("user", "问题"), ("assistant", "回答")])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    await seed_run(
        session,
        user.id,
        conversation,
        model,
        status="queued",
        user_message=rows[0],
        assistant_message=rows[1],
    )

    response = await client.post(
        f"{API}/{cid}/messages/{rows[0].id}/retry", json={}, headers=user.headers
    )

    assert response.status_code == 409
    assert "already running" in response.json()["message"]


async def test_retry_rejects_temporary_metadata_in_edited_content(client, session, user, runtime):
    """编辑内容引用临时资料文件名时被隐私闸门拒绝；沿用原文则不触发校验。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(session, cid, [("user", "原问题")])
    await runtime.temporary.add(user.id, cid, "private.txt", "临时资料全文", ".txt")

    rejected = await client.post(
        f"{API}/{cid}/messages/{rows[0].id}/retry",
        json={"content": "请总结 private.txt 的内容"},
        headers=user.headers,
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == "TEMPORARY_METADATA_PERSISTENCE"

    accepted = await client.post(
        f"{API}/{cid}/messages/{rows[0].id}/retry", json={}, headers=user.headers
    )
    assert accepted.status_code == 200
    assert accepted.json()["content"] == "原问题"


# --------------------------------------------------------------------------- #
# 流式对话 / 运行控制
# --------------------------------------------------------------------------- #
async def test_stream_requires_configured_chat_model(client, session, user):
    """没有可用模型时发起对话返回 409，且不落库任何消息或 run。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])

    response = await client.post(
        f"{API}/{created['id']}/messages/stream", json={"content": "你好"}, headers=user.headers
    )

    assert response.status_code == 409
    assert "启用" in response.json()["message"]
    assert (
        await session.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == cid)
        )
        == 0
    )
    assert (
        await session.scalar(
            select(func.count()).select_from(ChatRun).where(ChatRun.conversation_id == cid)
        )
        == 0
    )


async def test_stream_only_uses_the_current_users_enabled_card(client, session, user, other_user):
    """他人的启用卡片和不属于自己的卡片都不会被采用，返回通用 409。"""
    created = await create_conversation(client, user.headers)
    await seed_model(session, other_user.id)

    foreign = await client.post(
        f"{API}/{created['id']}/messages/stream", json={"content": "你好"}, headers=user.headers
    )
    assert foreign.status_code == 409
    assert "启用" in foreign.json()["message"]

    disabled = ModelConfig(
        user_id=user.id, kind="chat", name="disabled", base_url="http://127.0.0.1:9/v1",
        model_name="m", api_key_ciphertext="ciphertext", api_key_nonce="nonce",
        enabled=False, status="verified", context_window_tokens=8000,
    )
    session.add(disabled)
    await session.commit()

    response = await client.post(
        f"{API}/{created['id']}/messages/stream", json={"content": "你好"}, headers=user.headers
    )
    assert response.status_code == 409
    assert "启用" in response.json()["message"]


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "你好", "mode": "acm_solution"},
        {"content": "你好", "mode": "acm_analysis", "solution_language": "python"},
        {"content": "你好", "mode": "normal", "solution_language": "python"},
        {"content": "你好", "mode": "unknown"},
        {"content": "   ", "mode": "normal"},
    ],
)
async def test_stream_validates_mode_and_content(client, session, user, payload):
    """ACM 模式的语言约束、非法 mode 与空白内容都在落库前返回 422。"""
    created = await create_conversation(client, user.headers)
    await seed_model(session, user.id)

    response = await client.post(
        f"{API}/{created['id']}/messages/stream",
        json={**payload},
        headers=user.headers,
    )

    assert response.status_code == 422, response.text


async def test_stream_starts_queued_run_and_returns_sse(
    client, session, user, runtime, monkeypatch
):
    """发起对话创建 queued run、消息与队列任务，并以 SSE 返回订阅流。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)

    async def fake_subscribe(resources, conversation_id, user_id, run_id):
        yield 'event: run.snapshot\ndata: {"status": "queued"}\n\n'

    monkeypatch.setattr(conversations_router, "subscribe", fake_subscribe)

    response = await client.post(
        f"{API}/{created['id']}/messages/stream",
        json={"content": "请解释二分查找"},
        headers=user.headers,
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert "run.snapshot" in response.text

    run = await session.scalar(select(ChatRun).where(ChatRun.conversation_id == cid))
    assert run is not None
    assert run.status == "queued"
    assert run.owner is None
    assert run.event_sequence == 0

    messages = (
        await session.scalars(
            select(Message).where(Message.conversation_id == cid).order_by(Message.position)
        )
    ).all()
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[0].content == "请解释二分查找"
    assert messages[1].status == "generating"
    assert messages[1].model_name_snapshot == model.model_name
    assert messages[1].id == run.message_id

    assert [job[0] for job in runtime.queue.jobs] == ["process_chat_run"]
    assert runtime.queue.jobs[0][1] == (str(run.id),)

    again = await client.post(
        f"{API}/{created['id']}/messages/stream",
        json={"content": "再来一次"},
        headers=user.headers,
    )
    assert again.status_code == 409


async def test_reconnect_run_stream_enforces_ownership(client, session, user, other_user, runtime, monkeypatch):
    """重连已有 run 的 SSE 流只允许本人访问；未知 run 与共享会话路径都 404。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    seeded = await seed_run(session, user.id, conversation, model, status="running", owner=uuid.uuid4())

    async def fake_subscribe(resources, conversation_id, user_id, run_id):
        yield 'event: run.snapshot\ndata: {"status": "running"}\n\n'

    monkeypatch.setattr(conversations_router, "subscribe", fake_subscribe)

    ok = await client.get(f"{API}/{cid}/runs/{seeded.run.id}/stream", headers=user.headers)
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("text/event-stream")
    assert "run.snapshot" in ok.text

    assert (
        await client.get(f"{API}/{cid}/runs/{uuid.uuid4()}/stream", headers=user.headers)
    ).status_code == 404
    assert (
        await client.get(f"{API}/{cid}/runs/{seeded.run.id}/stream", headers=other_user.headers)
    ).status_code == 404


async def test_active_run_snapshot_and_terminal_state(client, session, user, other_user):
    """活跃 run 返回快照；终态 run 不再算活跃；他人会话不可见。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)

    assert (
        await client.get(f"{API}/{cid}/runs/active", headers=user.headers)
    ).json() == {}

    seeded = await seed_run(session, user.id, conversation, model, status="running", owner=uuid.uuid4())
    body = (await client.get(f"{API}/{cid}/runs/active", headers=user.headers)).json()
    assert body["run_id"] == str(seeded.run.id)
    assert body["conversation_id"] == str(cid)
    assert body["message_id"] == str(seeded.assistant.id)
    assert body["status"] == "running"
    assert body["sequence"] == 0
    assert body["content"] == "部分输出"
    assert body["code"] is None

    await session.execute(
        update(ChatRun)
        .where(ChatRun.id == seeded.run.id)
        .values(status="completed", finished_at=datetime.now(UTC))
    )
    await session.commit()
    assert (
        await client.get(f"{API}/{cid}/runs/active", headers=user.headers)
    ).json() == {}
    assert (
        await client.get(f"{API}/{cid}/runs/active", headers=other_user.headers)
    ).status_code == 404


async def test_stop_run_cancels_run_and_sets_stop_marker(client, session, user, other_user, runtime):
    """停止运行写入 cancelled、置 stop 标记并清理上下文缓存；无活跃 run 时仍返回 202。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    seeded = await seed_run(session, user.id, conversation, model, status="running", owner=uuid.uuid4())
    await runtime.cache.save(seeded.run.id, {"answer": "中间结果"})

    response = await client.post(f"{API}/{cid}/run/stop", headers=user.headers)

    assert response.status_code == 202
    assert response.json() == {"status": "cancelled"}
    run = await reload(session, ChatRun, seeded.run.id)
    assert run.status == "cancelled"
    assert run.error_code is None
    assert run.finished_at is not None
    assert run.event_sequence == 1
    assert (await reload(session, Message, seeded.assistant.id)).status == "cancelled"
    assert await runtime.ephemeral.exists(f"codeatlas:ephemeral:stop:{seeded.run.id}") == 1
    assert await runtime.cache.load(seeded.run.id) is None

    other = await create_conversation(client, user.headers)
    assert (
        await client.post(f"{API}/{other['id']}/run/stop", headers=user.headers)
    ).json() == {"status": "cancelled"}
    assert (
        await client.post(f"{API}/{cid}/run/stop", headers=other_user.headers)
    ).status_code == 404


async def test_resume_waiting_run_requeues(client, session, user, runtime):
    """恢复等待资料的 run：清检查点与缓存、重置租约并重新入队。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    seeded = await seed_run(
        session,
        user.id,
        conversation,
        model,
        status="waiting_context",
        waiting_at=datetime.now(UTC),
    )
    await runtime.temporary.add(user.id, cid, "notes.txt", "临时内容", ".txt")
    await runtime.cache.save(seeded.run.id, {"answer": "旧上下文"})
    await runtime.cache.emit(seeded.run.id, 1, "run.started", {})
    checkpointer = FakeCheckpointer()
    runtime.checkpointer = checkpointer

    response = await client.post(f"{API}/{cid}/run/resume", headers=user.headers)

    assert response.status_code == 202
    body = response.json()
    assert body["run_id"] == str(seeded.run.id)
    assert body["conversation_id"] == str(cid)
    assert body["message_id"] == str(seeded.assistant.id)
    assert body["status"] == "queued"
    assert body["content"] == ""
    assert body["code"] is None

    run = await reload(session, ChatRun, seeded.run.id)
    assert run.status == "queued"
    assert run.owner is None
    assert run.locked_at is None
    assert run.error_code is None
    assert checkpointer.deleted == [str(seeded.run.id)]
    assert await runtime.cache.load(seeded.run.id) is None
    assert await runtime.cache.events(seeded.run.id, 0) == []
    assert runtime.queue.jobs[-1][0] == "process_chat_run"
    assert runtime.queue.jobs[-1][1] == (str(seeded.run.id),)

    other = await create_conversation(client, user.headers)
    assert (
        await client.post(f"{API}/{other['id']}/run/resume", headers=user.headers)
    ).status_code == 409


async def test_resume_requires_waiting_state_and_reuploaded_files(client, session, user, runtime):
    """没有等待中的 run 或临时资料已丢失时，恢复请求返回 409。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    model = await seed_model(session, user.id)
    conversation = await reload(session, Conversation, cid)
    seeded = await seed_run(
        session, user.id, conversation, model, status="waiting_context", waiting_at=datetime.now(UTC)
    )

    response = await client.post(f"{API}/{cid}/run/resume", headers=user.headers)

    assert response.status_code == 409
    assert "临时文件" in response.json()["message"]
    run = await reload(session, ChatRun, seeded.run.id)
    assert run.status == "waiting_context"


# --------------------------------------------------------------------------- #
# 引用列表
# --------------------------------------------------------------------------- #
async def test_message_citations_returns_owned_sources(client, session, user, other_user):
    """引用按 rank 排序返回，过滤无效记录，并用快照补全文件名。"""
    created = await create_conversation(client, user.headers)
    cid = UUID(created["id"])
    rows = await seed_messages(session, cid, [("assistant", "带引用的回答")])
    chunk_a, chunk_b = uuid.uuid4(), uuid.uuid4()
    session.add_all(
        [
            Citation(
                message_id=rows[0].id,
                chunk_id_snapshot=chunk_b,
                quote="第二个引用",
                score=0.9,
                rank=2,
                locator={"page": 2},
                original_filename_snapshot="b.md",
                document_title_snapshot="B",
            ),
            Citation(
                message_id=rows[0].id,
                chunk_id_snapshot=chunk_a,
                quote="第一个引用",
                score=0.5,
                rank=1,
                locator={"page": 1},
                original_filename_snapshot="a.md",
                document_title_snapshot="A",
                document_kind_snapshot="material",
            ),
            Citation(
                message_id=rows[0].id,
                chunk_id_snapshot=uuid.uuid4(),
                quote="无效引用",
                score=0.0,
                rank=3,
                is_valid=False,
            ),
        ]
    )
    await session.commit()

    response = await client.get(
        f"{API}/{cid}/messages/{rows[0].id}/citations", headers=user.headers
    )

    assert response.status_code == 200
    items = response.json()
    assert [item["rank"] for item in items] == [1, 2]
    first = items[0]
    assert first["file_name"] == "a.md"
    assert first["chunk_id"] == str(chunk_a)
    assert first["document_title"] == "A"
    assert first["quote"] == "第一个引用"
    assert first["locator"] == {"page": 1}
    assert first["explicitly_cited"] is True
    assert first["citation_marker"] == f"[cite:{chunk_a}]"
    assert first["source_deleted"] is True
    assert first["kind"] == "material"

    assert (
        await client.get(
            f"{API}/{cid}/messages/{rows[0].id}/citations", headers=other_user.headers
        )
    ).status_code == 404

    other_conversation = await create_conversation(client, user.headers)
    empty = await client.get(
        f"{API}/{other_conversation['id']}/messages/{rows[0].id}/citations",
        headers=user.headers,
    )
    assert empty.status_code == 200
    assert empty.json() == []


async def test_conversation_sources_aggregate_documents_and_temporary_files(
    client, session, user, other_user, runtime
):
    """会话来源按文档去重：标注是否被引用、是否已删除，并附临时文件。"""
    conversation = await create_conversation(client, user.headers)
    cid = UUID(conversation["id"])
    rows = await seed_messages(session, cid, [("user", "问题"), ("assistant", "回答")])
    material = Document(user_id=user.id, kind="material", title="资料A", filename="a.md")
    code = Document(user_id=user.id, kind="code", title="代码B", filename="b.cpp")
    removed = Document(user_id=user.id, kind="material", title="旧资料", filename="c.md")
    session.add_all([material, code, removed])
    await session.flush()
    removed.deleted_at = datetime.now(UTC)
    session.add_all([
        MessageSource(
            message_id=rows[-1].id, document_id=material.id, kind="material",
            title_snapshot="资料A", filename_snapshot="a.md", cited=True, best_score=0.5,
        ),
        MessageSource(
            message_id=rows[-1].id, document_id=code.id, kind="code",
            title_snapshot="代码B", filename_snapshot="b.cpp", cited=False, best_score=0.2,
        ),
        MessageSource(
            message_id=rows[-1].id, document_id=removed.id, kind="material",
            title_snapshot="旧资料", filename_snapshot="c.md", cited=False, best_score=0.1,
        ),
        Citation(
            message_id=rows[-1].id, document_id_snapshot=material.id, document_title_snapshot="资料A",
            original_filename_snapshot="a.md", document_kind_snapshot="material",
            quote="被引用的片段", score=0.5, rank=1,
        ),
    ])
    await session.commit()
    await runtime.temporary.add(user.id, cid, "题解.md", "临时内容", ".md")

    response = await client.get(f"{API}/{cid}/sources", headers=user.headers)
    assert response.status_code == 200
    body = response.json()
    documents = {item["title"]: item for item in body["documents"]}
    assert set(documents) == {"资料A", "代码B", "旧资料"}
    assert documents["资料A"]["cited"] is True
    assert documents["资料A"]["kind"] == "material"
    assert documents["资料A"]["hits"] == 1
    assert documents["资料A"]["quotes"][0]["quote"] == "被引用的片段"
    assert documents["代码B"]["cited"] is False
    assert documents["代码B"]["kind"] == "code"
    assert documents["旧资料"]["deleted"] is True
    assert body["documents"][0]["title"] == "资料A"  # cited first
    assert [item["original_filename"] for item in body["temporary_files"]] == ["题解.md"]

    assert (await client.get(f"{API}/{cid}/sources", headers=other_user.headers)).status_code == 404


async def test_conversation_sources_returns_empty_for_fresh_conversation(client, user):
    conversation = await create_conversation(client, user.headers)
    response = await client.get(f"{API}/{conversation['id']}/sources", headers=user.headers)
    assert response.status_code == 200
    assert response.json() == {"documents": [], "temporary_files": []}
