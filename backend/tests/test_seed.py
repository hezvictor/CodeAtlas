"""Seed command tests for templates, A+B testdata and backfill."""

import uuid

import pytest
from sqlalchemy import func, select

from app import seed
from app.models import Problem, ProblemFile, User

pytestmark = pytest.mark.integration


async def _user(session) -> User:
    user = User(
        email=f"seed-{uuid.uuid4().hex[:8]}@example.com",
        nickname="seed",
        password_hash="x",
    )
    session.add(user)
    await session.commit()
    return user


async def test_upsert_templates_is_idempotent(session):
    await seed.upsert_templates(session)
    await seed.upsert_templates(session)
    count = await session.scalar(
        select(func.count()).select_from(Problem).where(Problem.source_type == "system")
    )
    assert count == 5
    aplusb = await session.scalar(select(Problem).where(Problem.slug == "a-plus-b"))
    assert aplusb is not None
    assert aplusb.supported_languages == ["cpp17", "python3"]


async def test_upload_testdata_and_backfill(session):
    await seed.upsert_templates(session)
    await seed.upload_testdata(session)
    for slug, expected in seed.TEMPLATE_TESTDATA.items():
        template = await session.scalar(select(Problem).where(Problem.slug == slug))
        files = (
            await session.scalars(
                select(ProblemFile).where(ProblemFile.problem_id == template.id)
            )
        ).all()
        assert {row.filename for row in files} == set(expected), slug

    user = await _user(session)
    await seed.backfill_users(session)
    copies = (
        await session.scalars(select(Problem).where(Problem.owner_user_id == user.id))
    ).all()
    assert len(copies) == 5
    copied_aplusb = next(item for item in copies if item.title == "A + B Problem")
    copied_files = (
        await session.scalars(
            select(ProblemFile).where(ProblemFile.problem_id == copied_aplusb.id)
        )
    ).all()
    assert len(copied_files) == 4


async def test_backfill_default_testdata_fills_missing_files(session):
    await seed.upsert_templates(session)
    await seed.upload_testdata(session)
    user = await _user(session)
    old_copy = Problem(
        owner_user_id=user.id,
        source_type="default",
        slug=f"default-hello-world-{user.id.hex}",
        display_id=1,
        title="Hello World",
        difficulty="入门",
        tags=["基础输出"],
        statement="输出 Hello World。",
        input_description="无。",
        output_description="一行 Hello World。",
        examples=[],
        constraints="无。",
        supported_languages=["cpp17", "python3"],
        judge_config=seed.DEFAULT_CONFIG,
    )
    session.add(old_copy)
    await session.commit()

    count = await seed.backfill_default_testdata(session)
    assert count >= 1
    files = (
        await session.scalars(
            select(ProblemFile).where(ProblemFile.problem_id == old_copy.id)
        )
    ).all()
    assert {row.filename for row in files} == {"1.in", "1.out"}
