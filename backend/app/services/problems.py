"""Problem library services.

Every visible problem belongs to exactly one user. System templates
(``owner_user_id IS NULL``) are never returned to clients; they are copied into
a user's library at registration and by the seed script.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ..judge.config import (
    default_judge_config,
    parse_judge_config,
    update_config_limits,
)
from ..models import Problem, ProblemFile, Submission
from ..schemas import (
    FileSummary,
    ProblemCreate,
    ProblemDetail,
    ProblemFacets,
    ProblemPage,
    ProblemSummary,
    ProblemUpdate,
)
from . import problem_files

logger = logging.getLogger(__name__)

TESTDATA_UNKNOWN = "unknown"
TESTDATA_MISSING = "missing"
TESTDATA_UNVERIFIED = "unverified"
TESTDATA_VERIFYING = "verifying"
TESTDATA_VERIFIED = "verified"
TESTDATA_INVALID = "invalid"
TESTDATA_MANUAL = "manual"
TESTDATA_STATUSES = (
    TESTDATA_UNKNOWN,
    TESTDATA_MISSING,
    TESTDATA_UNVERIFIED,
    TESTDATA_VERIFYING,
    TESTDATA_VERIFIED,
    TESTDATA_INVALID,
    TESTDATA_MANUAL,
)


def set_testdata_status(
    problem: Problem,
    status: str,
    *,
    error: str | None = None,
    method: str | None = None,
) -> None:
    problem.testdata_status = status
    problem.testdata_error = error[:4000] if error else None
    problem.testdata_verification_method = method
    problem.testdata_verified_at = datetime.now(UTC) if status == TESTDATA_VERIFIED else None


def visible_problem_filter(user_id: UUID):
    return Problem.owner_user_id == user_id


def tag_filter(tag: str):
    """tags is a JSON column; cast it so containment uses @> instead of LIKE."""
    return cast(Problem.tags, JSONB).contains([tag])


def _parse_identifier(identifier: UUID | str | int) -> tuple[str, object]:
    if isinstance(identifier, UUID):
        return "id", identifier
    if isinstance(identifier, int):
        return "display_id", identifier
    text = str(identifier).strip()
    try:
        return "id", UUID(text)
    except ValueError:
        pass
    if text.isdigit():
        return "display_id", int(text)
    return "id", None


async def get_owned_problem(
    session: AsyncSession, identifier: UUID | str | int, user_id: UUID
) -> Problem:
    field, value = _parse_identifier(identifier)
    if value is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    filters = [visible_problem_filter(user_id)]
    filters.append(Problem.id == value if field == "id" else Problem.display_id == value)
    problem = await session.scalar(select(Problem).where(*filters))
    if not problem:
        raise HTTPException(status_code=404, detail="Problem not found")
    return problem


async def next_display_id(session: AsyncSession, user_id: UUID) -> int:
    current = await session.scalar(
        select(func.max(Problem.display_id)).where(visible_problem_filter(user_id))
    )
    return int(current or 0) + 1


def _n_submit_subquery():
    return (
        select(func.count(Submission.id))
        .where(
            Submission.problem_id == Problem.id,
            Submission.submission_type == "submit",
        )
        .correlate(Problem)
        .scalar_subquery()
    )


def _n_accept_subquery():
    return (
        select(func.count(Submission.id))
        .where(
            Submission.problem_id == Problem.id,
            Submission.submission_type == "submit",
            Submission.status == 1,
        )
        .correlate(Problem)
        .scalar_subquery()
    )


def _solved_exists():
    return exists(
        select(1).where(
            Submission.problem_id == Problem.id,
            Submission.submission_type == "submit",
            Submission.status == 1,
        )
    ).correlate(Problem)


def _attempted_exists():
    return exists(
        select(1).where(
            Submission.problem_id == Problem.id,
            Submission.submission_type == "submit",
        )
    ).correlate(Problem)


def summary_from_row(problem: Problem, *, solved: bool, n_submit: int, n_accept: int) -> ProblemSummary:
    return ProblemSummary(
        id=problem.id,
        display_id=problem.display_id,
        source_type=problem.source_type,
        slug=problem.slug,
        title=problem.title,
        difficulty=problem.difficulty,
        tags=list(problem.tags or []),
        supported_languages=list(problem.supported_languages or []),
        time_limit_ms=problem.time_limit_ms,
        memory_limit_kb=problem.memory_limit_kb,
        testdata_status=problem.testdata_status or TESTDATA_UNKNOWN,
        solved=bool(solved),
        n_submit=int(n_submit or 0),
        n_accept=int(n_accept or 0),
        updated_at=problem.updated_at,
    )


async def problem_detail(session: AsyncSession, problem: Problem) -> ProblemDetail:
    n_submit = int(
        await session.scalar(
            select(func.count(Submission.id)).where(
                Submission.problem_id == problem.id,
                Submission.submission_type == "submit",
            )
        )
        or 0
    )
    n_accept = int(
        await session.scalar(
            select(func.count(Submission.id)).where(
                Submission.problem_id == problem.id,
                Submission.submission_type == "submit",
                Submission.status == 1,
            )
        )
        or 0
    )
    summary = summary_from_row(
        problem, solved=n_accept > 0, n_submit=n_submit, n_accept=n_accept
    )
    files = await problem_files.files_summary(session, problem)
    return ProblemDetail(
        **summary.model_dump(),
        statement=problem.statement,
        input_description=problem.input_description,
        output_description=problem.output_description,
        examples=list(problem.examples or []),
        constraints=problem.constraints,
        checker_type=problem.checker_type,
        judge_config=problem.judge_config,
        files_summary={
            key: FileSummary(**value) for key, value in files.items()
        },
        testdata_verified_at=problem.testdata_verified_at,
        testdata_verification_method=problem.testdata_verification_method,
        testdata_error=problem.testdata_error,
        created_at=problem.created_at,
    )


async def search_problems(
    session: AsyncSession,
    user_id: UUID,
    query: str | None = None,
    difficulty: str | None = None,
    tag: str | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> ProblemPage:
    page = max(page, 1)
    page_size = max(1, min(page_size, 100))
    filters = [visible_problem_filter(user_id)]
    if query and query.strip():
        pattern = f"%{query.strip()}%"
        filters.append(
            or_(
                Problem.title.ilike(pattern),
                Problem.slug.ilike(pattern),
                Problem.statement.ilike(pattern),
            )
        )
    if difficulty:
        filters.append(Problem.difficulty == difficulty)
    if tag:
        filters.append(tag_filter(tag))
    if status == "solved":
        filters.append(_solved_exists())
    elif status == "attempted":
        filters.append(_attempted_exists())
        filters.append(~_solved_exists())
    elif status == "unsolved":
        filters.append(~_attempted_exists())

    total = int(
        await session.scalar(select(func.count()).select_from(Problem).where(*filters)) or 0
    )
    rows = (
        await session.execute(
            select(
                Problem,
                _n_submit_subquery().label("n_submit"),
                _n_accept_subquery().label("n_accept"),
                _solved_exists().label("solved"),
            )
            .where(*filters)
            .order_by(Problem.display_id.asc().nulls_last(), Problem.updated_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [
        summary_from_row(
            problem,
            solved=bool(solved),
            n_submit=int(n_submit or 0),
            n_accept=int(n_accept or 0),
        )
        for problem, n_submit, n_accept, solved in rows
    ]
    return ProblemPage(items=items, page=page, page_size=page_size, total=total)


async def problem_facets(session: AsyncSession, user_id: UUID) -> ProblemFacets:
    difficulties = (
        await session.scalars(
            select(Problem.difficulty)
            .where(visible_problem_filter(user_id))
            .distinct()
            .order_by(Problem.difficulty)
        )
    ).all()
    tag_rows = (
        await session.scalars(select(Problem.tags).where(visible_problem_filter(user_id)))
    ).all()
    tags = sorted({tag for row in tag_rows for tag in (row or []) if tag})
    return ProblemFacets(difficulties=list(difficulties), tags=tags)


async def _apply_config(
    session: AsyncSession,
    problem: Problem,
    yaml_text: str | None,
    *,
    time_limit_ms: int | None,
    memory_limit_kb: int | None,
) -> None:
    names = await problem_files.testdata_names(session, problem)
    if yaml_text is not None:
        parsed = parse_judge_config(
            yaml_text,
            names,
            default_time_ms=problem.time_limit_ms,
            default_memory_kb=problem.memory_limit_kb,
            allow_empty=True,
        )
        final_yaml = yaml_text.strip() + "\n" if yaml_text.strip() else default_judge_config()
        if time_limit_ms is not None or memory_limit_kb is not None:
            final_yaml = update_config_limits(
                final_yaml,
                time_limit_ms or parsed.time_limit_ms,
                memory_limit_kb or parsed.memory_limit_kb,
            )
            parsed = parse_judge_config(
                final_yaml,
                names,
                default_time_ms=parsed.time_limit_ms,
                default_memory_kb=parsed.memory_limit_kb,
                allow_empty=True,
            )
        problem.judge_config = final_yaml
        problem.time_limit_ms = parsed.time_limit_ms
        problem.memory_limit_kb = parsed.memory_limit_kb
        problem.checker_type = parsed.checker_type
        return
    if time_limit_ms is not None or memory_limit_kb is not None:
        await problem_files.update_limits(
            session,
            problem,
            time_limit_ms or problem.time_limit_ms,
            memory_limit_kb or problem.memory_limit_kb,
        )


async def create_problem(
    session: AsyncSession, user_id: UUID, payload: ProblemCreate
) -> Problem:
    problem_id = uuid.uuid4()
    data = payload.model_dump(exclude={"judge_config"})
    problem = Problem(
        id=problem_id,
        owner_user_id=user_id,
        source_type="user",
        slug=f"custom-{problem_id.hex}",
        display_id=await next_display_id(session, user_id),
        testdata_status=TESTDATA_MISSING,
        **data,
    )
    session.add(problem)
    await session.flush()
    await _apply_config(
        session,
        problem,
        payload.judge_config,
        time_limit_ms=payload.time_limit_ms,
        memory_limit_kb=payload.memory_limit_kb,
    )
    if not problem.judge_config:
        problem.judge_config = default_judge_config(
            problem.time_limit_ms, problem.memory_limit_kb
        )
    return problem


async def update_problem(
    session: AsyncSession, problem: Problem, payload: ProblemUpdate
) -> Problem:
    data = payload.model_dump(exclude_unset=True)
    yaml_text = data.pop("judge_config", None)
    time_limit_ms = data.pop("time_limit_ms", None)
    memory_limit_kb = data.pop("memory_limit_kb", None)
    changed_fields = {
        field for field, value in data.items()
        if getattr(problem, field, None) != value
    }
    for field, value in data.items():
        setattr(problem, field, value)
    if {"statement", "input_description", "output_description", "examples", "constraints"} & changed_fields \
            and problem.testdata_status == TESTDATA_VERIFIED:
        set_testdata_status(problem, TESTDATA_UNVERIFIED)
    if yaml_text is not None or time_limit_ms is not None or memory_limit_kb is not None:
        await _apply_config(
            session,
            problem,
            yaml_text,
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
        )
    await session.flush()
    return problem


async def delete_problem(session: AsyncSession, problem: Problem) -> None:
    await problem_files.delete_problem_objects(problem)
    await session.delete(problem)
    await session.flush()


async def copy_problem(
    session: AsyncSession, source: Problem, user_id: UUID
) -> Problem:
    new_id = uuid.uuid4()
    title = f"{source.title}（副本）"
    if len(title) > 200:
        title = title[:199] + "…"
    target = Problem(
        id=new_id,
        owner_user_id=user_id,
        source_type="user",
        slug=f"copy-{new_id.hex}",
        display_id=await next_display_id(session, user_id),
        title=title,
        difficulty=source.difficulty,
        tags=list(source.tags or []),
        statement=source.statement,
        input_description=source.input_description,
        output_description=source.output_description,
        examples=list(source.examples or []),
        constraints=source.constraints,
        supported_languages=list(source.supported_languages or []),
        time_limit_ms=source.time_limit_ms,
        memory_limit_kb=source.memory_limit_kb,
        judge_config=source.judge_config,
        checker_type=source.checker_type,
        testdata_status=source.testdata_status or TESTDATA_UNKNOWN,
        testdata_verified_at=source.testdata_verified_at,
        testdata_verification_method=source.testdata_verification_method,
        testdata_error=source.testdata_error,
    )
    session.add(target)
    await session.flush()
    warnings = await problem_files.copy_problem_files(session, source, target)
    for warning in warnings:
        logger.warning("copy problem file failed: %s", warning)
    return target


async def clone_system_problems(session: AsyncSession, user_id: UUID) -> list[Problem]:
    templates = (
        await session.scalars(
            select(Problem)
            .where(Problem.owner_user_id.is_(None), Problem.source_type == "system")
            .order_by(Problem.slug.asc())
        )
    ).all()
    rows: list[Problem] = []
    for template in templates:
        target = Problem(
            id=uuid.uuid4(),
            owner_user_id=user_id,
            source_type="default",
            slug=f"default-{template.slug}-{user_id.hex}",
            display_id=await next_display_id(session, user_id),
            title=template.title,
            difficulty=template.difficulty,
            tags=list(template.tags or []),
            statement=template.statement,
            input_description=template.input_description,
            output_description=template.output_description,
            examples=list(template.examples or []),
            constraints=template.constraints,
            supported_languages=list(template.supported_languages or []),
            time_limit_ms=template.time_limit_ms,
            memory_limit_kb=template.memory_limit_kb,
            judge_config=template.judge_config,
            checker_type=template.checker_type,
            testdata_status=template.testdata_status or TESTDATA_UNKNOWN,
            testdata_verified_at=template.testdata_verified_at,
            testdata_verification_method=template.testdata_verification_method,
            testdata_error=template.testdata_error,
        )
        session.add(target)
        await session.flush()
        try:
            await problem_files.copy_problem_files(session, template, target)
        except Exception:
            logger.exception("failed to clone testdata for template %s", template.slug)
        rows.append(target)
    return rows


async def problem_file_rows(session: AsyncSession, problem: Problem) -> list[ProblemFile]:
    return await problem_files.list_rows(session, problem)
