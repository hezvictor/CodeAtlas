"""Integration tests for the judge executor with a fake sandbox."""

import pytest
from sqlalchemy import select

from app.judge import status
from app.judge.config import default_judge_config
from app.judge.execute import judge_submission
from app.models import Submission, SubmissionCase
from app.schemas import ProblemCreate
from app.services import problem_files
from app.services.problems import create_problem

pytestmark = pytest.mark.integration


class FakeSandbox:
    def __init__(self, results):
        self.results = list(results)
        self.deleted = []

    async def run(self, cmd):
        return self.results.pop(0)

    async def fetch_file(self, file_id):
        return b"3\n"

    async def delete_file(self, file_id):
        self.deleted.append(file_id)


class FakeEvents:
    def __init__(self):
        self.events = []

    async def publish(self, submission_id, event, data):
        self.events.append((event, data))


def accepted(stdout="", file_ids=None, time_ns=1_000_000, memory=1024):
    return {
        "status": "Accepted",
        "files": {"stdout": stdout, "stderr": ""},
        "fileIds": file_ids or {},
        "time": time_ns,
        "memory": memory,
        "exitStatus": 0,
    }


async def _problem(session, user):
    return await create_problem(
        session,
        user.id,
        ProblemCreate(
            title="Judge",
            difficulty="入门",
            statement="s",
            input_description="i",
            output_description="o",
            examples=[{"input": "1 2", "output": "3"}],
            constraints="c",
        ),
    )


async def _add_testdata(session, problem):
    await problem_files.put_file(session, problem, "testdata", "1.in", b"1 2\n")
    await problem_files.put_file(session, problem, "testdata", "1.out", b"3\n")
    await problem_files.save_config(session, problem, default_judge_config())
    await session.commit()


async def _submission(session, problem, user, code="int main(){}", language="cpp17"):
    row = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language=language,
        code=code,
        status=status.WAITING,
        submission_type="submit",
    )
    session.add(row)
    await session.commit()
    return row


async def test_accepted_submission_writes_case_and_finishes(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [accepted(file_ids={"main": "exe"}), accepted(stdout="3\n")]
    )
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, sandbox, events)

    assert outcome.status == status.ACCEPTED
    assert outcome.score == 100
    cases = (
        await session.scalars(
            select(SubmissionCase).where(
                SubmissionCase.submission_id == submission.id
            )
        )
    ).all()
    assert len(cases) == 1
    assert cases[0].status == status.ACCEPTED
    assert ("done", outcome.score) in [(event, data.get("score")) for event, data in events.events]
    assert sandbox.deleted == ["exe"]


async def test_wrong_answer_reports_first_diff(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [accepted(file_ids={"main": "exe"}), accepted(stdout="4\n")]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.WRONG_ANSWER
    assert outcome.score == 0
    assert "第 1 行" in (outcome.message or "")


async def test_compile_error_skips_cases(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [{"status": "Nonzero Exit Status", "files": {"stdout": "", "stderr": "syntax error"}, "fileIds": {}, "time": 0, "memory": 0, "exitStatus": 1}]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.COMPILE_ERROR
    assert "syntax error" in (outcome.compile_output or "")


async def test_time_limit_is_recorded(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [accepted(file_ids={"main": "exe"}), {"status": "Time Limit Exceeded", "files": {}, "fileIds": {}, "time": 1_100_000_000, "memory": 1024, "exitStatus": 0}]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.TIME_LIMIT_EXCEEDED
    assert outcome.time_ms >= 1000


async def test_filename_mode_reads_output_file(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    await problem_files.save_config(
        session, problem, "type: default\nfilename: data\ntime: 1s\nmemory: 256m\n"
    )
    await session.commit()
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [
            accepted(file_ids={"main": "exe"}),
            accepted(file_ids={"data.out": "out-1"}),
        ]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.ACCEPTED
    assert set(sandbox.deleted) == {"exe", "out-1"}


async def test_memory_limit_and_sandbox_error(session, user):
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [
            accepted(file_ids={"main": "exe"}),
            {"status": "Memory Limit Exceeded", "files": {}, "fileIds": {}, "time": 0, "memory": 999999999, "exitStatus": 0},
        ]
    )
    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())
    assert outcome.status == status.MEMORY_LIMIT_EXCEEDED

    from app.judge.sandbox import SandboxError

    class BrokenSandbox(FakeSandbox):
        async def run(self, cmd):
            raise SandboxError("offline")

    submission2 = await _submission(session, problem, user)
    outcome2 = await judge_submission(session, submission2, problem, BrokenSandbox([]), FakeEvents())
    assert outcome2.status == status.SYSTEM_ERROR


async def test_self_test_stores_stdout(session, user):
    problem = await _problem(session, user)
    submission = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language="cpp17",
        code="int main(){}",
        status=status.WAITING,
        submission_type="run",
        input="40 2",
    )
    session.add(submission)
    await session.commit()
    sandbox = FakeSandbox(
        [accepted(file_ids={"main": "exe"}), accepted(stdout="42\n")]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.ACCEPTED
    assert outcome.stdout == "42\n"
    assert outcome.score == 100
