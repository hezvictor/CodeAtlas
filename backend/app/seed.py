"""Seed the system problem templates and the default A+B testdata.

Usage::

    python -m app.seed --all
    python -m app.seed --templates
    python -m app.seed --testdata
    python -m app.seed --backfill-users

The command is idempotent. It is intentionally explicit instead of running on
API startup: the template testdata lives in MinIO and the API container should
start even when object storage is temporarily unavailable.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select

from .config import get_settings
from .db import session_factory
from .judge.config import parse_judge_config
from .models import Problem, User
from .services import problem_files
from .services.problems import clone_system_problems

TEMPLATE_LANGUAGES = ["cpp17", "python3"]
DEFAULT_CONFIG = "type: default\ntime: 1s\nmemory: 256m\n"


@dataclass(frozen=True)
class Template:
    id: str
    slug: str
    title: str
    difficulty: str
    tags: list[str]
    statement: str
    input_description: str
    output_description: str
    examples: list[dict]
    constraints: str
    judge_config: str = DEFAULT_CONFIG


TEMPLATES = [
    Template(
        id="00000000-0000-4000-8000-000000000001",
        slug="hello-world",
        title="Hello World",
        difficulty="入门",
        tags=["基础输出"],
        statement="输出一行 `Hello World`。",
        input_description="本题没有输入。",
        output_description="输出一行 `Hello World`。",
        examples=[{"input": "", "output": "Hello World"}],
        constraints="无。",
    ),
    Template(
        id="00000000-0000-4000-8000-000000000002",
        slug="a-plus-b",
        title="A + B Problem",
        difficulty="入门",
        tags=["基础输入输出", "数学"],
        statement="输入 $a$ 和 $b$，输出 $a+b$ 的结果。",
        input_description="一行两个正整数 $a$ 和 $b$。",
        output_description="一行一个正整数 $a+b$。",
        examples=[{"input": "1 2", "output": "3"}],
        constraints="对于 100% 的数据，$1 \\le a, b \\le 10^9$。",
    ),
    Template(
        id="00000000-0000-4000-8000-000000000003",
        slug="basic-io",
        title="基础输入输出",
        difficulty="入门",
        tags=["基础输入输出"],
        statement="读取一个整数和一个实数，并按指定顺序输出。",
        input_description="一行包含整数 $n$ 和实数 $x$。",
        output_description="输出 $n$ 和 $x$，中间用空格分隔。",
        examples=[{"input": "7 3.5", "output": "7 3.5"}],
        constraints="$n$ 为 32 位有符号整数，$x$ 为有限实数。",
    ),
    Template(
        id="00000000-0000-4000-8000-000000000004",
        slug="branch-judgment",
        title="分支判断",
        difficulty="入门",
        tags=["分支判断", "条件处理"],
        statement="给定整数 $n$，判断它是正数、负数还是零。",
        input_description="输入一个整数 $n$。",
        output_description="正数输出 `positive`，负数输出 `negative`，零输出 `zero`。",
        examples=[{"input": "-2", "output": "negative"}],
        constraints="$-10^9 \\le n \\le 10^9$。",
    ),
    Template(
        id="00000000-0000-4000-8000-000000000005",
        slug="simple-loop",
        title="简单循环",
        difficulty="入门",
        tags=["循环", "基础数学"],
        statement="给定 $n$，计算 $1$ 到 $n$ 的整数之和。",
        input_description="输入一个正整数 $n$。",
        output_description="输出 $1+2+\\cdots+n$ 的结果。",
        examples=[{"input": "5", "output": "15"}],
        constraints="$1 \\le n \\le 10^5$。",
    ),
]


TEMPLATE_TESTDATA: dict[str, dict[str, bytes]] = {
    "a-plus-b": {
        "1.in": b"1 2\n",
        "1.out": b"3\n",
        "2.in": b"1000000000 1000000000\n",
        "2.out": b"2000000000\n",
    },
    "hello-world": {
        "1.in": b"",
        "1.out": b"Hello World\n",
    },
    "basic-io": {
        "1.in": b"7 3.5\n",
        "1.out": b"7 3.5\n",
        "2.in": b"-2 0.5\n",
        "2.out": b"-2 0.5\n",
    },
    "branch-judgment": {
        "1.in": b"-2\n",
        "1.out": b"negative\n",
        "2.in": b"0\n",
        "2.out": b"zero\n",
        "3.in": b"5\n",
        "3.out": b"positive\n",
    },
    "simple-loop": {
        "1.in": b"5\n",
        "1.out": b"15\n",
        "2.in": b"1\n",
        "2.out": b"1\n",
        "3.in": b"100000\n",
        "3.out": b"5000050000\n",
    },
}


async def upsert_templates(session) -> None:
    for template in TEMPLATES:
        problem = await session.scalar(select(Problem).where(Problem.slug == template.slug))
        if problem is None:
            problem = Problem(
                id=uuid.UUID(template.id),
                owner_user_id=None,
                source_type="system",
                slug=template.slug,
                display_id=None,
                title=template.title,
                difficulty=template.difficulty,
                tags=list(template.tags),
                statement=template.statement,
                input_description=template.input_description,
                output_description=template.output_description,
                examples=list(template.examples),
                constraints=template.constraints,
                supported_languages=list(TEMPLATE_LANGUAGES),
                time_limit_ms=1000,
                memory_limit_kb=262144,
                judge_config=template.judge_config,
                checker_type="default",
            )
            session.add(problem)
        else:
            problem.owner_user_id = None
            problem.source_type = "system"
            problem.display_id = None
            problem.title = template.title
            problem.difficulty = template.difficulty
            problem.tags = list(template.tags)
            problem.statement = template.statement
            problem.input_description = template.input_description
            problem.output_description = template.output_description
            problem.examples = list(template.examples)
            problem.constraints = template.constraints
            problem.supported_languages = list(TEMPLATE_LANGUAGES)
            problem.judge_config = template.judge_config
        await session.flush()
    await session.commit()


async def upload_testdata(session) -> None:
    await problem_files.ensure_judge_bucket()
    total = 0
    for slug, files in TEMPLATE_TESTDATA.items():
        problem = await session.scalar(select(Problem).where(Problem.slug == slug))
        if problem is None:
            raise RuntimeError(f"{slug} template is missing; run --templates first")
        for filename, data in files.items():
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, filename, data, overwrite=True
            )
        parsed = parse_judge_config(
            problem.judge_config or DEFAULT_CONFIG,
            set(files),
            allow_empty=False,
        )
        problem.judge_config = problem.judge_config or DEFAULT_CONFIG
        problem.time_limit_ms = parsed.time_limit_ms
        problem.memory_limit_kb = parsed.memory_limit_kb
        problem.checker_type = parsed.checker_type
        await session.flush()
        await session.commit()
        total += len(files)
        print(f"seeded {len(files)} testdata files for {slug} (cases={len(parsed.cases)})")
    print(f"seeded {total} testdata files across {len(TEMPLATE_TESTDATA)} templates")


async def backfill_users(session, *, force: bool = False) -> int:
    users = (await session.scalars(select(User).order_by(User.created_at.asc()))).all()
    count = 0
    for user in users:
        existing = await session.scalar(
            select(func.count()).select_from(Problem).where(Problem.owner_user_id == user.id)
        )
        if existing and not force:
            continue
        await clone_system_problems(session, user.id)
        await session.commit()
        count += 1
    print(f"backfilled defaults for {count} user(s)")
    return count


async def backfill_default_testdata(session) -> int:
    """Copy template testdata into existing default copies that lack it.

    Users may already have the five default problems without testdata (created
    before the templates were expanded). Only missing files are copied; a user's
    own edits are never overwritten.
    """
    templates = {
        problem.slug: problem
        for problem in (
            await session.scalars(
                select(Problem).where(
                    Problem.owner_user_id.is_(None), Problem.source_type == "system"
                )
            )
        ).all()
    }
    users = (await session.scalars(select(User).order_by(User.created_at.asc()))).all()
    copies = 0
    for user in users:
        for slug, template in templates.items():
            copy = await session.scalar(
                select(Problem).where(
                    Problem.owner_user_id == user.id,
                    Problem.slug == f"default-{slug}-{user.id.hex}",
                )
            )
            if copy is None:
                continue
            existing = await problem_files.list_rows(session, copy)
            if existing:
                # Do not re-add files a user deliberately removed from an
                # already-populated default copy.
                continue
            warnings = await problem_files.copy_missing_files(session, template, copy)
            for warning in warnings:
                print(f"  skip {user.email}/{slug}: {warning}")
            if not copy.judge_config:
                copy.judge_config = template.judge_config
                copy.time_limit_ms = template.time_limit_ms
                copy.memory_limit_kb = template.memory_limit_kb
                copy.checker_type = template.checker_type
            await session.commit()
            copies += 1
    print(f"backfilled testdata for {copies} default problem copy/copies")
    return copies


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed CodeAtlas problem templates")
    parser.add_argument("--templates", action="store_true")
    parser.add_argument("--testdata", action="store_true")
    parser.add_argument("--backfill-users", action="store_true")
    parser.add_argument("--backfill-testdata", action="store_true")
    parser.add_argument("--force-defaults", action="store_true")
    parser.add_argument("--all", action="store_true")
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    run_all = args.all or not (
        args.templates or args.testdata or args.backfill_users or args.backfill_testdata
    )
    async with session_factory() as session:
        if run_all or args.templates:
            await upsert_templates(session)
            print("upserted 5 system templates")
        if run_all or args.testdata:
            await upload_testdata(session)
        if run_all or args.backfill_users:
            await backfill_users(session, force=args.force_defaults)
        if run_all or args.backfill_testdata:
            await backfill_default_testdata(session)
    settings = get_settings()
    print(f"judge bucket: {settings.judge_bucket}")


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
