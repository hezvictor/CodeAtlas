"""PostgreSQL-backed judge queue.

Submissions are durable rows. ``FOR UPDATE SKIP LOCKED`` lets multiple workers
claim work without a separate message broker; Redis is only used for events.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from . import status

_CLAIM = text(
    """
    UPDATE submissions
    SET status = :judging, locked_at = now(), judge_node = :node, judged_at = NULL
    WHERE id = (
        SELECT id FROM submissions
        WHERE status = :waiting
        ORDER BY (type = 'run') DESC, created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id
    """
)


async def claim_one(session: AsyncSession, node: str) -> UUID | None:
    row = (
        await session.execute(
            _CLAIM,
            {"judging": status.JUDGING, "waiting": status.WAITING, "node": node},
        )
    ).first()
    await session.commit()
    return row[0] if row else None


async def recover_stale(session: AsyncSession, timeout_seconds: int = 300) -> int:
    cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
    result = await session.execute(
        text(
            """
            UPDATE submissions
            SET status = :waiting, locked_at = NULL, judge_node = NULL
            WHERE status IN (:judging, :compiling) AND locked_at < :cutoff
            """
        ),
        {
            "waiting": status.WAITING,
            "judging": status.JUDGING,
            "compiling": status.COMPILING,
            "cutoff": cutoff,
        },
    )
    await session.commit()
    return result.rowcount or 0


async def heartbeat(session: AsyncSession, submission_id: UUID) -> None:
    await session.execute(
        text("UPDATE submissions SET locked_at = now() WHERE id = :id"),
        {"id": submission_id},
    )
    await session.commit()


async def release(session: AsyncSession, submission_id: UUID) -> None:
    await session.execute(
        text(
            """
            UPDATE submissions
            SET status = :waiting, locked_at = NULL, judge_node = NULL
            WHERE id = :id AND status IN (:judging, :compiling)
            """
        ),
        {
            "waiting": status.WAITING,
            "judging": status.JUDGING,
            "compiling": status.COMPILING,
            "id": submission_id,
        },
    )
    await session.commit()


async def queue_depth(session: AsyncSession) -> int:
    value = await session.scalar(
        text(
            """
            SELECT count(*) FROM submissions
            WHERE status IN (:waiting, :judging, :compiling)
            """
        ).bindparams(
            waiting=status.WAITING, judging=status.JUDGING, compiling=status.COMPILING
        )
    )
    return int(value or 0)
