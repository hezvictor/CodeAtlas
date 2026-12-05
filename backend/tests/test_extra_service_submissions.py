"""submissions 服务层补充测试：创建校验、列表筛选、详情、重判与统计。"""

import itertools
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.judge import status
from app.models import Problem, ProblemFile, Submission, SubmissionCase, User
from app.schemas import SubmissionCreate
from app.services import submissions

pytestmark = pytest.mark.integration

_DISPLAY_IDS = itertools.count(1000)


async def _user(session, name="u") -> User:
    user = User(
        email=f"{name}-{uuid.uuid4().hex[:10]}@example.com",
        nickname=name,
        password_hash="x",
    )
    session.add(user)
    await session.flush()
    return user


async def _problem(
    session,
    owner: User,
    *,
    languages=None,
    judge_config="type: default\ntime: 1s\nmemory: 256m\n",
    files=("1.in", "1.out"),
) -> Problem:
    problem = Problem(
        id=uuid.uuid4(),
        owner_user_id=owner.id,
        source_type="user",
        slug=f"sub-{uuid.uuid4().hex}",
        display_id=next(_DISPLAY_IDS),
        title="Sub",
        difficulty="easy",
        tags=[],
        statement="s",
        input_description="i",
        output_description="o",
        examples=[],
        constraints="c",
        supported_languages=list(languages or ["cpp17", "python3"]),
    )
    session.add(problem)
    await session.flush()
    problem.judge_config = judge_config
    for name in files:
        session.add(
            ProblemFile(
                problem_id=problem.id,
                kind="testdata",
                filename=name,
                size_bytes=0,
                sha256="0" * 64,
                object_key=f"memory/{problem.id}/{name}",
                content_type="text/plain",
            )
        )
    await session.flush()
    return problem


def _payload(problem, *, language="cpp17", code="int main(){}") -> SubmissionCreate:
    return SubmissionCreate(problem_id=str(problem.id), language=language, code=code)


async def _submission(
    session,
    problem,
    user,
    *,
    status_value=status.WAITING,
    submission_type="submit",
    language="cpp17",
    created_at=None,
    **extra,
) -> Submission:
    row = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language=language,
        code="code",
        status=status_value,
        submission_type=submission_type,
        **extra,
    )
    if created_at is not None:
        row.created_at = created_at
    session.add(row)
    await session.flush()
    return row


async def _case(session, submission, case_no, status_value, score=0, subtask_id=None):
    row = SubmissionCase(
        submission_id=submission.id,
        case_no=case_no,
        subtask_id=subtask_id,
        status=status_value,
        score=score,
        time_ms=1,
        memory_kb=2,
    )
    session.add(row)
    await session.flush()
    return row


