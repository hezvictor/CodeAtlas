"""仪表盘与临时文件路由补充测试。

仪表盘直接调用覆盖计数与返回模型；临时文件覆盖活跃 run 锁定、文件名/容量
校验、解析异常映射、列举与删除。Redis 依赖走 fakeredis。
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from app.models import ChatRun, Conversation, Message
from app.routers import dashboard as dashboard_router
from app.routers import temporary_files as temp_router
from app.routers.dashboard import beijing_day_utc_bounds

pytestmark = pytest.mark.integration


def _request(runtime, filename: str | None = None, body: bytes = b""):
    headers = {}
    if filename is not None:
        headers["X-File-Name"] = quote(filename, safe="")

    class _FakeRequest:
        app = SimpleNamespace(state=SimpleNamespace(runtime=runtime))

        def __init__(self):
            self.headers = headers

        async def stream(self):
            yield body

    return _FakeRequest()


async def _seed_conversation(session, user_id, title="会话"):
    item = Conversation(user_id=user_id, title=title, mode="normal")
    session.add(item)
    await session.commit()
    return item


# --------------------------------------------------------------------------- #
# 仪表盘
# --------------------------------------------------------------------------- #
async def test_dashboard_returns_counts_and_recent(session, user):
    """直接调用仪表盘：北京时间今日计数、最近 5 条与 latest。"""
    day_start, _ = beijing_day_utc_bounds(datetime.now(UTC))
    moment = day_start + timedelta(minutes=1)
    rows = [
        Conversation(
            user_id=user.id,
            title=f"会话 {index}",
            mode="normal",
            created_at=moment + timedelta(minutes=index),
            updated_at=moment + timedelta(minutes=index),
        )
        for index in range(7)
    ]
    session.add_all(rows)
    await session.commit()

    result = await dashboard_router.dashboard(user_id=user.id, session=session)
    assert result.today_conversation_count == 7
    assert len(result.recent_conversations) == 5
    assert result.latest_conversation.id == rows[-1].id
    assert [item.id for item in result.recent_conversations] == [
        row.id for row in reversed(rows[-5:])
    ]


async def test_dashboard_empty_state(session, user):
    """没有会话时返回 0 与 null latest。"""
    result = await dashboard_router.dashboard(user_id=user.id, session=session)
    assert result.today_conversation_count == 0
    assert result.recent_conversations == []
    assert result.latest_conversation is None


# --------------------------------------------------------------------------- #
# 临时文件
# --------------------------------------------------------------------------- #
async def test_allow_changes_blocks_when_run_active(session, user):
    """活跃 run（非 waiting_context）时禁止修改临时文件。"""
    item = await _seed_conversation(session, user.id)
    user_message = Message(conversation_id=item.id, role="user", content="问", status="completed")
    assistant = Message(
        conversation_id=item.id, role="assistant", content="答", status="generating"
    )
    session.add_all([user_message, assistant])
    await session.flush()
    session.add(
        ChatRun(
            user_id=user.id,
            conversation_id=item.id,
            message_id=assistant.id,
            user_message_id=user_message.id,
            status="running",
            event_sequence=0,
        )
    )
    await session.commit()

    with pytest.raises(Exception) as blocked:
        await temp_router.allow_changes(session, item.id, user.id)
    assert blocked.value.status_code == 409
    assert "停止当前运行" in blocked.value.detail


async def test_allow_changes_allows_waiting_context(session, user):
    """waiting_context 状态的 run 允许重新上传临时文件。"""
    item = await _seed_conversation(session, user.id)
    user_message = Message(conversation_id=item.id, role="user", content="问", status="completed")
    assistant = Message(
        conversation_id=item.id, role="assistant", content="答", status="waiting"
    )
    session.add_all([user_message, assistant])
    await session.flush()
    session.add(
        ChatRun(
            user_id=user.id,
            conversation_id=item.id,
            message_id=assistant.id,
            user_message_id=user_message.id,
            status="waiting_context",
            event_sequence=0,
        )
    )
    await session.commit()

    assert await temp_router.allow_changes(session, item.id, user.id) is None


async def test_list_and_upload_and_remove_temporary_files(session, user, runtime):
    """列举为空、上传成功后可列出、删除后清空。"""
    item = await _seed_conversation(session, user.id)

    listed = await temp_router.list_files(
        item.id, _request(runtime), uid=user.id, session=session
    )
    assert listed == []

    created = await temp_router.upload_file(
        item.id,
        _request(runtime, "笔记.md", "临时正文".encode()),
        uid=user.id,
        session=session,
    )
    assert created["original_filename"] == "笔记.md"
    assert created["extension"] == ".md"
    assert created["characters"] == len("临时正文")

    again = await temp_router.list_files(
        item.id, _request(runtime), uid=user.id, session=session
    )
    assert [entry["id"] for entry in again] == [created["id"]]

    assert (
        await temp_router.detach_file(
            item.id, uuid.UUID(created["id"]), _request(runtime), uid=user.id, session=session
        )
        is None
    )
    assert (
        await temp_router.list_files(item.id, _request(runtime), uid=user.id, session=session)
        == []
    )


@pytest.mark.parametrize("filename", ["../escape.md", "nested/notes.md", ""])
async def test_upload_rejects_illegal_filename(session, user, runtime, filename):
    """缺失、空串或带路径分隔符的文件名返回 422。"""
    item = await _seed_conversation(session, user.id)
    with pytest.raises(Exception) as error:
        await temp_router.upload_file(
            item.id, _request(runtime, filename, b"content"), uid=user.id, session=session
        )
    assert error.value.status_code == 422
    assert "文件名不合法" in error.value.detail


async def test_upload_rejects_oversize_body(session, user, runtime, monkeypatch):
    """超过上传容量的请求体返回 413。"""
    from app.config import get_settings

    item = await _seed_conversation(session, user.id)
    settings = get_settings()
    monkeypatch.setattr(
        temp_router, "get_settings", lambda: settings.model_copy(update={"max_upload_size_bytes": 4})
    )
    with pytest.raises(Exception) as error:
        await temp_router.upload_file(
            item.id,
            _request(runtime, "big.txt", b"12345"),
            uid=user.id,
            session=session,
        )
    assert error.value.status_code == 413
    assert "临时文件超过上传容量" in error.value.detail


async def test_upload_maps_value_errors_to_codes(session, user, runtime, monkeypatch):
    """解析器抛出的已知错误码映射为对应中文提示，未知异常返回通用 422。"""
    item = await _seed_conversation(session, user.id)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    def unsupported(filename, data):
        raise ValueError("TEMPORARY_UNSUPPORTED_FORMAT")

    monkeypatch.setattr(temp_router.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(temp_router, "parse_temporary", unsupported)
    with pytest.raises(Exception) as known:
        await temp_router.upload_file(
            item.id, _request(runtime, "a.zip", b"PK"), uid=user.id, session=session
        )
    assert known.value.status_code == 422
    assert known.value.detail["code"] == "TEMPORARY_UNSUPPORTED_FORMAT"
    assert "暂不支持" in known.value.detail["message"]

    def unknown_code(filename, data):
        raise ValueError("SOMETHING_ELSE")

    monkeypatch.setattr(temp_router, "parse_temporary", unknown_code)
    with pytest.raises(Exception) as fallback:
        await temp_router.upload_file(
            item.id, _request(runtime, "b.md", b"text"), uid=user.id, session=session
        )
    assert fallback.value.detail["code"] == "SOMETHING_ELSE"
    assert "解析或缓存失败" in fallback.value.detail["message"]

    def boom(filename, data):
        raise RuntimeError("parser crashed")

    monkeypatch.setattr(temp_router, "parse_temporary", boom)
    with pytest.raises(Exception) as crashed:
        await temp_router.upload_file(
            item.id, _request(runtime, "c.md", b"text"), uid=user.id, session=session
        )
    assert crashed.value.status_code == 422
    assert crashed.value.detail == "临时文件解析失败"
