"""补充 ``app/judge/runner.py`` 的心跳、异常兜底、缓存清理与主循环测试。

已有 ``test_judge_runner.py`` 只覆盖了正常评测、丢失提交和旧缓存清理。
本文件用受控的 ``asyncio``/session/queue 替身把 worker 主循环的恢复、清理、
信号处理、任务槽位与退出路径全部跑一遍，不连接真实 Redis / 沙箱。
"""

import asyncio
import os
import runpy
import signal
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import db as app_db
from app.config import get_settings
from app.judge import runner, status
from app.models import Submission
from app.schemas import ProblemCreate
from app.services.problems import create_problem

pytestmark = pytest.mark.integration


async def _submission(session, user, *, row_status=status.JUDGING, language="cpp17"):
    problem = await create_problem(
        session,
        user.id,
        ProblemCreate(
            title="Runner Extra",
            difficulty="入门",
            statement="s",
            input_description="i",
            output_description="o",
            examples=[],
            constraints="c",
        ),
    )
    row = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language=language,
        code="int main(){}",
        status=row_status,
        submission_type="submit",
    )
    session.add(row)
    await session.commit()
    return problem, row


# --------------------------------------------------------------------------- #
# _heartbeat_loop
# --------------------------------------------------------------------------- #


async def test_heartbeat_loop_exits_immediately_when_stop_already_set():
    """stop 已置位时循环一次都不执行。"""
    stop = asyncio.Event()
    stop.set()
    await runner._heartbeat_loop(uuid4(), stop)


async def test_heartbeat_loop_returns_cleanly_when_stop_signalled():
    """运行中收到 stop 时直接返回，不发送心跳。"""
    calls = []

    async def fake_heartbeat(session, submission_id):
        calls.append(submission_id)

    stop = asyncio.Event()
    task = asyncio.create_task(runner._heartbeat_loop(uuid4(), stop))
    await asyncio.sleep(0)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert calls == []


async def test_heartbeat_loop_pings_on_timeout_and_tolerates_failure(monkeypatch):
    """每 10s 超时续租一次；单次续租失败只记日志，下一轮继续。"""
    real_wait_for = asyncio.wait_for
    stop = asyncio.Event()
    pings = []

    class FakeSessionCM:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    async def fake_wait_for(awaitable, timeout):
        awaitable.close()
        raise TimeoutError

    async def flaky_heartbeat(session, submission_id):
        pings.append(submission_id)
        if len(pings) == 1:
            raise RuntimeError("redis hiccup")
        stop.set()

    monkeypatch.setattr(runner.asyncio, "wait_for", fake_wait_for)
    monkeypatch.setattr(runner, "session_factory", lambda: FakeSessionCM())
    monkeypatch.setattr(runner.queue, "heartbeat", flaky_heartbeat)

    submission_id = uuid4()
    await real_wait_for(runner._heartbeat_loop(submission_id, stop), timeout=2)

    assert pings == [submission_id, submission_id]
    assert stop.is_set()


# --------------------------------------------------------------------------- #
# _run_task
# --------------------------------------------------------------------------- #


async def test_run_task_marks_missing_problem(monkeypatch):
    """题目在排队期间被删除时，提交直接标记 SYSTEM_ERROR。"""
    submission = Submission(
        id=uuid4(),
        problem_id=uuid4(),
        user_id=uuid4(),
        language="cpp17",
        code="int main(){}",
        status=status.JUDGING,
        submission_type="submit",
    )

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def get(self, model, key):
            if model is Submission and key == submission.id:
                return submission
            return None

        async def commit(self):
            self.commits += 1

    class FakeSessionCM:
        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            return self.session

        async def __aexit__(self, *exc):
            return False

    fake_session = FakeSession()
    monkeypatch.setattr(runner, "session_factory", lambda: FakeSessionCM(fake_session))

    async def noop_heartbeat(session, submission_id):
        return None

    monkeypatch.setattr(runner.queue, "heartbeat", noop_heartbeat)

    await asyncio.wait_for(runner._run_task(submission.id, None, None), timeout=2)

    assert submission.status == status.SYSTEM_ERROR
    assert submission.message == "题目已被删除。"
    assert submission.locked_at is None
    assert fake_session.commits == 1


async def test_run_task_marks_system_error_when_judge_raises(session, user, monkeypatch):
    """评测函数抛未知异常时，提交被兜底标记为 SYSTEM_ERROR。"""
    _, submission = await _submission(session, user)

    async def boom(*args, **kwargs):
        raise RuntimeError("judge exploded")

    monkeypatch.setattr(runner, "judge_submission", boom)
    monkeypatch.setattr(runner, "session_factory", app_db.session_factory)

    await asyncio.wait_for(runner._run_task(submission.id, None, None), timeout=5)

    await session.refresh(submission)
    assert submission.status == status.SYSTEM_ERROR
    assert submission.message == "评测进程异常退出。"
    assert submission.locked_at is None


