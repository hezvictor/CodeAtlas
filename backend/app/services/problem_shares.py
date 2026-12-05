"""Immutable problem share snapshots and short-code imports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..models import Problem, ProblemShare, User
from ..storage.s3 import S3Storage
from . import problem_files
from .problems import next_display_id

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford: no I, L, O, U
_NORMALIZE = str.maketrans({"I": "1", "L": "1", "O": "0"})
_SNAPSHOT_FIELDS = (
    "title", "difficulty", "tags", "statement", "input_description", "output_description",
    "examples", "constraints", "supported_languages", "time_limit_ms", "memory_limit_kb",
    "judge_config", "checker_type", "testdata_status", "testdata_verification_method",
)


def normalize_code(value: str) -> str:
    raw = "".join(ch for ch in (value or "").upper() if ch.isalnum())
    if len(raw) == 14 and raw.startswith("CA"):
        raw = raw[2:]
    raw = raw.translate(_NORMALIZE)
    if len(raw) != 12 or any(ch not in ALPHABET for ch in raw):
        raise ValueError("INVALID_SHARE_CODE")
    return raw


def display_code(code: str) -> str:
    return "CA-" + "-".join(code[i:i + 4] for i in range(0, 12, 4))


def _new_code() -> str:
    import secrets

    return "".join(secrets.choice(ALPHABET) for _ in range(12))


def _snapshot(problem: Problem) -> dict:
    data = {field: getattr(problem, field) for field in _SNAPSHOT_FIELDS}
    data["examples"] = list(data.get("examples") or [])
    data["tags"] = list(data.get("tags") or [])
    data["supported_languages"] = list(data.get("supported_languages") or [])
    return data


def _is_active(share: ProblemShare) -> bool:
    now = datetime.now(UTC)
    if share.revoked_at is not None:
        return False
    if share.expires_at is not None:
        expires = share.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if expires <= now:
            return False
    return True


async def _copy_testdata(problem: Problem, share_id: UUID) -> tuple[str, int]:
    settings = get_settings()
    storage = S3Storage()
    source = problem_files.problem_prefix(problem) + "/testdata/"
    target = f"shares/{share_id}/testdata/"
    keys = await storage.list_prefix(source, bucket=settings.judge_bucket)
    total = 0
    for key in keys:
        filename = key.rsplit("/", 1)[-1]
        data = await storage.get_bytes(key, bucket=settings.judge_bucket)
        total += len(data)
        if total > settings.problem_share_max_bytes:
            raise ValueError("SHARE_TOO_LARGE")
        await storage.put_bytes(
            target + filename, data,
            problem_files.content_type_for(filename),
            bucket=settings.judge_bucket,
        )
    return target, total


async def _share_files(share: ProblemShare) -> list[tuple[str, bytes]]:
    if not share.include_testdata or not share.testdata_prefix:
        return []
    storage = S3Storage()
    keys = await storage.list_prefix(share.testdata_prefix, bucket=get_settings().judge_bucket)
    result = []
    for key in keys:
        result.append((key.rsplit("/", 1)[-1], await storage.get_bytes(key, bucket=get_settings().judge_bucket)))
    return result


async def create_share(
    session: AsyncSession, user_id: UUID, problem: Problem,
    *, include_testdata: bool, expires_in_days: int | None,
) -> ProblemShare:
    share_id = uuid.uuid4()
    prefix = None
    size = 0
    if include_testdata:
        try:
            prefix, size = await _copy_testdata(problem, share_id)
        except Exception:
            await S3Storage().delete_prefix(f"shares/{share_id}/", bucket=get_settings().judge_bucket)
            raise
    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_in_days)
        if expires_in_days is not None else None
    )
    for _ in range(20):
        code = _new_code()
        share = ProblemShare(
            id=share_id,
            owner_user_id=user_id,
            problem_id=problem.id,
            code=code,
            snapshot=_snapshot(problem),
            include_testdata=include_testdata,
            testdata_prefix=prefix,
            testdata_size_bytes=size,
            expires_at=expires_at,
        )
        session.add(share)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            continue
        return share
    raise ValueError("SHARE_CODE_COLLISION")


async def active_share(session: AsyncSession, code: str) -> ProblemShare | None:
    try:
        normalized = normalize_code(code)
    except ValueError:
        return None
    share = await session.scalar(select(ProblemShare).where(ProblemShare.code == normalized))
    if share is None or not _is_active(share):
        return None
    return share


async def preview(session: AsyncSession, share: ProblemShare) -> dict:
    snapshot = share.snapshot or {}
    files = await _share_files(share)
    statement = str(snapshot.get("statement") or "")
    return {
        "code": display_code(share.code),
        "title": str(snapshot.get("title") or "未命名题目"),
        "difficulty": str(snapshot.get("difficulty") or ""),
        "tags": list(snapshot.get("tags") or []),
        "statement_excerpt": statement[:500] + ("…" if len(statement) > 500 else ""),
        "include_testdata": bool(share.include_testdata),
        "testdata_count": sum(1 for name, _data in files if name.endswith(".in")),
        "testdata_size_bytes": share.testdata_size_bytes,
        "testdata_status": str(snapshot.get("testdata_status") or "unknown"),
        "created_at": share.created_at,
        "expires_at": share.expires_at,
    }


async def _unique_title(session: AsyncSession, user_id: UUID, base: str) -> str:
    title = base[:200]
    candidate = title
    if not await session.scalar(
        select(Problem.id).where(Problem.owner_user_id == user_id, Problem.title == candidate)
    ):
        return candidate
    index = 1
    while True:
        tail = "（分享）" if index == 1 else f"（分享{index}）"
        candidate = title[: max(0, 200 - len(tail))] + tail
        if not await session.scalar(
            select(Problem.id).where(Problem.owner_user_id == user_id, Problem.title == candidate)
        ):
            return candidate
        index += 1


async def import_share(session: AsyncSession, user_id: UUID, share: ProblemShare) -> Problem:
    snapshot = share.snapshot or {}
    files = await _share_files(share)
    status = str(snapshot.get("testdata_status") or "unknown") if files else "missing"
    problem = Problem(
        owner_user_id=user_id,
        source_type="shared",
        slug=f"shared-{uuid.uuid4().hex}",
        display_id=await next_display_id(session, user_id),
        title=await _unique_title(session, user_id, str(snapshot.get("title") or "分享题目")),
        difficulty=str(snapshot.get("difficulty") or "入门"),
        tags=list(snapshot.get("tags") or []),
        statement=str(snapshot.get("statement") or ""),
        input_description=str(snapshot.get("input_description") or ""),
        output_description=str(snapshot.get("output_description") or ""),
        examples=list(snapshot.get("examples") or []),
        constraints=str(snapshot.get("constraints") or ""),
        supported_languages=list(snapshot.get("supported_languages") or ["cpp17", "python3"]),
        time_limit_ms=int(snapshot.get("time_limit_ms") or 1000),
        memory_limit_kb=int(snapshot.get("memory_limit_kb") or 262144),
        judge_config=str(snapshot.get("judge_config") or ""),
        checker_type=str(snapshot.get("checker_type") or "default"),
        testdata_status=status,
        testdata_verification_method=snapshot.get("testdata_verification_method"),
    )
    session.add(problem)
    await session.flush()
    for filename, data in files:
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, filename, data, overwrite=True,
        )
    if not files:
        problem.testdata_status = "missing"
    share.import_count += 1
    await session.flush()
    return problem


async def list_for_problem(session: AsyncSession, user_id: UUID, problem_id: UUID) -> list[ProblemShare]:
    return list((await session.scalars(
        select(ProblemShare).where(
            ProblemShare.owner_user_id == user_id,
            ProblemShare.problem_id == problem_id,
            ProblemShare.revoked_at.is_(None),
        ).order_by(ProblemShare.created_at.desc())
    )).all())


async def revoke(session: AsyncSession, user_id: UUID, share_id: UUID) -> bool:
    share = await session.scalar(
        select(ProblemShare).where(
            ProblemShare.id == share_id,
            ProblemShare.owner_user_id == user_id,
            ProblemShare.revoked_at.is_(None),
        )
    )
    if share is None:
        return False
    share.revoked_at = datetime.now(UTC)
    await session.flush()
    return True


async def owner_name(session: AsyncSession, user_id: UUID) -> str | None:
    user = await session.get(User, user_id)
    return user.nickname if user else None
