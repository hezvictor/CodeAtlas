"""Submission creation, records, rejudge and statistics."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..judge import status
from ..judge.config import FormatConfigError
from ..models import Problem, Submission, SubmissionCase
from ..schemas import (
    CaseStat,
    ProblemStatistics,
    SubmissionCaseResponse,
    SubmissionCreate,
    SubmissionDetail,
    SubmissionPage,
    SubmissionSummary,
)
from . import problem_files
from .problems import (
    TESTDATA_INVALID,
    TESTDATA_MISSING,
    TESTDATA_VERIFYING,
    get_owned_problem,
)

_RUNNING = (status.WAITING, status.JUDGING, status.COMPILING)
_ACTIVE = (status.JUDGING, status.COMPILING)
_MAX_QUEUE = 20


def _summary(problem: Problem, submission: Submission) -> SubmissionSummary:
    return SubmissionSummary(
        id=submission.id,
        problem_id=submission.problem_id,
        problem_display_id=problem.display_id,
        problem_title=problem.title,
        language=submission.language,
        status=submission.status,
        score=submission.score,
        time_ms=submission.time_ms,
        memory_kb=submission.memory_kb,
        type=submission.submission_type,
        created_at=submission.created_at,
        judged_at=submission.judged_at,
    )


def _detail(problem: Problem, submission: Submission, cases: list[SubmissionCase]) -> SubmissionDetail:
    return SubmissionDetail(
        **_summary(problem, submission).model_dump(),
        code=submission.code,
        compile_output=submission.compile_output,
        stdout=submission.stdout,
        stderr=submission.stderr,
        message=submission.message,
        rejudge_count=submission.rejudge_count,
        cases=[
            SubmissionCaseResponse(
                case_no=case.case_no,
                subtask_id=case.subtask_id,
                status=case.status,
                score=case.score,
                time_ms=case.time_ms,
                memory_kb=case.memory_kb,
                message=case.message,
            )
            for case in cases
        ],
    )


async def _get_owned_submission(
    session: AsyncSession, submission_id: UUID, user_id: UUID
) -> tuple[Submission, Problem]:
    row = (
        await session.execute(
            select(Submission, Problem)
            .join(Problem, Submission.problem_id == Problem.id)
            .where(
                Submission.id == submission_id,
                Submission.user_id == user_id,
                Problem.owner_user_id == user_id,
            )
        )
    ).first()
    if not row:
        raise HTTPException(404, {"code": "SUBMISSION_NOT_FOUND", "message": "提交不存在"})
    return row[0], row[1]


async def create_submission(
    session: AsyncSession,
    user_id: UUID,
    payload: SubmissionCreate,
    *,
    run: bool = False,
    input_text: str = "",
) -> Submission:
    problem = await get_owned_problem(session, payload.problem_id, user_id)
    if not run and problem.testdata_status in (TESTDATA_MISSING, TESTDATA_INVALID, TESTDATA_VERIFYING):
        raise HTTPException(
            422,
            {
                "code": "TESTDATA_NOT_READY",
                "message": "该题测试数据不可用，暂时不能提交评测；可以先用自定义输入运行自测。",
            },
        )
    if payload.language not in (problem.supported_languages or []):
        raise HTTPException(
            422,
            {
                "code": "UNSUPPORTED_LANGUAGE",
                "message": f"该题不支持语言 {payload.language}",
            },
        )
    try:
        parsed = await problem_files.load_config(
            session, problem, allow_empty=run
        )
    except FormatConfigError as error:
        raise HTTPException(
            422,
            {
                "code": "INVALID_CONFIG",
                "message": error.message,
                "details": error.as_dict(),
            },
        ) from error
    if payload.language not in parsed.languages:
        raise HTTPException(
            422,
            {
                "code": "UNSUPPORTED_LANGUAGE",
                "message": f"config.yaml 未开放语言 {payload.language}",
            },
        )
    if not run and not parsed.cases:
        raise HTTPException(
            422, {"code": "INVALID_CONFIG", "message": "该题还没有可用的测试数据"}
        )
    settings = get_settings()
    if len(payload.code.encode("utf-8")) > settings.judge_code_max_bytes:
        raise HTTPException(413, {"code": "CODE_TOO_LARGE", "message": "代码过长"})
    queue_depth = int(
        await session.scalar(
            select(func.count()).select_from(Submission).where(
                Submission.status.in_(_RUNNING)
            )
        )
        or 0
    )
    if queue_depth >= _MAX_QUEUE:
        raise HTTPException(
            429, {"code": "SUBMISSION_QUEUE_FULL", "message": "评测队列已满，请稍后再试"}
        )
    running_for_user = int(
        await session.scalar(
            select(func.count()).select_from(Submission).where(
                Submission.user_id == user_id,
                Submission.submission_type != "verify",
                Submission.status.in_(_RUNNING),
            )
        )
        or 0
    )
    if running_for_user >= 1:
        raise HTTPException(
            429, {"code": "SUBMISSION_RUNNING", "message": "已有提交在评测中，请稍后再试"}
        )
    submission = Submission(
        problem_id=problem.id,
        user_id=user_id,
        language=payload.language,
        code=payload.code,
        status=status.WAITING,
        submission_type="run" if run else "submit",
        input=input_text if run else None,
    )
    session.add(submission)
    await session.commit()
    await session.refresh(submission)
    return submission


async def list_submissions(
    session: AsyncSession,
    user_id: UUID,
    *,
    problem_id: str | None = None,
    status_value: int | None = None,
    submission_type: str | None = "submit",
    page: int = 1,
    page_size: int = 20,
) -> SubmissionPage:
    page = max(page, 1)
    page_size = max(1, min(page_size, 100))
    filters = [Submission.user_id == user_id]
    if problem_id:
        problem = await get_owned_problem(session, problem_id, user_id)
        filters.append(Submission.problem_id == problem.id)
    if status_value is not None:
        filters.append(Submission.status == status_value)
    if submission_type:
        filters.append(Submission.submission_type == submission_type)
    total = int(
        await session.scalar(select(func.count()).select_from(Submission).where(*filters)) or 0
    )
    rows = (
        await session.execute(
            select(Submission, Problem)
            .join(Problem, Submission.problem_id == Problem.id)
            .where(*filters)
            .order_by(Submission.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return SubmissionPage(
        items=[_summary(problem, submission) for submission, problem in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


async def get_submission(
    session: AsyncSession, submission_id: UUID, user_id: UUID
) -> SubmissionDetail:
    submission, problem = await _get_owned_submission(session, submission_id, user_id)
    cases = list(
        (
            await session.scalars(
                select(SubmissionCase)
                .where(SubmissionCase.submission_id == submission.id)
                .order_by(SubmissionCase.case_no.asc())
            )
        ).all()
    )
    return _detail(problem, submission, cases)


async def rejudge_submission(
    session: AsyncSession, submission_id: UUID, user_id: UUID
) -> None:
    submission, _problem = await _get_owned_submission(session, submission_id, user_id)
    if submission.status in _ACTIVE:
        raise HTTPException(
            409, {"code": "SUBMISSION_RUNNING", "message": "该提交正在评测中"}
        )
    await _reset_submission(session, submission)
    submission.rejudge_count += 1
    await session.commit()


async def rejudge_problem(
    session: AsyncSession, problem_id: str, user_id: UUID, limit: int = 200
) -> int:
    problem = await get_owned_problem(session, problem_id, user_id)
    submissions = (
        await session.scalars(
            select(Submission)
            .where(
                Submission.problem_id == problem.id,
                Submission.submission_type != "verify",
                Submission.status.notin_(_ACTIVE),
            )
            .order_by(Submission.created_at.desc())
            .limit(max(1, min(limit, 500)))
        )
    ).all()
    for submission in submissions:
        await _reset_submission(session, submission)
        submission.rejudge_count += 1
    await session.commit()
    return len(submissions)


async def _reset_submission(session: AsyncSession, submission: Submission) -> None:
    await session.execute(
        delete(SubmissionCase).where(SubmissionCase.submission_id == submission.id)
    )
    submission.status = status.WAITING
    submission.score = 0
    submission.time_ms = 0
    submission.memory_kb = 0
    submission.compile_output = None
    submission.stdout = None
    submission.stderr = None
    submission.message = None
    submission.judged_at = None
    submission.locked_at = None
    submission.judge_node = None


async def statistics(
    session: AsyncSession, problem_id: str, user_id: UUID
) -> ProblemStatistics:
    problem = await get_owned_problem(session, problem_id, user_id)
    base = (
        Submission.problem_id == problem.id,
        Submission.submission_type == "submit",
    )
    total = int(await session.scalar(select(func.count()).select_from(Submission).where(*base)) or 0)
    accepted = int(
        await session.scalar(
            select(func.count()).select_from(Submission).where(*base, Submission.status == 1)
        )
        or 0
    )
    status_rows = (
        await session.execute(
            select(Submission.status, func.count()).where(*base).group_by(Submission.status)
        )
    ).all()
    status_counts = {str(row[0]): int(row[1]) for row in status_rows}
    case_rows = (
        await session.execute(
            select(
                SubmissionCase.case_no,
                func.count(),
                func.count().filter(SubmissionCase.status == 1),
            )
            .join(Submission, SubmissionCase.submission_id == Submission.id)
            .where(*base)
            .group_by(SubmissionCase.case_no)
            .order_by(SubmissionCase.case_no)
        )
    ).all()
    aggregates = (
        await session.execute(
            select(
                func.avg(Submission.time_ms),
                func.max(Submission.time_ms),
                func.avg(Submission.memory_kb),
                func.max(Submission.memory_kb),
            ).where(*base)
        )
    ).first()
    language_rows = (
        await session.execute(
            select(Submission.language, func.count()).where(*base).group_by(Submission.language)
        )
    ).all()
    recent_rows = (
        await session.execute(
            select(Submission, Problem)
            .join(Problem, Submission.problem_id == Problem.id)
            .where(*base)
            .order_by(Submission.created_at.desc())
            .limit(10)
        )
    ).all()
    return ProblemStatistics(
        total_submissions=total,
        accepted_submissions=accepted,
        acceptance_rate=(accepted / total) if total else 0.0,
        status_counts=status_counts,
        case_stats=[
            CaseStat(case_no=int(row[0]), total=int(row[1]), passed=int(row[2]))
            for row in case_rows
        ],
        avg_time_ms=float(aggregates[0] or 0) if aggregates else 0.0,
        max_time_ms=int(aggregates[1] or 0) if aggregates else 0,
        avg_memory_kb=float(aggregates[2] or 0) if aggregates else 0.0,
        max_memory_kb=int(aggregates[3] or 0) if aggregates else 0,
        language_counts={str(row[0]): int(row[1]) for row in language_rows},
        recent=[_summary(problem, submission) for submission, _ in recent_rows],
    )