async def test_run_task_keeps_terminal_status_when_judge_raises(session, user, monkeypatch):
    """提交已经是终态时，兜底逻辑不再覆盖状态。"""
    _, submission = await _submission(session, user, row_status=status.ACCEPTED)

    async def boom(*args, **kwargs):
        raise RuntimeError("judge exploded")

    monkeypatch.setattr(runner, "judge_submission", boom)
    monkeypatch.setattr(runner, "session_factory", app_db.session_factory)

    await asyncio.wait_for(runner._run_task(submission.id, None, None), timeout=5)

    await session.refresh(submission)
    assert submission.status == status.ACCEPTED
    assert submission.message is None


async def test_run_task_swallows_failure_to_mark_system_error(session, user, monkeypatch):
    """标记 SYSTEM_ERROR 的数据库操作也失败时，worker 不能因此崩溃。"""
    _, submission = await _submission(session, user)
    real_factory = app_db.session_factory
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        if calls["n"] == 1:
            return real_factory()
        raise RuntimeError("database down")

    async def boom(*args, **kwargs):
        raise RuntimeError("judge exploded")

    monkeypatch.setattr(runner, "session_factory", factory)
    monkeypatch.setattr(runner, "judge_submission", boom)

    await asyncio.wait_for(runner._run_task(submission.id, None, None), timeout=5)

    assert calls["n"] >= 2


# --------------------------------------------------------------------------- #
# _cleanup_old_cache
# --------------------------------------------------------------------------- #


async def test_cleanup_old_cache_missing_root(tmp_path, monkeypatch):
    """缓存根目录不存在时直接返回。"""
    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(tmp_path / "missing"))
    await runner._cleanup_old_cache()


async def test_cleanup_old_cache_removes_only_stale_directories(tmp_path, monkeypatch):
    """超过 3 天的目录被删除；新目录和普通文件保留。"""
    cache = tmp_path / "cache"
    old = cache / "problems" / "1" / "old"
    old.mkdir(parents=True)
    (old / "1.in").write_text("x")
    fresh = cache / "problems" / "1" / "fresh"
    fresh.mkdir()
    (fresh / "1.in").write_text("x")
    plain = cache / "problems" / "1" / "note.txt"
    plain.write_text("x")

    old_time = time.time() - 4 * 24 * 3600
    os.utime(old, (old_time, old_time))

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(cache))
    await runner._cleanup_old_cache()

    assert not old.exists()
    assert fresh.exists()
    assert plain.exists()


async def test_cleanup_old_cache_continues_after_os_error(tmp_path, monkeypatch):
    """单个目录清理失败（OSError）只跳过，不影响其他目录。"""
    cache = tmp_path / "cache"
    boom = cache / "problems" / "1" / "boom"
    boom.mkdir(parents=True)
    (boom / "1.in").write_text("x")
    ok = cache / "problems" / "1" / "ok"
    ok.mkdir()
    (ok / "1.in").write_text("x")

    old_time = time.time() - 4 * 24 * 3600
    os.utime(boom, (old_time, old_time))
    os.utime(ok, (old_time, old_time))

    real_iterdir = Path.iterdir

    def fake_iterdir(self):
        if self.name == "boom":
            raise OSError("access denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)
    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(cache))

    await runner._cleanup_old_cache()

    assert boom.exists()
    assert not ok.exists()


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #


class FakeLoop:
    """只记录信号注册；可用 error 模拟平台不支持。"""

    def __init__(self, error=None):
        self.error = error
        self.signals = []

    def add_signal_handler(self, sig, callback):
        self.signals.append(sig)
        if self.error is not None:
            raise self.error


class FakeSessionCM:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


def _settings(tmp_path, parallelism):
    return SimpleNamespace(judge_cache_dir=str(tmp_path / "cache"), judge_parallelism=parallelism)


def _install_main_hooks(
    monkeypatch,
    tmp_path,
    *,
    parallelism,
    monotonic_values,
    recover,
    claim=None,
    loop=None,
    run_task=None,
    sleep_hook=None,
):
    state = {"stop": None, "sleeps": 0, "recover": 0, "cleanup": 0, "claims": 0}
    real_event = asyncio.Event

    def fake_event():
        event = real_event()
        state["stop"] = event
        return event

    values = iter(monotonic_values)
    last = [monotonic_values[-1] if monotonic_values else 0.0]

    def fake_monotonic():
        try:
            value = next(values)
            last[0] = value
            return value
        except StopIteration:
            last[0] += 0.1
            return last[0]

    async def fake_cleanup():
        state["cleanup"] += 1

    async def default_run_task(submission_id, client, events):
        return None

    async def fake_sleep(delay):
        state["sleeps"] += 1
        if sleep_hook is not None:
            sleep_hook(state["sleeps"], state)

    async def fake_recover(session):
        state["recover"] += 1
        return recover(state["recover"])

    async def fake_claim(session, node):
        state["claims"] += 1
        return claim(state["claims"])

    monkeypatch.setattr(runner, "get_settings", lambda: _settings(tmp_path, parallelism))
    monkeypatch.setattr(runner, "session_factory", lambda: FakeSessionCM())
    monkeypatch.setattr(runner, "_cleanup_old_cache", fake_cleanup)
    monkeypatch.setattr(runner, "_run_task", run_task or default_run_task)
    monkeypatch.setattr(runner.queue, "recover_stale", fake_recover)
    monkeypatch.setattr(runner.queue, "claim_one", fake_claim)
    monkeypatch.setattr(runner.asyncio, "get_running_loop", lambda: loop)
    monkeypatch.setattr(runner.asyncio, "Event", fake_event)
    monkeypatch.setattr(runner.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=fake_monotonic))
    return state


