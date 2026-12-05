"""seed 命令行补充测试：缺模板报错、跳过逻辑、回填与参数解析。"""

import argparse
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select

from app import db as app_db
from app import seed
from app.models import Problem, User

pytestmark = pytest.mark.integration


async def _user(session, name="seed") -> User:
    user = User(
        email=f"{name}-{uuid.uuid4().hex[:10]}@example.com",
        nickname=name,
        password_hash="x",
    )
    session.add(user)
    await session.commit()
    return user


async def test_upload_testdata_requires_templates(session):
    await session.execute(delete(Problem).where(Problem.owner_user_id.is_(None)))
    await session.commit()

    with pytest.raises(RuntimeError, match="run --templates first"):
        await seed.upload_testdata(session)


async def test_upsert_templates_updates_existing_rows(session):
    await seed.upsert_templates(session)
    template = await session.scalar(select(Problem).where(Problem.slug == "a-plus-b"))
    template.title = "被改坏的标题"
    template.tags = []
    template.judge_config = ""
    await session.commit()

    await seed.upsert_templates(session)
    await session.refresh(template)

    assert template.title == "A + B Problem"
    assert template.tags == ["基础输入输出", "数学"]
    assert template.owner_user_id is None
    assert template.source_type == "system"
    assert template.display_id is None
    assert template.time_limit_ms == 1000


async def test_upload_testdata_seeds_every_template(session):
    await seed.upsert_templates(session)

    await seed.upload_testdata(session)

    for slug, expected in seed.TEMPLATE_TESTDATA.items():
        template = await session.scalar(select(Problem).where(Problem.slug == slug))
        files = await seed.problem_files.list_rows(session, template)
        assert {row.filename for row in files} == set(expected), slug


async def test_backfill_users_skips_users_with_existing_problems(session):
    user = await _user(session)
    session.add(
        Problem(
            owner_user_id=user.id,
            source_type="user",
            slug=f"existing-{uuid.uuid4().hex}",
            display_id=1,
            title="existing",
            difficulty="easy",
            tags=[],
            statement="s",
            input_description="i",
            output_description="o",
            examples=[],
            constraints="c",
            supported_languages=["cpp17"],
        )
    )
    await session.commit()

    assert await seed.backfill_users(session) == 0
    count = await session.scalar(
        select(func.count()).select_from(Problem).where(Problem.owner_user_id == user.id)
    )
    assert count == 1


async def test_backfill_users_force_clones_again(session):
    user = await _user(session)
    session.add(
        Problem(
            owner_user_id=user.id,
            source_type="user",
            slug=f"existing-{uuid.uuid4().hex}",
            display_id=1,
            title="existing",
            difficulty="easy",
            tags=[],
            statement="s",
            input_description="i",
            output_description="o",
            examples=[],
            constraints="c",
            supported_languages=["cpp17"],
        )
    )
    await session.commit()

    assert await seed.backfill_users(session, force=True) == 1
    count = await session.scalar(
        select(func.count()).select_from(Problem).where(Problem.owner_user_id == user.id)
    )
    assert count == 6


async def test_backfill_default_testdata_ignores_users_without_copies(session):
    user = await _user(session)

    assert await seed.backfill_default_testdata(session) == 0
    count = await session.scalar(
        select(func.count()).select_from(Problem).where(Problem.owner_user_id == user.id)
    )
    assert count == 0


async def test_backfill_default_testdata_reports_warnings_and_fills_config(
    session, monkeypatch
):
    async def _warning(*args, **kwargs):
        return ["1.in: copy failed"]

    monkeypatch.setattr(seed.problem_files, "copy_missing_files", _warning)
    user = await _user(session)
    template = await session.scalar(select(Problem).where(Problem.slug == "a-plus-b"))
    copy = Problem(
        owner_user_id=user.id,
        source_type="default",
        slug=f"default-a-plus-b-{user.id.hex}",
        display_id=1,
        title="A + B Problem",
        difficulty="入门",
        tags=[],
        statement="s",
        input_description="i",
        output_description="o",
        examples=[],
        constraints="c",
        supported_languages=["cpp17", "python3"],
    )
    configured = Problem(
        owner_user_id=user.id,
        source_type="default",
        slug=f"default-hello-world-{user.id.hex}",
        display_id=2,
        title="Hello World",
        difficulty="入门",
        tags=[],
        statement="s",
        input_description="i",
        output_description="o",
        examples=[],
        constraints="c",
        supported_languages=["cpp17", "python3"],
        judge_config="type: default\ntime: 9s\nmemory: 512m\n",
    )
    session.add_all([copy, configured])
    await session.commit()

    assert await seed.backfill_default_testdata(session) == 2
    await session.refresh(copy)
    await session.refresh(configured)

    assert copy.judge_config == template.judge_config
    assert copy.time_limit_ms == template.time_limit_ms
    assert copy.memory_limit_kb == template.memory_limit_kb
    assert copy.checker_type == template.checker_type
    # 已有配置的副本不会被模板覆盖。
    assert configured.judge_config == "type: default\ntime: 9s\nmemory: 512m\n"


