"""Judge queue claim/release/recovery tests."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.judge import queue, status
from app.models import Submission
from app.schemas import ProblemCreate
from app.services.problems import create_problem

pytestmark = pytest.mark.integration


async def _submission(session, user):
    problem = await create_problem(
        session,
        user.id,
        ProblemCreate(
            title="Queue",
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
        language="cpp17",
        code="int main(){}",
        status=status.WAITING,
        submission_type="submit",
    )
    session.add(row)
    await session.commit()
    return row


async def test_claim_heartbeat_release_and_depth(session, user):
    submission = await _submission(session, user)
    claimed = await queue.claim_one(session, "node-1")
    assert claimed == submission.id

    await session.refresh(submission)
    assert submission.status == status.JUDGING
    assert submission.judge_node == "node-1"
    assert submission.locked_at is not None
    assert await queue.queue_depth(session) >= 1

    await queue.heartbeat(session, submission.id)
    await queue.release(session, submission.id)
    await session.refresh(submission)
    assert submission.status == status.WAITING
    assert submission.locked_at is None


async def test_recover_stale_submission(session, user):
    submission = await _submission(session, user)
    await queue.claim_one(session, "node-1")
    old = datetime.now(UTC) - timedelta(hours=1)
    await session.execute(
        text("UPDATE submissions SET status=:status, locked_at=:locked WHERE id=:id"),
        {"status": status.JUDGING, "locked": old, "id": submission.id},
    )
    await session.commit()

    recovered = await queue.recover_stale(session)
    assert recovered == 1
    await session.refresh(submission)
    assert submission.status == status.WAITING