async def test_main_recovers_cleans_and_stops(monkeypatch, tmp_path):
    """主循环执行一次恢复、一次清理，收到 stop 后正常收尾。"""
    loop = FakeLoop()

    def sleep_hook(count, current):
        if count >= 2:
            current["stop"].set()

    state = _install_main_hooks(
        monkeypatch,
        tmp_path,
        parallelism=0,
        monotonic_values=[5000.0, 5000.5],
        recover=lambda n: 2,
        loop=loop,
        sleep_hook=sleep_hook,
    )

    await asyncio.wait_for(runner.main(), timeout=5)

    assert state["recover"] == 1
    assert state["cleanup"] == 1
    assert state["sleeps"] == 2
    assert loop.signals == [signal.SIGINT, signal.SIGTERM]
    assert state["stop"].is_set()


async def test_main_claims_tasks_and_drains_them_on_shutdown(monkeypatch, tmp_path):
    """有空闲槽位时领取任务，退出前 gather 未完成任务。"""
    loop = FakeLoop()
    blocker = asyncio.Event()
    started = []
    first_id = uuid4()
    claims = [first_id, None, None]

    async def run_task(submission_id, client, events):
        started.append(submission_id)
        await blocker.wait()

    def sleep_hook(count, current):
        if count >= 2:
            current["stop"].set()
            blocker.set()

    state = _install_main_hooks(
        monkeypatch,
        tmp_path,
        parallelism=2,
        monotonic_values=[5000.0, 5000.5],
        recover=lambda n: 0,
        claim=lambda n: claims[n - 1],
        loop=loop,
        run_task=run_task,
        sleep_hook=sleep_hook,
    )

    await asyncio.wait_for(runner.main(), timeout=5)

    assert started == [first_id]
    assert state["claims"] == 3
    assert state["recover"] == 1
    assert loop.signals == [signal.SIGINT, signal.SIGTERM]


async def test_main_claim_loop_exhausts_all_slots(monkeypatch, tmp_path):
    """槽位全部领满时 for 循环自然结束（不经过 break）。"""
    loop = FakeLoop()
    blocker = asyncio.Event()
    claimed_id = uuid4()
    started = []

    async def run_task(submission_id, client, events):
        started.append(submission_id)
        await blocker.wait()

    def sleep_hook(count, current):
        if count >= 2:
            current["stop"].set()
            blocker.set()

    state = _install_main_hooks(
        monkeypatch,
        tmp_path,
        parallelism=1,
        monotonic_values=[5000.0, 5000.5],
        recover=lambda n: 0,
        claim=lambda n: claimed_id,
        loop=loop,
        run_task=run_task,
        sleep_hook=sleep_hook,
    )

    await asyncio.wait_for(runner.main(), timeout=5)

    assert started == [claimed_id]
    assert state["claims"] == 1
    assert state["stop"].is_set()


async def test_main_survives_recovery_failure(monkeypatch, tmp_path):
    """stale 恢复查询失败只记日志，主循环继续运行。"""
    loop = FakeLoop()

    def recover(_n):
        raise RuntimeError("database down")

    def sleep_hook(_count, current):
        current["stop"].set()

    state = _install_main_hooks(
        monkeypatch,
        tmp_path,
        parallelism=0,
        monotonic_values=[5000.0],
        recover=recover,
        loop=loop,
        sleep_hook=sleep_hook,
    )

    await asyncio.wait_for(runner.main(), timeout=5)

    assert state["recover"] == 1
    assert state["stop"].is_set()


async def test_main_tolerates_platform_without_signal_handlers(monkeypatch, tmp_path):
    """Windows/受限事件循环不支持 add_signal_handler 时不阻塞启动。"""
    loop = FakeLoop(error=NotImplementedError())

    def sleep_hook(_count, current):
        current["stop"].set()

    state = _install_main_hooks(
        monkeypatch,
        tmp_path,
        parallelism=0,
        monotonic_values=[5000.0],
        recover=lambda n: 0,
        loop=loop,
        sleep_hook=sleep_hook,
    )

    await asyncio.wait_for(runner.main(), timeout=5)

    assert len(loop.signals) == 2
    assert state["stop"].is_set()


def test_module_entrypoint_calls_asyncio_run(monkeypatch):
    """``python -m app.judge.runner`` 会调用 asyncio.run(main())。"""
    captured = {}

    def fake_run(coro):
        captured["coro"] = coro
        coro.close()

    monkeypatch.setattr(asyncio, "run", fake_run)
    runpy.run_module("app.judge.runner", run_name="__main__")

    assert captured["coro"].cr_code.co_name == "main"