class TestCreateSubmission:
    async def test_creates_waiting_submit(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)

        submission = await submissions.create_submission(
            session, owner.id, _payload(problem)
        )

        assert submission.id is not None
        assert submission.user_id == owner.id
        assert submission.problem_id == problem.id
        assert submission.status == status.WAITING
        assert submission.submission_type == "submit"
        assert submission.input is None
        stored = await session.get(Submission, submission.id)
        assert stored.code == "int main(){}"

    async def test_run_allows_empty_testdata_and_keeps_input(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner, judge_config="", files=())

        submission = await submissions.create_submission(
            session, owner.id, _payload(problem), run=True, input_text="1 2\n"
        )

        assert submission.submission_type == "run"
        assert submission.input == "1 2\n"
        assert submission.status == status.WAITING

    async def test_rejects_language_not_supported_by_problem(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner, languages=["cpp17"])

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(
                session, owner.id, _payload(problem, language="python3")
            )

        assert error.value.status_code == 422
        assert error.value.detail["code"] == "UNSUPPORTED_LANGUAGE"
        assert "python3" in error.value.detail["message"]

    async def test_rejects_invalid_judge_config(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner, judge_config="type: interactive\n")

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 422
        assert error.value.detail["code"] == "INVALID_CONFIG"
        assert error.value.detail["details"]["message"]

    async def test_rejects_language_not_enabled_in_config(self, session):
        owner = await _user(session)
        problem = await _problem(
            session, owner, judge_config="type: default\ntime: 1s\nmemory: 256m\nlangs: python3\n"
        )

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 422
        assert error.value.detail["code"] == "UNSUPPORTED_LANGUAGE"
        assert "config.yaml" in error.value.detail["message"]

    async def test_rejects_submit_without_testdata(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner, judge_config="", files=())

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 422
        assert error.value.detail["code"] == "INVALID_CONFIG"

    async def test_defensive_guard_rejects_empty_parsed_cases(self, session, monkeypatch):
        """兜底分支：load_config 正常时 allow_empty=False 已拒绝空用例。

        这里 stub 一个空 ParsedConfig 验证 create_submission 自己的防线。
        """
        from app.judge.config import ParsedConfig

        async def _empty_config(*args, **kwargs):
            return ParsedConfig(
                type="default",
                time_limit_ms=1000,
                memory_limit_kb=262144,
                filename=None,
                checker_type="default",
                cases=[],
                subtasks=[],
                languages=["cpp17", "python3"],
            )

        monkeypatch.setattr(submissions.problem_files, "load_config", _empty_config)
        owner = await _user(session)
        problem = await _problem(session, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 422
        assert error.value.detail == {
            "code": "INVALID_CONFIG",
            "message": "该题还没有可用的测试数据",
        }

    async def test_rejects_oversized_code(self, session, monkeypatch):
        fake = get_settings().model_copy(update={"judge_code_max_bytes": 5})
        monkeypatch.setattr(submissions, "get_settings", lambda: fake)
        owner = await _user(session)
        problem = await _problem(session, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(
                session, owner.id, _payload(problem, code="int main(){}")
            )

        assert error.value.status_code == 413
        assert error.value.detail["code"] == "CODE_TOO_LARGE"

    async def test_rejects_when_global_queue_is_full(self, session, monkeypatch):
        monkeypatch.setattr(submissions, "_MAX_QUEUE", 1)
        owner = await _user(session)
        other = await _user(session)
        problem = await _problem(session, owner)
        other_problem = await _problem(session, other)
        await _submission(session, other_problem, other, status_value=status.WAITING)
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 429
        assert error.value.detail["code"] == "SUBMISSION_QUEUE_FULL"

    async def test_rejects_when_user_already_has_running_submission(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        await _submission(session, problem, owner, status_value=status.JUDGING)
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, owner.id, _payload(problem))

        assert error.value.status_code == 429
        assert error.value.detail["code"] == "SUBMISSION_RUNNING"

    async def test_rejects_foreign_problem(self, session):
        owner = await _user(session)
        stranger = await _user(session)
        problem = await _problem(session, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.create_submission(session, stranger.id, _payload(problem))

        assert error.value.status_code == 404


class TestListAndDetail:
    async def _fixture(self, session):
        owner = await _user(session)
        first = await _problem(session, owner)
        second = await _problem(session, owner)
        base = datetime(2026, 1, 1, tzinfo=UTC)
        accepted = await _submission(
            session, first, owner, status_value=status.ACCEPTED,
            created_at=base,
        )
        wrong = await _submission(
            session, first, owner, status_value=status.WRONG_ANSWER,
            created_at=base + timedelta(seconds=1),
        )
        run = await _submission(
            session, first, owner, status_value=status.WAITING,
            submission_type="run", created_at=base + timedelta(seconds=2),
        )
        other = await _submission(
            session, second, owner, status_value=status.ACCEPTED,
            created_at=base + timedelta(seconds=3),
        )
        await session.commit()
        return owner, first, second, accepted, wrong, run, other

    async def test_filters_by_problem_status_and_type(self, session):
        owner, first, _second, accepted, wrong, run, other = await self._fixture(session)

        by_problem = await submissions.list_submissions(
            session, owner.id, problem_id=str(first.id), submission_type=None
        )
        assert by_problem.total == 3
        assert {item.id for item in by_problem.items} == {accepted.id, wrong.id, run.id}

        by_status = await submissions.list_submissions(
            session, owner.id, status_value=status.ACCEPTED
        )
        assert by_status.total == 2
        assert {item.id for item in by_status.items} == {accepted.id, other.id}

        runs = await submissions.list_submissions(
            session, owner.id, submission_type="run"
        )
        assert [item.id for item in runs.items] == [run.id]

        everything = await submissions.list_submissions(
            session, owner.id, submission_type=None
        )
        assert everything.total == 4

    async def test_page_and_page_size_are_clamped(self, session):
        owner, *_ = await self._fixture(session)

        page = await submissions.list_submissions(
            session, owner.id, page=0, page_size=1000, submission_type=None
        )

        assert page.page == 1
        assert page.page_size == 100
        assert page.total == 4
        assert len(page.items) == 4

    async def test_foreign_problem_filter_is_rejected(self, session):
        stranger = await _user(session)
        with pytest.raises(HTTPException) as error:
            await submissions.list_submissions(
                session, stranger.id, problem_id=str(uuid.uuid4())
            )
        assert error.value.status_code == 404

    async def test_get_submission_returns_ordered_cases(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        submission = await _submission(
            session, problem, owner, status_value=status.ACCEPTED, score=100,
            compile_output="ok", stdout="out", stderr="", message="done",
        )
        await _case(session, submission, 2, status.ACCEPTED)
        await _case(session, submission, 1, status.WRONG_ANSWER, subtask_id=0)
        await session.commit()

        detail = await submissions.get_submission(session, submission.id, owner.id)

        assert detail.id == submission.id
        assert detail.problem_title == "Sub"
        assert detail.code == "code"
        assert detail.compile_output == "ok"
        assert detail.rejudge_count == 0
        assert [case.case_no for case in detail.cases] == [1, 2]
        assert detail.cases[0].subtask_id == 0

    async def test_get_submission_missing_raises(self, session):
        owner = await _user(session)
        with pytest.raises(HTTPException) as error:
            await submissions.get_submission(session, uuid.uuid4(), owner.id)
        assert error.value.status_code == 404
        assert error.value.detail["code"] == "SUBMISSION_NOT_FOUND"

    async def test_get_submission_of_other_owner_is_hidden(self, session):
        owner = await _user(session)
        stranger = await _user(session)
        problem = await _problem(session, owner)
        submission = await _submission(session, problem, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.get_submission(session, submission.id, stranger.id)

        assert error.value.status_code == 404


class TestRejudge:
    async def test_rejudge_active_submission_is_rejected(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        submission = await _submission(session, problem, owner, status_value=status.COMPILING)
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await submissions.rejudge_submission(session, submission.id, owner.id)

        assert error.value.status_code == 409
        assert error.value.detail["code"] == "SUBMISSION_RUNNING"

    async def test_rejudge_clears_result_state(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        submission = await _submission(
            session,
            problem,
            owner,
            status_value=status.ACCEPTED,
            score=100,
            time_ms=12,
            memory_kb=34,
            compile_output="c",
            stdout="o",
            stderr="e",
            message="m",
            judged_at=datetime.now(UTC),
            locked_at=datetime.now(UTC),
            judge_node="node-1",
        )
        await _case(session, submission, 1, status.ACCEPTED, score=100)
        await session.commit()

        await submissions.rejudge_submission(session, submission.id, owner.id)
        await session.refresh(submission)

        assert submission.status == status.WAITING
        assert submission.score == 0
        assert submission.time_ms == 0
        assert submission.memory_kb == 0
        assert submission.compile_output is None
        assert submission.stdout is None
        assert submission.stderr is None
        assert submission.message is None
        assert submission.judged_at is None
        assert submission.locked_at is None
        assert submission.judge_node is None
        assert submission.rejudge_count == 1
        remaining = (
            await session.scalars(
                select(SubmissionCase).where(
                    SubmissionCase.submission_id == submission.id
                )
            )
        ).all()
        assert remaining == []

    async def test_rejudge_problem_resets_only_non_active_and_honours_limit(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        base = datetime(2026, 1, 1, tzinfo=UTC)
        oldest = await _submission(
            session, problem, owner, status_value=status.WRONG_ANSWER, created_at=base
        )
        middle = await _submission(
            session, problem, owner, status_value=status.ACCEPTED,
            created_at=base + timedelta(seconds=1),
        )
        newest = await _submission(
            session, problem, owner, status_value=status.ACCEPTED,
            created_at=base + timedelta(seconds=2),
        )
        active = await _submission(
            session, problem, owner, status_value=status.JUDGING,
            created_at=base + timedelta(seconds=3),
        )
        await session.commit()

        count = await submissions.rejudge_problem(
            session, str(problem.id), owner.id, limit=2
        )

        assert count == 2
        for row in (newest, middle):
            await session.refresh(row)
            assert row.status == status.WAITING
            assert row.rejudge_count == 1
        await session.refresh(oldest)
        await session.refresh(active)
        assert oldest.status == status.WRONG_ANSWER
        assert oldest.rejudge_count == 0
        assert active.status == status.JUDGING
        assert active.rejudge_count == 0

    async def test_rejudge_problem_accepts_zero_limit(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        await _submission(session, problem, owner, status_value=status.ACCEPTED)
        await session.commit()

        assert await submissions.rejudge_problem(session, str(problem.id), owner.id, limit=0) == 1

    async def test_rejudge_problem_requires_owner(self, session):
        owner = await _user(session)
        stranger = await _user(session)
        problem = await _problem(session, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.rejudge_problem(session, str(problem.id), stranger.id)

        assert error.value.status_code == 404


class TestStatistics:
    async def test_statistics_aggregates_submit_rows_only(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)
        base = datetime(2026, 1, 1, tzinfo=UTC)
        accepted = await _submission(
            session, problem, owner, status_value=status.ACCEPTED,
            language="cpp17", time_ms=10, memory_kb=512, created_at=base,
        )
        wrong = await _submission(
            session, problem, owner, status_value=status.WRONG_ANSWER,
            language="python3", time_ms=30, memory_kb=1024,
            created_at=base + timedelta(seconds=1),
        )
        await _submission(
            session, problem, owner, status_value=status.ACCEPTED,
            submission_type="run", time_ms=999, memory_kb=9999,
            created_at=base + timedelta(seconds=2),
        )
        await _case(session, accepted, 1, status.ACCEPTED, score=50)
        await _case(session, accepted, 2, status.ACCEPTED, score=50)
        await _case(session, wrong, 1, status.WRONG_ANSWER)
        await _case(session, wrong, 2, status.ACCEPTED)
        await session.commit()

        stats = await submissions.statistics(session, str(problem.id), owner.id)

        assert stats.total_submissions == 2
        assert stats.accepted_submissions == 1
        assert stats.acceptance_rate == 0.5
        assert stats.status_counts == {"1": 1, "2": 1}
        assert [(item.case_no, item.total, item.passed) for item in stats.case_stats] == [
            (1, 2, 1),
            (2, 2, 2),
        ]
        assert stats.avg_time_ms == 20.0
        assert stats.max_time_ms == 30
        assert stats.avg_memory_kb == 768.0
        assert stats.max_memory_kb == 1024
        assert stats.language_counts == {"cpp17": 1, "python3": 1}
        assert [item.id for item in stats.recent] == [wrong.id, accepted.id]
        assert all(item.type == "submit" for item in stats.recent)

    async def test_statistics_without_submissions(self, session):
        owner = await _user(session)
        problem = await _problem(session, owner)

        stats = await submissions.statistics(session, str(problem.id), owner.id)

        assert stats.total_submissions == 0
        assert stats.accepted_submissions == 0
        assert stats.acceptance_rate == 0.0
        assert stats.status_counts == {}
        assert stats.case_stats == []
        assert stats.avg_time_ms == 0.0
        assert stats.max_time_ms == 0
        assert stats.avg_memory_kb == 0.0
        assert stats.max_memory_kb == 0
        assert stats.language_counts == {}
        assert stats.recent == []

    async def test_statistics_requires_owner(self, session):
        owner = await _user(session)
        stranger = await _user(session)
        problem = await _problem(session, owner)

        with pytest.raises(HTTPException) as error:
            await submissions.statistics(session, str(problem.id), stranger.id)

        assert error.value.status_code == 404
