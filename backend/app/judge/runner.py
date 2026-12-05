"""Judge worker main loop."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import time
from pathlib import Path
from uuid import UUID

from ..config import get_settings
from ..db import session_factory
from ..models import Problem, Submission
from . import queue, status
from .events import JudgeEvents
from .execute import judge_submission
from .sandbox import SandboxClient

logger = logging.getLogger(__name__)
_RECOVER_INTERVAL_SECONDS = 60


async def _heartbeat_loop(submission_id: UUID, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
            return
        except TimeoutError:
            pass
        try:
            async with session_factory() as session:
                await queue.heartbeat(session, submission_id)
        except Exception:
            logger.warning("judge heartbeat failed", exc_info=True)


async def _run_task(
    submission_id: UUID,
    client: SandboxClient,
    events: JudgeEvents,
) -> None:
    stop = asyncio.Event()
    heartbeat = asyncio.create_task(_heartbeat_loop(submission_id, stop))
    try:
        async with session_factory() as session:
            submission = await session.get(Submission, submission_id)
            if not submission:
                logger.warning("claimed submission disappeared: %s", submission_id)
                return
            problem = await session.get(Problem, submission.problem_id)
            if not problem:
                submission.status = status.SYSTEM_ERROR
                submission.message = "题目已被删除。"
                submission.locked_at = None
                await session.commit()
                return
            await judge_submission(session, submission, problem, client, events)
    except Exception:
        logger.exception("judge task failed: %s", submission_id)
        try:
            async with session_factory() as session:
                submission = await session.get(Submission, submission_id)
                if submission and submission.status not in status.TERMINAL:
                    submission.status = status.SYSTEM_ERROR
                    submission.message = "评测进程异常退出。"
                    submission.locked_at = None
                    await session.commit()
        except Exception:
            logger.exception("failed to mark submission as system error")
    finally:
        stop.set()
        await heartbeat


async def _cleanup_old_cache() -> None:
    root = Path(get_settings().judge_cache_dir) / "problems"
    if not root.exists():
        return
    cutoff = time.time() - 3 * 24 * 3600
    for path in root.glob("*/*"):
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                for child in path.iterdir():
                    child.unlink(missing_ok=True)
                path.rmdir()
        except OSError:
            continue


async def main() -> None:
    settings = get_settings()
    node = os.environ.get("JUDGE_NODE_NAME") or socket.gethostname()
    Path(settings.judge_cache_dir).mkdir(parents=True, exist_ok=True)
    events = JudgeEvents()
    client = SandboxClient()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    tasks: set[asyncio.Task] = set()
    last_recover = 0.0
    last_cleanup = 0.0
    logger.info("judge worker %s started, parallelism=%s", node, settings.judge_parallelism)
    try:
        while not stop.is_set():
            now = time.monotonic()
            if now - last_recover > _RECOVER_INTERVAL_SECONDS:
                try:
                    async with session_factory() as session:
                        recovered = await queue.recover_stale(session)
                    if recovered:
                        logger.warning("recovered %s stale submissions", recovered)
                except Exception:
                    logger.warning("stale submission recovery failed", exc_info=True)
                last_recover = now
            if now - last_cleanup > 3600:
                await _cleanup_old_cache()
                last_cleanup = now

            slots = max(0, settings.judge_parallelism - len(tasks))
            if slots:
                async with session_factory() as session:
                    for _ in range(slots):
                        submission_id = await queue.claim_one(session, node)
                        if not submission_id:
                            break
                        task = asyncio.create_task(
                            _run_task(submission_id, client, events)
                        )
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            await asyncio.sleep(0.5)
    finally:
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await client.close()
        await events.close()
        logger.info("judge worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
