"""会话路由补充测试。

覆盖会话 CRUD、批量 pin/unpin/delete、消息分页钳制、消息重试的全部角色/状态
分支、reranker 解析、SSE 发起与重连、引用/来源聚合，以及临时资料隐私闸门。
所有 Redis 依赖走 fakeredis，不产生真实队列任务。
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import (
    ChatRun,
    Citation,
    Conversation,
    Document,
    Message,
    MessageSource,
    ModelConfig,
)
from app.routers import conversations as conv
from app.schemas import (
    BulkConversationRequest,
    ChatRequest,
    ConversationCreate,
    ConversationUpdate,
    RetryRequest,
)

pytestmark = pytest.mark.integration


def _request(runtime):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)))


async def _seed_conversation(session, user_id, title="会话", mode="normal"):
    item = Conversation(user_id=user_id, title=title, mode=mode)
    session.add(item)
    await session.commit()
    return item


async def _seed_messages(session, cid, pairs):
    rows = []
    for role, content in pairs:
        message = Message(conversation_id=cid, role=role, content=content, status="completed")
        session.add(message)
        await session.flush()
        rows.append(message)
    await session.commit()
    return rows


async def _seed_chat_model(session, user_id):
    config = ModelConfig(
        user_id=user_id,
        kind="chat",
        name=f"chat-{uuid.uuid4().hex[:6]}",
        base_url="http://127.0.0.1:9/v1",
        model_name="test-model",
        api_key_ciphertext="ciphertext",
        api_key_nonce="nonce",
        enabled=True,
        status="verified",
        context_window_tokens=8000,
    )
    session.add(config)
    await session.commit()
    return config


async def _seed_run(session, user_id, cid, *, status="running", owner=None):
    user_message = Message(conversation_id=cid, role="user", content="历史问题", status="completed")
    assistant = Message(
        conversation_id=cid, role="assistant", content="部分输出", status="generating"
    )
    session.add_all([user_message, assistant])
    await session.flush()
    run = ChatRun(
        user_id=user_id,
        conversation_id=cid,
        message_id=assistant.id,
        user_message_id=user_message.id,
        status=status,
        owner=owner,
        locked_at=datetime.now(UTC) if status == "running" else None,
        event_sequence=0,
    )
    session.add(run)
    await session.commit()
    return run


# --------------------------------------------------------------------------- #
# 基础 CRUD
# --------------------------------------------------------------------------- #
async def test_conversation_helper_and_lookup(session, user):
    """conversation() 对未知/他人 id 返回 404，本人返回行。"""
    item = await _seed_conversation(session, user.id, "本人会话")
    found = await conv.conversation(item.id, user.id, session)
    assert found.id == item.id

    with pytest.raises(Exception) as missing:
        await conv.conversation(uuid.uuid4(), user.id, session)
    assert missing.value.status_code == 404


async def test_create_and_list_conversations(session, user):
    """创建会规范化标题，列表返回本人会话。"""
    created = await conv.create_conversation(
        ConversationCreate(title="  新会话  ", mode="acm_analysis"),
        uid=user.id,
        session=session,
    )
    assert created.title == "新会话"
    assert created.mode == "acm_analysis"

    listed = await conv.list_conversations(uid=user.id, session=session)
    assert [item.id for item in listed] == [created.id]


async def test_update_conversation_partial_fields(session, user):
    """只更新标题或只更新 pinned 都保留另一字段。"""
    item = await _seed_conversation(session, user.id)

    renamed = await conv.update_conversation(
        item.id, ConversationUpdate(title="改名"), uid=user.id, session=session
    )
    assert renamed.title == "改名"
    assert renamed.pinned is False

    pinned = await conv.update_conversation(
        item.id, ConversationUpdate(pinned=True), uid=user.id, session=session
    )
    assert pinned.pinned is True
    assert pinned.title == "改名"


async def test_bulk_pin_unpin_and_delete(session, user, other_user, runtime):
    """批量 pin/unpin 只影响本人；批量删除清掉本人会话与 run 数据。"""
    first = await _seed_conversation(session, user.id, "一")
    second = await _seed_conversation(session, user.id, "二")
    foreign = await _seed_conversation(session, other_user.id, "他人")
    first_id, second_id, foreign_id = first.id, second.id, foreign.id

    pinned = await conv.bulk_conversations(
        BulkConversationRequest(conversation_ids=[first_id, second_id, foreign_id], action="pin"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert pinned == {"action": "pin", "affected": 2}
    session.expire_all()
    assert (await session.get(Conversation, first_id, populate_existing=True)).pinned is True
    assert (await session.get(Conversation, foreign_id, populate_existing=True)).pinned is False

    unpinned = await conv.bulk_conversations(
        BulkConversationRequest(conversation_ids=[first_id], action="unpin"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert unpinned == {"action": "unpin", "affected": 1}

    deleted = await conv.bulk_conversations(
        BulkConversationRequest(conversation_ids=[first_id, second_id, foreign_id], action="delete"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert deleted == {"action": "delete", "affected": 2}
    session.expire_all()
    assert await session.get(Conversation, first_id, populate_existing=True) is None
    assert await session.get(Conversation, second_id, populate_existing=True) is None
    assert await session.get(Conversation, foreign_id, populate_existing=True) is not None


async def test_delete_conversation_direct(session, user, other_user, runtime):
    """删除本人会话后不可再读取；他人访问返回 404。"""
    item = await _seed_conversation(session, user.id)
    assert (
        await conv.delete_conversation(item.id, _request(runtime), uid=user.id, session=session)
        is None
    )
    session.expire_all()
    assert await session.get(Conversation, item.id, populate_existing=True) is None

    with pytest.raises(Exception) as missing:
        await conv.delete_conversation(
            uuid.uuid4(), _request(runtime), uid=user.id, session=session
        )
    assert missing.value.status_code == 404


# --------------------------------------------------------------------------- #
# 消息分页
# --------------------------------------------------------------------------- #
async def test_messages_pagination_clamps_and_cursor(session, user):
    """分页按 position 倒序取页、页内正序；limit 会被钳制到 1..100。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(session, item.id, [("user", f"消息 {i}") for i in range(5)])
    positions = sorted(row.position for row in rows)

    page = await conv.messages(
        item.id, limit=2, before=None, uid=user.id, session=session
    )
    assert [message.position for message in page.items] == positions[3:]
    assert page.has_more is True
    assert page.next_before == positions[3]

    clamped_low = await conv.messages(
        item.id, limit=0, before=None, uid=user.id, session=session
    )
    assert len(clamped_low.items) == 1

    clamped_high = await conv.messages(
        item.id, limit=500, before=None, uid=user.id, session=session
    )
    assert len(clamped_high.items) == 5
    assert clamped_high.has_more is False
    assert clamped_high.next_before is None

    empty = await conv.messages(item.id, limit=30, before=0, uid=user.id, session=session)
    assert empty.items == [] and empty.has_more is False


