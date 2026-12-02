"""聊天运行时测试。

覆盖 RunCache 的 save/load/emit/events/clear 与 stop 标记、栅栏写入
（fenced_cache_save / owner 校验）、run 的创建与派发、租约心跳、状态流转
以及清理任务。Redis 相关用 fakeredis，数据库相关用隔离测试库的 session 夹具。
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.chat_runtime import service
from app.chat_runtime.infrastructure import fenced_cache_save, validate_ephemeral_redis
from app.models import ChatModel, ChatRun, Conversation, Message, ModelConnection
from app.schemas import ChatRequest

pytestmark = pytest.mark.integration


# --------------------------------------------------------------------------- #
# 数据库种子与查询辅助
# --------------------------------------------------------------------------- #
async def seed_model(session, user_id):
    """为指定用户建一条可用的连接与已验证的 chat model。"""
    suffix = uuid.uuid4().hex[:8]
    connection = ModelConnection(
        user_id=user_id,
        name=f"conn-{suffix}",
        base_url="http://127.0.0.1:9/v1",
        api_key_ciphertext="ciphertext",
        api_key_nonce="nonce",
        status="active",
    )
    session.add(connection)
    await session.flush()
    model = ChatModel(
        connection_id=connection.id,
        name=f"model-{suffix}",
        status="verified",
        capabilities={"chat": "verified", "tool_calling": "verified", "tool_result": "verified"},
        context_window_tokens=8000,
    )
    session.add(model)
    await session.commit()
    return model


async def seed_conversation(session, user_id, model=None):
    """建一个会话，可选绑定已就绪的 chat model。"""
    conversation = Conversation(
        user_id=user_id,
        title="运行测试会话",
        mode="normal",
        selected_chat_model_id=model.id if model else None,
    )
    session.add(conversation)
    await session.commit()
    return conversation


async def seed_run(
    session,
    user,
    *,
    status="queued",
    owner=None,
    locked_at=None,
    waiting_at=None,
    finished_at=None,
    active_ms=0,
    model_calls=0,
    tool_calls=0,
    tool_rounds=0,
):
    """建一套独立会话 + 两条消息 + 一条 run，返回所有对象。"""
    model = await seed_model(session, user.id)
    conversation = await seed_conversation(session, user.id, model)
    user_message = Message(
        conversation_id=conversation.id, role="user", content="问题", status="completed"
    )
    assistant = Message(
        conversation_id=conversation.id, role="assistant", content="", status="generating"
    )
    session.add_all([user_message, assistant])
    await session.flush()
    run = ChatRun(
        user_id=user.id,
        conversation_id=conversation.id,
        message_id=assistant.id,
        user_message_id=user_message.id,
        chat_model_id=model.id,
        status=status,
        owner=owner,
        locked_at=locked_at,
        waiting_at=waiting_at,
        finished_at=finished_at,
        active_ms=active_ms,
        model_calls=model_calls,
        tool_calls=tool_calls,
        tool_rounds=tool_rounds,
        event_sequence=0,
    )
    session.add(run)
    await session.commit()
    return SimpleNamespace(
        run=run,
        conversation=conversation,
        user_message=user_message,
        assistant=assistant,
        model=model,
    )


async def refetch(session, model, pk):
    """绕过 identity map 读回最新值。"""
    return await session.scalar(
        select(model).where(model.id == pk).execution_options(populate_existing=True)
    )


async def row_exists(session, model, pk):
    """只查主键，避免 ORM 对象缓存干扰删除断言。"""
    return await session.scalar(select(model.id).where(model.id == pk)) is not None


class FakeCheckpointer:
    """记录 adelete_thread 调用的替身 checkpoint saver。"""

    def __init__(self):
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


class ConfigRedis:
    """只实现 config_get 的 Redis 替身，用于验证持久化配置检查。"""

    def __init__(self, config=None, error=None):
        self.config = config
        self.error = error
        self.queries: list[tuple] = []

    async def config_get(self, *names):
        self.queries.append(tuple(names))
        if self.error is not None:
            raise self.error
        return self.config


# --------------------------------------------------------------------------- #
# RunCache 纯逻辑
# --------------------------------------------------------------------------- #
async def test_run_cache_save_load_roundtrip(runtime):
    """save 写入带 TTL 的上下文 key，load 原样读回；缺失 key 返回 None。"""
    run_id = uuid.uuid4()
    context = {"messages": [{"role": "user", "content": "你好，世界"}], "chunks": {}, "answer": ""}

    await runtime.cache.save(run_id, context)

    assert await runtime.cache.load(run_id) == context
    key = f"codeatlas:ephemeral:run:{run_id}:context"
    assert await runtime.ephemeral.get(key) is not None
    ttl = await runtime.ephemeral.ttl(key)
    assert 0 < ttl <= 86400
    assert await runtime.cache.load(uuid.uuid4()) is None


async def test_run_cache_ttl_follows_temporary_file_deadline(runtime):
    """带临时文件时 TTL 收缩到文件 3 天上限的剩余时间，而不是固定 24 小时。"""
    run_id = uuid.uuid4()

    await runtime.cache.save(run_id, {"files": [{"id": "f1", "created_at": time.time() - 259100}]})

    ttl = await runtime.ephemeral.ttl(runtime.cache.key(run_id))
    assert 0 < ttl <= 200


async def test_run_cache_save_rejects_expired_temporary_context(runtime):
    """临时资料已过 3 天上限时拒绝保存，并保持缓存为空。"""
    run_id = uuid.uuid4()

    with pytest.raises(RuntimeError, match="TEMPORARY_CONTEXT_LOST"):
        await runtime.cache.save(run_id, {"files": [{"id": "f", "created_at": time.time() - 259201}]})

    assert await runtime.cache.load(run_id) is None


async def test_run_cache_save_blocked_by_stop_marker(runtime):
    """stop 标记存在时 save 抛 CancelledError 且不写入；标记移除后恢复可写。"""
    run_id = uuid.uuid4()
    stop_key = f"codeatlas:ephemeral:stop:{run_id}"
    await runtime.ephemeral.set(stop_key, "1", ex=86400)

    with pytest.raises(asyncio.CancelledError):
        await runtime.cache.save(run_id, {"answer": "不应写入"})
    assert await runtime.cache.load(run_id) is None

    await runtime.ephemeral.delete(stop_key)
    await runtime.cache.save(run_id, {"answer": "现在可以写入"})
    assert await runtime.cache.load(run_id) == {"answer": "现在可以写入"}


async def test_run_cache_emit_events_filters_by_sequence_and_trims(runtime):
    """事件按 sequence 过滤，只保留最近 128 条，并带 24 小时 TTL。"""
    run_id = uuid.uuid4()

    for sequence in range(1, 131):
        await runtime.cache.emit(run_id, sequence, "run.step", {"value": sequence})

    events = await runtime.cache.events(run_id, 0)
    assert len(events) == 128
    assert events[0]["sequence"] == 3
    assert events[-1]["sequence"] == 130
    assert events[0]["name"] == "run.step"
    assert events[0]["data"] == {"value": 3}
    assert await runtime.cache.events(run_id, 129) == [events[-1]]
    assert await runtime.cache.events(run_id, 130) == []
    assert await runtime.ephemeral.ttl(runtime.cache.key(run_id, "events")) > 0


async def test_run_cache_clear_removes_context_and_events(runtime):
    """clear 同时删除上下文与事件列表。"""
    run_id = uuid.uuid4()
    await runtime.cache.save(run_id, {"answer": "x"})
    await runtime.cache.emit(run_id, 1, "run.started", {})

    await runtime.cache.clear(run_id)

    assert await runtime.cache.load(run_id) is None
    assert await runtime.cache.events(run_id, 0) == []
    assert await runtime.ephemeral.exists(runtime.cache.key(run_id)) == 0
    assert await runtime.ephemeral.exists(runtime.cache.key(run_id, "events")) == 0


async def test_validate_ephemeral_redis_accepts_non_persistent_config():
    """appendonly=no 且 save 为空时检查通过，并确实查询了两个配置项。"""
    redis = ConfigRedis({"appendonly": "no", "save": ""})

    await validate_ephemeral_redis(redis)

    assert redis.queries == [("appendonly", "save")]


@pytest.mark.parametrize(
    "config",
    [
        {"appendonly": "yes", "save": ""},
        {"appendonly": "no", "save": "3600 1"},
    ],
)
async def test_validate_ephemeral_redis_rejects_persistent_config(config):
    """任何持久化配置（AOF 或 RDB）都必须被拒绝。"""
    with pytest.raises(RuntimeError, match="EPHEMERAL_REDIS_MUST_NOT_PERSIST"):
        await validate_ephemeral_redis(ConfigRedis(config))


async def test_validate_ephemeral_redis_rejects_unverifiable_config():
    """无法读取配置时按不可验证处理，而不是默认放行。"""
    with pytest.raises(RuntimeError, match="EPHEMERAL_REDIS_CONFIG_UNVERIFIABLE"):
        await validate_ephemeral_redis(ConfigRedis(error=RuntimeError("unknown command CONFIG")))


def test_tools_allowed_requires_both_tool_probes():
    """工具准入要求 tool_calling 与 tool_result 同时 verified。"""
    assert service.tools_allowed({"tool_calling": "verified", "tool_result": "verified"})
    assert not service.tools_allowed({"tool_calling": "verified"})
    assert not service.tools_allowed({"tool_calling": "verified", "tool_result": "failed"})
    assert not service.tools_allowed({})
    assert not service.tools_allowed(None)


# --------------------------------------------------------------------------- #
# 栅栏写入
# --------------------------------------------------------------------------- #
async def test_fenced_cache_save_requires_matching_owner_and_running(session, user, runtime):
    """状态非 running 或 owner 不匹配时抛 CancelledError，且不写缓存。"""
    queued = await seed_run(session, user, status="queued")

    with pytest.raises(asyncio.CancelledError):
        await fenced_cache_save(runtime.cache, queued.run.id, uuid.uuid4(), {"answer": "x"})
    assert await runtime.cache.load(queued.run.id) is None

    owner = uuid.uuid4()
    running = await seed_run(session, user, status="running", owner=owner)
    with pytest.raises(asyncio.CancelledError):
        await fenced_cache_save(runtime.cache, running.run.id, uuid.uuid4(), {"answer": "x"})
    assert await runtime.cache.load(running.run.id) is None


async def test_fenced_cache_save_persists_for_running_owner(session, user, runtime):
    """owner 与 running 状态都匹配时正常写入。"""
    owner = uuid.uuid4()
    seeded = await seed_run(session, user, status="running", owner=owner)
    context = {"messages": [], "answer": "阶段结果"}

    await fenced_cache_save(runtime.cache, seeded.run.id, owner, context)

    assert await runtime.cache.load(seeded.run.id) == context


async def test_fenced_cache_save_rejects_missing_run(session, runtime):
    """run 不存在时同样按被取消处理。"""
    with pytest.raises(asyncio.CancelledError):
        await fenced_cache_save(runtime.cache, uuid.uuid4(), uuid.uuid4(), {"answer": "x"})


# --------------------------------------------------------------------------- #
# start_run
# --------------------------------------------------------------------------- #
async def test_start_run_creates_queued_run_and_messages(session, user, runtime):
    """发起对话会落库用户/助手消息与 queued run，并投递只含 run id 的队列任务。"""
    model = await seed_model(session, user.id)
    conversation = await seed_conversation(session, user.id, model)

    run = await service.start_run(
        runtime, session, conversation.id, user.id, ChatRequest(content="  请解释动态规划  ")
    )

    assert run.status == "queued"
    assert run.owner is None
    assert run.event_sequence == 0
    fresh = await refetch(session, ChatRun, run.id)
    assert fresh.context_required is False

    messages = (
        await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.position)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[0].content == "请解释动态规划"
    assert messages[1].status == "generating"
    assert messages[1].id == run.message_id
    assert messages[1].chat_model_id == model.id
    assert messages[1].model_name_snapshot == model.name

    refreshed = await refetch(session, Conversation, conversation.id)
    assert refreshed.selected_chat_model_id == model.id

    assert [job[0] for job in runtime.queue.jobs] == ["process_chat_run"]
    assert runtime.queue.jobs[0][1] == (str(run.id),)


async def test_start_run_rejects_second_active_run(session, user, runtime):
    """同一会话已有活跃 run 时再次发起返回 409。"""
    seeded = await seed_run(session, user, status="queued")

    with pytest.raises(HTTPException) as error:
        await service.start_run(
            runtime, session, seeded.conversation.id, user.id, ChatRequest(content="再来一次")
        )

    assert error.value.status_code == 409
    assert "运行" in error.value.detail


async def test_start_run_requires_configured_chat_model(session, user, runtime):
    """没有已验证模型时拒绝发起，返回 409 配置提示。"""
    conversation = await seed_conversation(session, user.id, None)

    with pytest.raises(HTTPException) as error:
        await service.start_run(
            runtime, session, conversation.id, user.id, ChatRequest(content="你好")
        )

    assert error.value.status_code == 409
    assert "configure" in error.value.detail


async def test_start_run_rejects_invalid_acm_context(session, user, runtime):
    """ACM 解题模式缺少语言时在落库前返回 422。"""
    model = await seed_model(session, user.id)
    conversation = await seed_conversation(session, user.id, model)

    with pytest.raises(HTTPException) as error:
        await service.start_run(
            runtime,
            session,
            conversation.id,
            user.id,
            ChatRequest(content="题目内容", mode="acm_solution"),
        )

    assert error.value.status_code == 422
    assert await session.scalar(
        select(Message.id).where(Message.conversation_id == conversation.id)
    ) is None


# --------------------------------------------------------------------------- #
# dispatch / cleanup
# --------------------------------------------------------------------------- #
async def test_dispatch_chat_runs_requeues_stale_and_expires_waiting(session, user, runtime):
    """派发只捞到期任务：失联 running 重新排队，超时等待置失败，其余不动。"""
    now = datetime.now(UTC)
    stale_owner = uuid.uuid4()
    fresh_owner = uuid.uuid4()
    stale = await seed_run(
        session, user, status="running", owner=stale_owner, locked_at=now - timedelta(seconds=30)
    )
    fresh = await seed_run(
        session, user, status="running", owner=fresh_owner, locked_at=now - timedelta(seconds=5)
    )
    expired = await seed_run(session, user, status="waiting_context", waiting_at=now - timedelta(days=8))
    waiting = await seed_run(session, user, status="waiting_context", waiting_at=now)
    queued = await seed_run(session, user, status="queued")

    await service.dispatch_chat_runs({"chat_runtime": runtime})

    stale_row = await refetch(session, ChatRun, stale.run.id)
    assert stale_row.status == "queued"
    assert stale_row.owner is None
    assert stale_row.active_ms == 20_000

    fresh_row = await refetch(session, ChatRun, fresh.run.id)
    assert fresh_row.status == "running"
    assert fresh_row.owner == fresh_owner

    expired_row = await refetch(session, ChatRun, expired.run.id)
    assert expired_row.status == "failed"
    assert expired_row.error_code == "CONTEXT_WAIT_EXPIRED"
    assert expired_row.finished_at is not None
    expired_message = await refetch(session, Message, expired.assistant.id)
    assert expired_message.status == "failed"

    waiting_row = await refetch(session, ChatRun, waiting.run.id)
    assert waiting_row.status == "waiting_context"
    queued_row = await refetch(session, ChatRun, queued.run.id)
    assert queued_row.status == "queued"

    assert [name for name, _args, _kwargs in runtime.queue.jobs] == [
        "process_chat_run",
        "process_chat_run",
    ]
    assert {args[0] for _name, args, _kwargs in runtime.queue.jobs} == {
        str(stale.run.id),
        str(queued.run.id),
    }


async def test_cleanup_chat_runs_deletes_only_expired_terminal_runs(session, user, runtime):
    """清理删除超过保留期的终态 run 及其缓存/检查点，保留未到期与活跃 run。"""
    now = datetime.now(UTC)
    old = await seed_run(
        session, user, status="completed", finished_at=now - timedelta(seconds=86401)
    )
    recent = await seed_run(session, user, status="failed", finished_at=now - timedelta(seconds=10))
    running = await seed_run(session, user, status="running", owner=uuid.uuid4(), locked_at=now)
    waiting = await seed_run(session, user, status="waiting_context", waiting_at=now)
    await runtime.cache.save(old.run.id, {"answer": "旧上下文"})
    await runtime.cache.emit(old.run.id, 1, "run.started", {})
    await runtime.cache.save(recent.run.id, {"answer": "新上下文"})
    checkpointer = FakeCheckpointer()
    runtime.checkpointer = checkpointer

    await service.cleanup_chat_runs({"chat_runtime": runtime})

    assert not await row_exists(session, ChatRun, old.run.id)
    assert await row_exists(session, ChatRun, recent.run.id)
    assert await row_exists(session, ChatRun, running.run.id)
    assert await row_exists(session, ChatRun, waiting.run.id)
    assert checkpointer.deleted == [str(old.run.id)]
    assert await runtime.cache.load(old.run.id) is None
    assert await runtime.cache.events(old.run.id, 0) == []
    assert await runtime.cache.load(recent.run.id) == {"answer": "新上下文"}


# --------------------------------------------------------------------------- #
# 状态流转、租约与计数
# --------------------------------------------------------------------------- #
async def test_transition_requires_owner_and_running_status(session, user):
    """只有 owner 匹配且仍 running 的 run 才能流转，重复流转返回 False。"""
    owner = uuid.uuid4()
    seeded = await seed_run(session, user, status="running", owner=owner)

    assert await service.transition(seeded.run.id, uuid.uuid4(), "failed", "CHAT_RUNTIME_ERROR") is False
    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.status == "running"

    assert await service.transition(seeded.run.id, owner, "failed", "CHAT_RUNTIME_ERROR") is True
    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.status == "failed"
    assert row.error_code == "CHAT_RUNTIME_ERROR"
    assert row.finished_at is not None
    message = await refetch(session, Message, seeded.assistant.id)
    assert message.status == "failed"

    assert await service.transition(seeded.run.id, owner, "cancelled", None) is False


async def test_transition_to_waiting_context_records_waiting_at(session, user):
    """等待临时资料的状态流转只写 waiting_at，不写 finished_at。"""
    owner = uuid.uuid4()
    seeded = await seed_run(session, user, status="running", owner=owner)

    assert (
        await service.transition(
            seeded.run.id, owner, "waiting_context", "TEMPORARY_CONTEXT_LOST"
        )
        is True
    )

    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.status == "waiting_context"
    assert row.waiting_at is not None
    assert row.finished_at is None
    assert row.error_code == "TEMPORARY_CONTEXT_LOST"
    message = await refetch(session, Message, seeded.assistant.id)
    assert message.status == "waiting_context"


async def test_heartbeat_extends_lease_and_stops_when_owner_is_fenced(session, user, runtime):
    """心跳持续刷新 locked_at/active_ms；owner 被夺走后置 stop 标记并退出。"""
    owner = uuid.uuid4()
    started = datetime.now(UTC)
    seeded = await seed_run(session, user, status="running", owner=owner, locked_at=started)

    stop_event = asyncio.Event()
    task = asyncio.create_task(service.heartbeat(runtime, seeded.run.id, owner, stop_event))
    await asyncio.sleep(2.4)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.active_ms >= 2000
    assert row.locked_at > started
    assert not stop_event.is_set()

    await session.execute(
        update(ChatRun).where(ChatRun.id == seeded.run.id).values(status="cancelled", owner=None)
    )
    await session.commit()
    fenced_event = asyncio.Event()
    await asyncio.wait_for(
        service.heartbeat(runtime, seeded.run.id, owner, fenced_event), timeout=5
    )
    assert fenced_event.is_set()


async def test_current_counts_requires_live_owner(session, user):
    """计数只对 owner 匹配且 running 的 run 可读，否则以 CancelledError 取消。"""
    owner = uuid.uuid4()
    seeded = await seed_run(
        session,
        user,
        status="running",
        owner=owner,
        model_calls=1,
        tool_calls=2,
        tool_rounds=1,
    )

    assert await service.current_counts(seeded.run.id, owner) == {
        "model_calls": 1,
        "tool_calls": 2,
        "tool_rounds": 1,
    }
    with pytest.raises(asyncio.CancelledError):
        await service.current_counts(seeded.run.id, uuid.uuid4())

    await session.execute(update(ChatRun).where(ChatRun.id == seeded.run.id).values(status="completed"))
    await session.commit()
    with pytest.raises(asyncio.CancelledError):
        await service.current_counts(seeded.run.id, owner)


async def test_process_chat_run_ignores_non_queued_and_missing_runs(session, user, runtime):
    """worker 只认领 queued：running 与不存在的 run 都不会被处理。"""
    seeded = await seed_run(session, user, status="running", owner=uuid.uuid4())

    await service.process_chat_run({"chat_runtime": runtime}, str(seeded.run.id))
    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.status == "running"
    assert row.owner == seeded.run.owner

    await service.process_chat_run({"chat_runtime": runtime}, str(uuid.uuid4()))


async def test_delete_run_data_cancels_run_and_clears_ephemeral_state(session, user, runtime):
    """删除 run 数据会先停止运行，再清理检查点、缓存、事件与临时资料。"""
    owner = uuid.uuid4()
    seeded = await seed_run(session, user, status="running", owner=owner)
    await runtime.cache.save(seeded.run.id, {"answer": "中间结果"})
    await runtime.cache.emit(seeded.run.id, 1, "run.started", {})
    await runtime.temporary.add(
        user.id, seeded.conversation.id, "note.txt", "临时资料内容", ".txt"
    )
    checkpointer = FakeCheckpointer()
    runtime.checkpointer = checkpointer

    await service.delete_run_data(runtime, session, seeded.conversation.id, user.id)

    row = await refetch(session, ChatRun, seeded.run.id)
    assert row.status == "cancelled"
    assert row.finished_at is not None
    message = await refetch(session, Message, seeded.assistant.id)
    assert message.status == "cancelled"
    assert checkpointer.deleted == [str(seeded.run.id)]
    assert await runtime.cache.load(seeded.run.id) is None
    assert await runtime.cache.events(seeded.run.id, 0) == []
    assert await runtime.temporary.files(user.id, seeded.conversation.id) == []
    assert await runtime.ephemeral.exists(f"codeatlas:ephemeral:stop:{seeded.run.id}") == 1
