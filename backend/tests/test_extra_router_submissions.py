"""submissions 路由补充测试。

与 problem_files 路由测试同样的原因（本地 coverage 在 ASGI 栈上会丢行号），
这里直接调用真实 handler 协程；SSE 生成器则直接迭代 StreamingResponse 的
body_iterator，逐块断言事件文本。
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from app import db as app_db
from app.judge import status
from app.judge.events import channel_for
from app.models import Submission, SubmissionCase
from app.routers import submissions as router
from app.schemas import SubmissionCreate, SubmissionRun

pytestmark = pytest.mark.integration

CPP = "int main(){return 0;}\n"


@pytest.fixture(autouse=True)
def _bind_router_sessions(monkeypatch):
    """SSE 生成器在 handler 内直接用 session_factory，必须指向测试引擎。

    否则会复用 app.db 原始连接池：跨 pytest 事件循环复用 asyncpg 连接会在
    连接回收时抛 "Event loop is closed"。
    """
    monkeypatch.setattr(router, "session_factory", app_db.session_factory)


async def _problem_with_data(client, headers):
    created = await client.post(
        "/api/v1/problems",
        headers=headers,
        json={
            "title": "Submit Router",
            "difficulty": "入门",
            "tags": [],
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "examples": [{"input": "1 2", "output": "3"}],
            "constraints": "c",
        },
    )
    assert created.status_code == 201, created.text
    problem = created.json()
    uploaded = await client.post(
        f"/api/v1/problems/{problem['id']}/files",
        headers=headers,
        files=[
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
        ],
    )
    assert uploaded.status_code == 200, uploaded.text
    configured = await client.put(
        f"/api/v1/problems/{problem['id']}/judge-config",
        headers=headers,
        json={"yaml": "type: default\ntime: 1s\nmemory: 256m\n"},
    )
    assert configured.status_code == 200, configured.text
    return problem


async def _row(
    session,
    user,
    problem_id,
    *,
    status_value=status.WAITING,
    submission_type="submit",
    score=0,
):
    row = Submission(
        problem_id=uuid.UUID(problem_id),
        user_id=user.id,
        language="cpp17",
        code=CPP,
        status=status_value,
        score=score,
        submission_type=submission_type,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


def _request(runtime=None):
    """构造 stream_submission 需要的最小 Request 形状（只用到 app.state.runtime）。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)))


def _sse_text(chunks) -> list[str]:
    return [chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in chunks]


class FakePubSub:
    def __init__(self, messages, *, fail_on_close=False):
        self.messages = list(messages)
        self.fail_on_close = fail_on_close
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.closed = False

    async def subscribe(self, channel):
        self.subscribed.append(channel)

    async def get_message(self, ignore_subscribe_messages=True, timeout=1.0):
        if self._raise:
            raise RuntimeError("redis stream broken")
        return self.messages.pop(0) if self.messages else None

    async def unsubscribe(self, channel):
        self.unsubscribed.append(channel)

    async def aclose(self):
        self.closed = True
        if self.fail_on_close:
            raise RuntimeError("close failed")

    _raise = False


class FakeRedis:
    def __init__(self, pubsub):
        self._pubsub = pubsub

    def pubsub(self):
        return self._pubsub