# --------------------------------------------------------------------------- #
# 消息重试
# --------------------------------------------------------------------------- #
async def test_retry_rejects_while_run_active(session, user):
    """存在活跃 run 时重试返回 409。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(session, item.id, [("user", "问题"), ("assistant", "回答")])
    await _seed_run(session, user.id, item.id, status="queued")

    with pytest.raises(Exception) as busy:
        await conv.retry_message(
            item.id, rows[0].id, RetryRequest(), _request(None), uid=user.id, session=session
        )
    assert busy.value.status_code == 409


async def test_retry_user_message_updates_and_truncates(session, user, runtime):
    """重试用户消息会改写内容并删除其后消息，返回上下文元数据。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(
        session, item.id, [("user", "旧问题"), ("assistant", "旧回答"), ("user", "后续")]
    )

    result = await conv.retry_message(
        item.id,
        rows[0].id,
        RetryRequest(content="  新问题  "),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert result["content"] == "新问题"
    assert result["mode"] == "normal"
    assert result["problem_id"] is None

    remaining = (
        await session.scalars(
            select(Message)
            .where(Message.conversation_id == item.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [message.id for message in remaining] == [rows[0].id]
    assert remaining[0].content == "新问题"


async def test_retry_missing_message_returns_404(session, user):
    """重试不存在的消息返回 404。"""
    item = await _seed_conversation(session, user.id)
    with pytest.raises(Exception) as missing:
        await conv.retry_message(
            item.id, uuid.uuid4(), RetryRequest(), _request(None), uid=user.id, session=session
        )
    assert missing.value.status_code == 404


async def test_retry_assistant_message_rules(session, user):
    """最新助手消息重试会删除它并复用上一条用户消息；更早的助手消息 409。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(
        session, item.id, [("user", "第一问"), ("assistant", "第一答"), ("user", "第二问"), ("assistant", "第二答")]
    )

    result = await conv.retry_message(
        item.id, rows[3].id, RetryRequest(), _request(None), uid=user.id, session=session
    )
    assert result["content"] == "第二问"
    remaining = (
        await session.scalars(
            select(Message)
            .where(Message.conversation_id == item.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [message.id for message in remaining] == [rows[0].id, rows[1].id, rows[2].id]

    with pytest.raises(Exception) as stale:
        await conv.retry_message(
            item.id, rows[1].id, RetryRequest(), _request(None), uid=user.id, session=session
        )
    assert stale.value.status_code == 409


async def test_retry_assistant_without_user_prompt_and_other_roles(session, user):
    """孤立助手消息返回 400；system 角色返回 400。"""
    item = await _seed_conversation(session, user.id)
    [assistant] = await _seed_messages(session, item.id, [("assistant", "孤立回答")])
    with pytest.raises(Exception) as orphan:
        await conv.retry_message(
            item.id, assistant.id, RetryRequest(), _request(None), uid=user.id, session=session
        )
    assert orphan.value.status_code == 400

    [system] = await _seed_messages(session, item.id, [("system", "系统消息")])
    with pytest.raises(Exception) as unsupported:
        await conv.retry_message(
            item.id, system.id, RetryRequest(), _request(None), uid=user.id, session=session
        )
    assert unsupported.value.status_code == 400
    assert "user or assistant" in unsupported.value.detail


async def test_retry_rejects_temporary_metadata_in_content(session, user, runtime):
    """编辑内容引用临时文件名时被隐私闸门拒绝为 409。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(session, item.id, [("user", "原问题")])
    await runtime.temporary.add(user.id, item.id, "private.txt", "临时资料全文", ".txt")

    with pytest.raises(Exception) as rejected:
        await conv.retry_message(
            item.id,
            rows[0].id,
            RetryRequest(content="请总结 private.txt 的内容"),
            _request(runtime),
            uid=user.id,
            session=session,
        )
    assert rejected.value.status_code == 409
    assert rejected.value.detail["code"] == "TEMPORARY_METADATA_PERSISTENCE"


async def test_retry_edited_content_passes_privacy_gate(session, user, runtime, monkeypatch):
    """内容通过隐私闸门时正常改写用户消息。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(session, item.id, [("user", "原问题")])

    async def allow(content, files, previous):
        return None

    monkeypatch.setattr(conv, "validate_answer_async", allow)
    result = await conv.retry_message(
        item.id,
        rows[0].id,
        RetryRequest(content="合规的新问题"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert result["content"] == "合规的新问题"


async def test_retry_edited_content_without_io_suspension(session, user, runtime, monkeypatch):
    """临时文件与前序消息读取都不挂起时，编辑内容仍走完整闸门。"""
    item = await _seed_conversation(session, user.id)
    rows = await _seed_messages(session, item.id, [("user", "原问题")])

    class _Store:
        async def files(self, uid, cid):
            return []

    class _Result:
        def all(self):
            return []

    async def immediate_scalars(*args, **kwargs):
        return _Result()

    async def allow(content, files, previous):
        return None

    monkeypatch.setattr(
        conv, "resources", lambda request: SimpleNamespace(temporary=_Store())
    )
    monkeypatch.setattr(conv, "validate_answer_async", allow)
    monkeypatch.setattr(session, "scalars", immediate_scalars)

    result = await conv.retry_message(
        item.id,
        rows[0].id,
        RetryRequest(content="合规的新问题"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert result["content"] == "合规的新问题"


# --------------------------------------------------------------------------- #
# 流式对话 / 重连
# --------------------------------------------------------------------------- #
async def test_stream_returns_sse_with_headers(session, user, runtime, monkeypatch):
    """发起对话返回 SSE StreamingResponse，并写入 user/assistant 消息与 queued run。"""
    item = await _seed_conversation(session, user.id)
    await _seed_chat_model(session, user.id)

    seen = {}

    async def fake_subscribe(resources, cid, uid, run_id):
        seen["run_id"] = run_id
        yield 'event: run.snapshot\ndata: {"status": "queued"}\n\n'

    monkeypatch.setattr(conv, "subscribe", fake_subscribe)

    response = await conv.stream(
        item.id,
        ChatRequest(content="请解释二分查找"),
        _request(runtime),
        uid=user.id,
        session=session,
    )
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    body = b""
    async for chunk in response.body_iterator:
        body += chunk if isinstance(chunk, bytes) else chunk.encode()
    assert b"run.snapshot" in body

    run = await session.scalar(
        select(ChatRun).where(ChatRun.conversation_id == item.id).execution_options(populate_existing=True)
    )
    assert run is not None and run.status == "queued"
    assert seen["run_id"] == run.id


async def test_reconnect_run_stream_and_missing(session, user, runtime, monkeypatch):
    """重连已有 run 返回 SSE；未知 run 返回 404。"""
    item = await _seed_conversation(session, user.id)
    run = await _seed_run(session, user.id, item.id, status="running", owner=uuid.uuid4())

    async def fake_subscribe(resources, cid, uid, run_id):
        yield 'event: run.snapshot\ndata: {"status": "running"}\n\n'

    monkeypatch.setattr(conv, "subscribe", fake_subscribe)
    response = await conv.reconnect_run(
        item.id, run.id, _request(runtime), uid=user.id, session=session
    )
    assert response.media_type == "text/event-stream"
    body = b""
    async for chunk in response.body_iterator:
        body += chunk if isinstance(chunk, bytes) else chunk.encode()
    assert b"run.snapshot" in body

    with pytest.raises(Exception) as missing:
        await conv.reconnect_run(
            item.id, uuid.uuid4(), _request(runtime), uid=user.id, session=session
        )
    assert missing.value.status_code == 404


# --------------------------------------------------------------------------- #
# 引用与来源
# --------------------------------------------------------------------------- #
async def test_message_citations_maps_file_name(session, user):
    """引用列表补充 file_name 并标记 explicitly_cited。"""
    item = await _seed_conversation(session, user.id)
    [message] = await _seed_messages(session, item.id, [("assistant", "带引用")])
    chunk_id = uuid.uuid4()
    session.add(
        Citation(
            message_id=message.id,
            chunk_id_snapshot=chunk_id,
            original_filename_snapshot="a.md",
            document_title_snapshot="A",
            quote="引用片段",
            score=0.6,
            rank=1,
            locator={"page": 1},
        )
    )
    await session.commit()

    rows = await conv.message_citations(item.id, message.id, uid=user.id, session=session)
    assert len(rows) == 1
    assert rows[0]["file_name"] == "a.md"
    assert rows[0]["explicitly_cited"] is True
    assert rows[0]["chunk_id"] == chunk_id


async def test_source_quotes_dedupes_and_caps_per_document(session, user):
    """_source_quotes 每个文档最多保留 3 条且去掉重复引文。"""
    item = await _seed_conversation(session, user.id)
    [message] = await _seed_messages(session, item.id, [("assistant", "回答")])
    document_id = uuid.uuid4()
    session.add_all(
        [
            Citation(
                message_id=message.id,
                document_id_snapshot=document_id,
                quote=quote,
                rank=rank,
                chunk_id_snapshot=uuid.uuid4(),
            )
            for rank, quote in enumerate(["q1", "q1", "q2", "q3", "q4"], start=1)
        ]
    )
    await session.commit()

    grouped = await conv._source_quotes(session, item.id)
    assert list(grouped) == [document_id]
    assert [quote.quote for quote in grouped[document_id]] == ["q1", "q2", "q3"]


async def test_conversation_sources_aggregates_documents_and_temporary_files(
    session, user, runtime
):
    """会话来源按文档聚合：标注引用/删除状态并附带临时文件。"""
    item = await _seed_conversation(session, user.id)
    [assistant] = await _seed_messages(session, item.id, [("assistant", "回答")])
    alive = Document(user_id=user.id, kind="material", title="资料A", filename="a.md")
    removed = Document(user_id=user.id, kind="code", title="旧代码", filename="b.cpp")
    session.add_all([alive, removed])
    await session.flush()
    removed.deleted_at = datetime.now(UTC)
    session.add_all(
        [
            MessageSource(
                message_id=assistant.id, document_id=alive.id, kind="material",
                title_snapshot="资料A", filename_snapshot="a.md", cited=True,
            ),
            MessageSource(
                message_id=assistant.id, document_id=removed.id, kind="code",
                title_snapshot="旧代码", filename_snapshot="b.cpp", cited=False,
            ),
            Citation(
                message_id=assistant.id, document_id_snapshot=alive.id,
                document_title_snapshot="资料A", original_filename_snapshot="a.md",
                document_kind_snapshot="material", quote="证据", rank=1,
            ),
        ]
    )
    await session.commit()
    await runtime.temporary.add(user.id, item.id, "题解.md", "临时内容", ".md")

    sources = await conv.conversation_sources(
        item.id, _request(runtime), uid=user.id, session=session
    )
    documents = {document.title: document for document in sources.documents}
    assert set(documents) == {"资料A", "旧代码"}
    assert documents["资料A"].cited is True
    assert documents["资料A"].hits == 1
    assert documents["资料A"].quotes[0].quote == "证据"
    assert documents["旧代码"].deleted is True
    assert sources.documents[0].title == "资料A"
    assert [item.original_filename for item in sources.temporary_files] == ["题解.md"]


async def test_get_conversation_and_active_run_endpoints(session, user, runtime):
    """get_conversation 未知 id 返回 404；active run 端点返回快照或空对象。"""
    item = await _seed_conversation(session, user.id)
    fetched = await conv.get_conversation(item.id, uid=user.id, session=session)
    assert fetched.id == item.id

    with pytest.raises(Exception) as missing:
        await conv.get_conversation(uuid.uuid4(), uid=user.id, session=session)
    assert missing.value.status_code == 404

    assert await conv.get_active_run(item.id, uid=user.id, session=session) == {}

    run = await _seed_run(session, user.id, item.id, status="running", owner=uuid.uuid4())
    snapshot = await conv.get_active_run(item.id, uid=user.id, session=session)
    assert snapshot["run_id"] == str(run.id)
    assert snapshot["status"] == "running"
    assert snapshot["content"] == "部分输出"


async def test_stop_and_resume_endpoints(session, user, runtime):
    """stop 在无活跃 run 时仍返回 cancelled；resume 无等待运行时 409。"""
    item = await _seed_conversation(session, user.id)

    assert (
        await conv.stop(item.id, _request(runtime), uid=user.id, session=session)
        == {"status": "cancelled"}
    )

    with pytest.raises(Exception) as no_waiting:
        await conv.resume(item.id, _request(runtime), uid=user.id, session=session)
    assert no_waiting.value.status_code == 409


async def test_conversation_sources_empty_conversation(session, user, runtime):
    """没有读取记录时来源接口返回空文档列表（document_ids 为空分支）。"""
    item = await _seed_conversation(session, user.id)
    sources = await conv.conversation_sources(
        item.id, _request(runtime), uid=user.id, session=session
    )
    assert sources.documents == []
    assert sources.temporary_files == []


# --------------------------------------------------------------------------- #
# reranker 解析
# --------------------------------------------------------------------------- #
async def test_resolve_reranker_without_and_with_config(session, user, monkeypatch):
    """无启用的 reranker 配置返回 None；有配置时返回过滤越界索引的 rerank 函数。"""
    import app.providers.reranker as reranker_module
    import app.services.model_configs as model_configs_module
    from app.security.provider_credentials import encrypt_secret

    async def no_config(db_session, user_id, kind):
        return None

    monkeypatch.setattr(model_configs_module, "get_active_model_config", no_config)
    assert await conv._resolve_reranker(session, user.id) is None

    secret = encrypt_secret("sk-rerank")
    config = ModelConfig(
        user_id=user.id,
        kind="reranker",
        name="rerank",
        base_url="http://127.0.0.1:9/v1",
        model_name="r",
        api_key_ciphertext=secret.ciphertext,
        api_key_nonce=secret.nonce,
        enabled=True,
        status="verified",
    )
    session.add(config)
    await session.commit()

    async def with_config(db_session, user_id, kind):
        assert kind == "reranker"
        return config

    monkeypatch.setattr(model_configs_module, "get_active_model_config", with_config)

    class FakeReranker:
        def __init__(self, base_url, api_key, model):
            self.args = (base_url, api_key, model)

        async def rerank(self, query, documents):
            assert query == "问题"
            assert documents == ["a", "b"]
            return [(0, 0.9), (5, 0.5), (-1, 0.1)]

    monkeypatch.setattr(reranker_module, "RerankerProvider", FakeReranker)

    rerank = await conv._resolve_reranker(session, user.id)
    assert rerank is not None
    chunks = [SimpleNamespace(content="a"), SimpleNamespace(content="b")]
    result = await rerank("问题", chunks)
    assert [chunk.content for chunk in result] == ["a"]