async def test_backfill_default_testdata_skips_populated_copies(session):
    user = await _user(session)
    copy = Problem(
        owner_user_id=user.id,
        source_type="default",
        slug=f"default-a-plus-b-{user.id.hex}",
        display_id=1,
        title="A + B Problem",
        difficulty="入门",
        tags=[],
        statement="s",
        input_description="i",
        output_description="o",
        examples=[],
        constraints="c",
        supported_languages=["cpp17", "python3"],
    )
    session.add(copy)
    await session.commit()
    await seed.problem_files.put_file(
        session, copy, seed.problem_files.TESTDATA, "1.in", b"x", overwrite=True
    )
    await session.commit()

    assert await seed.backfill_default_testdata(session) == 0


def test_parse_args_defaults_to_all_when_nothing_selected(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["app.seed"])

    args = seed._parse_args()

    assert args.all is False
    assert args.templates is False
    assert args.testdata is False
    assert args.backfill_users is False
    assert args.backfill_testdata is False
    assert args.force_defaults is False


def test_parse_args_reads_every_flag(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "app.seed",
            "--templates",
            "--testdata",
            "--backfill-users",
            "--backfill-testdata",
            "--force-defaults",
        ],
    )

    args = seed._parse_args()

    assert args.templates is True
    assert args.testdata is True
    assert args.backfill_users is True
    assert args.backfill_testdata is True
    assert args.force_defaults is True
    assert args.all is False


def _namespace(**overrides) -> argparse.Namespace:
    values = {
        "all": False,
        "templates": False,
        "testdata": False,
        "backfill_users": False,
        "backfill_testdata": False,
        "force_defaults": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


async def test_main_runs_everything_when_no_flag_selected(monkeypatch):
    calls: list[str] = []

    def _record(name):
        async def _run(*args, **kwargs):
            calls.append(name)

        return _run

    monkeypatch.setattr(seed, "_parse_args", lambda: _namespace())
    monkeypatch.setattr(seed, "session_factory", app_db.session_factory)
    monkeypatch.setattr(seed, "upsert_templates", _record("templates"))
    monkeypatch.setattr(seed, "upload_testdata", _record("testdata"))
    monkeypatch.setattr(seed, "backfill_users", _record("backfill_users"))
    monkeypatch.setattr(
        seed, "backfill_default_testdata", _record("backfill_testdata")
    )

    await seed._main()

    assert calls == ["templates", "testdata", "backfill_users", "backfill_testdata"]


async def test_main_respects_explicit_flags_and_force(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def _record(name):
        async def _run(*args, **kwargs):
            calls.append((name, kwargs))

        return _run

    monkeypatch.setattr(
        seed,
        "_parse_args",
        lambda: _namespace(backfill_users=True, force_defaults=True),
    )
    monkeypatch.setattr(seed, "session_factory", app_db.session_factory)
    monkeypatch.setattr(seed, "upsert_templates", _record("templates"))
    monkeypatch.setattr(seed, "upload_testdata", _record("testdata"))
    monkeypatch.setattr(seed, "backfill_users", _record("backfill_users"))
    monkeypatch.setattr(
        seed, "backfill_default_testdata", _record("backfill_testdata")
    )

    await seed._main()

    assert calls == [("backfill_users", {"force": True})]


async def test_main_runs_only_selected_step(monkeypatch):
    calls: list[str] = []

    def _record(name):
        async def _run(*args, **kwargs):
            calls.append(name)

        return _run

    monkeypatch.setattr(seed, "_parse_args", lambda: _namespace(templates=True))
    monkeypatch.setattr(seed, "session_factory", app_db.session_factory)
    monkeypatch.setattr(seed, "upsert_templates", _record("templates"))
    monkeypatch.setattr(seed, "upload_testdata", _record("testdata"))
    monkeypatch.setattr(seed, "backfill_users", _record("backfill_users"))
    monkeypatch.setattr(
        seed, "backfill_default_testdata", _record("backfill_testdata")
    )

    await seed._main()

    assert calls == ["templates"]


def test_main_entrypoint_delegates_to_asyncio(monkeypatch):
    captured = []

    def _fake_run(coroutine):
        captured.append(coroutine)
        coroutine.close()

    monkeypatch.setattr(seed.asyncio, "run", _fake_run)

    seed.main()

    assert len(captured) == 1


def test_module_guard_runs_main_when_executed_as_script(monkeypatch):
    """以 __main__ 身份执行模块源码，验证 `if __name__ == "__main__"` 入口。"""
    captured = []

    def _fake_run(coroutine):
        captured.append(coroutine)
        coroutine.close()

    monkeypatch.setattr(seed.asyncio, "run", _fake_run)
    source = Path(seed.__file__).read_text(encoding="utf-8-sig")
    namespace = {
        "__name__": "__main__",
        "__file__": seed.__file__,
        "__package__": "app",
    }

    exec(compile(source, seed.__file__, "exec"), namespace)

    assert len(captured) == 1
    assert callable(namespace["main"])
