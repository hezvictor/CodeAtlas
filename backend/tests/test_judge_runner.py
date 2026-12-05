"""Judge worker helper tests."""

import os
import time

import pytest

from app.judge import runner, status
from app.models import Submission
from app.schemas import ProblemCreate
from app.services.problems import create_problem

pytestmark = pytest.mark.integration


async def test_run_task_marks_terminal_status(session, user, monkeypatch):
    problem = await create_problem(
        session,
        user.id,
        ProblemCreate(
            title="Runner",
            difficulty="入门",
            statement="s",
            input_description="i",
            output_description="o",
            examples=[],
            constraints="c",
        ),
    )
    submission = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language="cpp17",
        code="int main(){}",
        status=status.JUDGING,
        submission_type="submit",
    )
    session.add(submission)
    await session.commit()

    async def fake_judge(db, row, problem_row, client, events):
        row.status = status.ACCEPTED
        row.score = 100
        await db.commit()

    monkeypatch.setattr(runner, "judge_submission", fake_judge)
    await runner._run_task(submission.id, None, None)  # type: ignore[arg-type]

    await session.refresh(submission)
    assert submission.status == status.ACCEPTED
    assert submission.score == 100


async def test_run_task_handles_missing_submission():
    import uuid

    await runner._run_task(uuid.uuid4(), None, None)  # type: ignore[arg-type]


async def test_cleanup_old_cache(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    path = cache / "problems" / "1" / "hash"
    path.mkdir(parents=True)
    (path / "1.in").write_text("1 2")
    old = time.time() - 4 * 24 * 3600
    os.utime(path, (old, old))

    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(cache))
    await runner._cleanup_old_cache()
    assert not path.exists()