class TestCreateAndList:
    async def test_create_submission_returns_created_model(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        created = await router.create_submission(
            SubmissionCreate(problem_id=problem["id"], language="cpp17", code=CPP),
            user_id=user.id,
            session=session,
        )
        assert created.status == status.WAITING
        assert isinstance(created.id, uuid.UUID)

        row = await session.get(Submission, created.id)
        assert row.submission_type == "submit"
        assert row.input is None

    async def test_run_submission_stores_input(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        created = await router.run_submission(
            SubmissionRun(
                problem_id=problem["id"],
                language="python3",
                code="print(1)",
                input="1 2\n",
            ),
            user_id=user.id,
            session=session,
        )
        row = await session.get(Submission, created.id)
        assert row.submission_type == "run"
        assert row.input == "1 2\n"

    async def test_list_submissions_filters(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        await _row(session, user, problem["id"], status_value=status.ACCEPTED)
        await _row(session, user, problem["id"], submission_type="run")

        page = await router.list_submissions(
            problem_id=problem["id"],
            status_value=status.ACCEPTED,
            submission_type="submit",
            page=1,
            page_size=10,
            user_id=user.id,
            session=session,
        )
        assert page.total == 1
        assert page.items[0].status == status.ACCEPTED
        assert page.page == 1 and page.page_size == 10


class TestDetail:
    async def test_detail_includes_cases(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.ACCEPTED, score=100)
        session.add(
            SubmissionCase(
                submission_id=row.id,
                case_no=1,
                status=status.ACCEPTED,
                score=100,
                time_ms=7,
                memory_kb=1024,
            )
        )
        await session.commit()

        detail = await router.get_submission(
            str(row.id), user_id=user.id, session=session
        )
        assert detail.id == row.id
        assert detail.status == status.ACCEPTED
        assert detail.cases[0].case_no == 1
        assert detail.cases[0].time_ms == 7

    async def test_malformed_id_is_404(self, user, session):
        with pytest.raises(HTTPException) as exc_info:
            await router.get_submission("not-a-uuid", user_id=user.id, session=session)
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "SUBMISSION_NOT_FOUND"

        with pytest.raises(HTTPException) as exc_info:
            await router.stream_submission("not-a-uuid", _request(), user_id=user.id)
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["message"] == "提交不存在"


class TestRejudge:
    async def test_rejudge_single_submission(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.ACCEPTED, score=100)

        result = await router.rejudge_submission(
            str(row.id), user_id=user.id, session=session
        )
        assert result == {"queued": 1}

        await session.refresh(row)
        assert row.status == status.WAITING
        assert row.score == 0
        assert row.rejudge_count == 1

    async def test_rejudge_malformed_id_is_404(self, user, session):
        with pytest.raises(HTTPException) as exc_info:
            await router.rejudge_submission(
                "not-a-uuid", user_id=user.id, session=session
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "SUBMISSION_NOT_FOUND"

    async def test_rejudge_whole_problem_counts_submissions(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        await _row(session, user, problem["id"], status_value=status.ACCEPTED)
        await _row(session, user, problem["id"], status_value=status.WRONG_ANSWER)

        result = await router.rejudge_problem(
            problem["id"], user_id=user.id, session=session
        )
        assert result == {"queued": 2}


class TestStreamTerminal:
    async def test_terminal_submission_yields_single_snapshot(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.ACCEPTED, score=100)

        response = await router.stream_submission(
            str(row.id), _request(), user_id=user.id
        )
        assert isinstance(response, StreamingResponse)
        assert response.media_type == "text/event-stream"
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["X-Accel-Buffering"] == "no"

        chunks = [chunk async for chunk in response.body_iterator]
        text = "".join(_sse_text(chunks))
        assert text.count("event: snapshot") == 1
        assert '"status": 1' in text
        assert text.index("event: snapshot") == 0


class TestStreamMessages:
    async def test_redis_messages_are_forwarded_and_done_terminates(
        self, client, user, session
    ):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.WAITING)
        pubsub = FakePubSub(
            [
                {"data": b"not-json"},
                {"data": b"[1, 2]"},
                None,
                {"data": b'{"foo": 1}'},
                {"data": '{"event": "progress", "data": {"done": 1}}'},
                {"data": b'{"event": "delta", "data": {"text": "x"}}'},
                {"data": b'{"event": "done", "data": {"status": 1}}'},
            ]
        )
        request = _request(SimpleNamespace(ephemeral=FakeRedis(pubsub)))

        response = await router.stream_submission(
            str(row.id), request, user_id=user.id
        )
        chunks = [chunk async for chunk in response.body_iterator]
        events = _sse_text(chunks)

        assert events[0].startswith("event: snapshot")
        assert any("event: progress" in event for event in events)
        assert any("event: delta" in event for event in events)
        assert events[-1].startswith("event: done")
        assert '"text": "x"' in "".join(events)
        assert pubsub.subscribed == [channel_for(row.id)]
        assert pubsub.unsubscribed == [channel_for(row.id)]
        assert pubsub.closed is True

    async def test_polling_path_emits_snapshot_when_status_changes(
        self, client, user, session
    ):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.WAITING)
        request = _request(None)

        async def mark_terminal():
            await asyncio.sleep(0.05)
            async with app_db.session_factory() as updater:
                stored = await updater.get(Submission, row.id)
                stored.status = status.ACCEPTED
                stored.score = 100
                await updater.commit()

        task = asyncio.create_task(mark_terminal())
        try:
            response = await router.stream_submission(
                str(row.id), request, user_id=user.id
            )
            events = _sse_text([chunk async for chunk in response.body_iterator])
        finally:
            await task

        assert events[0].startswith("event: snapshot")
        assert '"status": 0' in events[0]
        assert '"status": 1' in events[-1]
        assert len(events) == 2

    async def test_failure_is_logged_and_pubsub_closed(self, client, user, session, caplog):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.WAITING)
        pubsub = FakePubSub([], fail_on_close=True)
        pubsub._raise = True
        request = _request(SimpleNamespace(ephemeral=FakeRedis(pubsub)))

        with caplog.at_level("WARNING"):
            response = await router.stream_submission(
                str(row.id), request, user_id=user.id
            )
            events = _sse_text([chunk async for chunk in response.body_iterator])

        assert len(events) == 1
        assert events[0].startswith("event: snapshot")
        assert "submission SSE failed" in caplog.text
        assert pubsub.unsubscribed == [channel_for(row.id)]
        assert pubsub.closed is True


class TestLanguages:
    async def test_languages_returns_configured_judges(self):
        languages = await router.languages()
        assert [item.id for item in languages] == ["cpp17", "python3"]
        assert all(item.source_file for item in languages)

    async def test_statistics_endpoint_uses_owned_problem(self, client, user, session):
        problem = await _problem_with_data(client, user.headers)
        row = await _row(session, user, problem["id"], status_value=status.ACCEPTED, score=100)
        session.add(
            SubmissionCase(
                submission_id=row.id,
                case_no=1,
                status=status.ACCEPTED,
                score=100,
                time_ms=5,
                memory_kb=256,
            )
        )
        await session.commit()

        stats = await router.problem_statistics(
            problem["id"], user_id=user.id, session=session
        )
        assert stats.total_submissions == 1
        assert stats.accepted_submissions == 1
        assert stats.case_stats[0].passed == 1
