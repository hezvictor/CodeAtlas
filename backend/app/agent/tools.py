"""Internal problem-bank tools exposed to the chat agent.

The tools call the same service layer as the HTTP API, always scoped to the
owning run's ``user_id``. They never trust an owner id supplied by the model.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import session_factory
from ..judge import status as judge_status
from ..judge.config import FormatConfigError
from ..models import Problem, Submission, SubmissionCase, ToolAction, ToolInvocation
from ..schemas import ProblemCreate, ProblemUpdate
from ..services import problem_files
from ..services import problems as problem_service
from ..services.problems import (
    TESTDATA_INVALID,
    TESTDATA_MISSING,
    TESTDATA_UNVERIFIED,
    TESTDATA_VERIFIED,
    TESTDATA_VERIFYING,
    get_owned_problem,
    set_testdata_status,
)
from ..services.tool_actions import pending_for_run

WRITE_TOOLS = {"create_problem", "update_problem", "add_test_cases", "validate_problem",
               "delete_problem", "verify_problem"}


class SearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(default=None, max_length=200)
    difficulty: str | None = Field(default=None, max_length=30)
    tag: str | None = Field(default=None, max_length=50)
    status: Literal["solved", "attempted", "unsolved"] | None = None
    page: int = Field(default=1, ge=1, le=100)
    page_size: int = Field(default=10, ge=1, le=20)


class GetProblemArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdateProblemArguments(ProblemUpdate):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def has_patch(self):
        if not (set(self.model_fields_set) - {"problem_id"}):
            raise ValueError("at least one field to update is required")
        return self


class TestCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = ""
    output: str = ""
    name: str | None = Field(default=None, max_length=100)


class AddTestCasesArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)
    cases: list[TestCase] = Field(min_length=1, max_length=20)
    overwrite: bool = False


class ValidateProblemArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)


class DeleteProblemArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=500)


class VerifyProblemArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem_id: str = Field(min_length=1, max_length=64)
    language: Literal["cpp17", "python3"]
    code: str = Field(min_length=1, max_length=65536)


TOOL_ARGUMENTS: dict[str, type[BaseModel]] = {
    "search_problems": SearchArguments,
    "get_problem": GetProblemArguments,
    "get_problem_facets": NoArguments,
    "create_problem": ProblemCreate,
    "update_problem": UpdateProblemArguments,
    "add_test_cases": AddTestCasesArguments,
    "validate_problem": ValidateProblemArguments,
    "delete_problem": DeleteProblemArguments,
    "verify_problem": VerifyProblemArguments,
}

TOOL_TITLES = {
    "search_problems": "搜索题库",
    "get_problem": "读取题目",
    "get_problem_facets": "读取题库分类",
    "create_problem": "创建题目",
    "update_problem": "修改题目",
    "add_test_cases": "写入测试数据",
    "validate_problem": "校验题目完整性",
    "delete_problem": "准备删除题目",
    "verify_problem": "参考解逐点校验",
}

TOOL_DESCRIPTIONS = {
    "search_problems": "Search the current user's own problem bank before creating or updating a problem.",
    "get_problem": "Read one owned problem, including statement, examples and testdata summary.",
    "get_problem_facets": "List the difficulties and tags already used in the user's problem bank.",
    "create_problem": "Create a new problem in the current user's bank. Use only when the user explicitly asks to add a problem.",
    "update_problem": "Update fields of an owned problem. Use only when the user explicitly asks to change it.",
    "add_test_cases": "Append or overwrite .in/.out test cases for an owned problem.",
    "validate_problem": "Run deterministic checks on an owned problem (fields, testdata pairing, config parsing).",
    "delete_problem": "Create a delete confirmation. Never deletes immediately; the user must confirm in the UI.",
    "verify_problem": "Compile and run a reference solution against every test case. Sets testdata_status to verified or invalid.",
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": TOOL_DESCRIPTIONS[name],
            "parameters": TOOL_ARGUMENTS[name].model_json_schema(),
        },
    }
    for name in TOOL_ARGUMENTS
]


def _clip(value: str | None, limit: int = 12_000) -> str:
    value = value or ""
    return value if len(value) <= limit else value[:limit] + "\n…（已截断）"


def _jsonable(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _summary(tool: str, status: str, **extra) -> dict:
    return {"tool": tool, "title": TOOL_TITLES.get(tool, tool), "status": status, **extra}


def _args_summary(name: str, payload: dict) -> dict:
    keys = ("problem_id", "problem", "title", "query", "difficulty", "tag", "count", "language")
    summary = {key: payload[key] for key in keys if payload.get(key) is not None}
    if name == "add_test_cases":
        summary["count"] = len(payload.get("cases") or [])
    return summary


def _arguments_hash(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def _testdata_hash(rows) -> str:
    return hashlib.sha256(
        "\n".join(f"{row.filename}:{row.sha256}" for row in sorted(rows, key=lambda item: item.filename)).encode()
    ).hexdigest()


def verification_outcome(submission_status: int, cases: list, compile_output: str | None) -> tuple[str, str | None]:
    """Map a finished verify submission to (testdata_status, error)."""
    if submission_status == judge_status.ACCEPTED and cases:
        return TESTDATA_VERIFIED, None
    if submission_status == judge_status.ACCEPTED:
        return TESTDATA_INVALID, "评测没有返回测试点结果，无法确认测试数据可用"
    first_bad = next((case for case in cases if case.status != judge_status.ACCEPTED), None)
    reason = judge_status.TEXT.get(submission_status, "校验失败")
    if first_bad is not None:
        detail = judge_status.TEXT.get(first_bad.status, first_bad.message or "")
        reason += f"；第 {first_bad.case_no} 个测试点：{detail}"
    if compile_output:
        reason += "；" + _clip(compile_output, 500)
    return TESTDATA_INVALID, reason


def _problem_compact(problem: Problem) -> dict:
    return {
        "id": str(problem.id),
        "display_id": problem.display_id,
        "title": problem.title,
        "difficulty": problem.difficulty,
        "tags": list(problem.tags or []),
        "testdata_status": problem.testdata_status or "unknown",
    }


async def _problem_detail(session, problem: Problem) -> dict:
    detail = await problem_service.problem_detail(session, problem)
    data = detail.model_dump(mode="json")
    for key in ("statement", "input_description", "output_description", "constraints"):
        data[key] = _clip(data.get(key), 12_000)
    return data


async def _search(session, user_id: UUID, args: SearchArguments) -> dict:
    page = await problem_service.search_problems(
        session, user_id, args.query, args.difficulty, args.tag, args.status,
        args.page, args.page_size,
    )
    return {
        "status": "ok",
        "items": [item.model_dump(mode="json") for item in page.items],
        "total": page.total,
        "page": page.page,
        "page_size": page.page_size,
    }


async def _get(session, user_id: UUID, args: GetProblemArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, user_id)
    return {"status": "ok", "problem": await _problem_detail(session, problem)}


async def _facets(session, user_id: UUID, _args: NoArguments) -> dict:
    facets = await problem_service.problem_facets(session, user_id)
    return {"status": "ok", "difficulties": facets.difficulties, "tags": facets.tags}


async def _create(session, user_id: UUID, args: ProblemCreate) -> dict:
    problem = await problem_service.create_problem(session, user_id, args)
    problem.testdata_status = TESTDATA_MISSING
    await session.commit()
    await session.refresh(problem)
    return {
        "status": "ok",
        "problem": _problem_compact(problem),
        "next_step": "No testdata yet. If the user asked for a runnable problem, call add_test_cases and verify_problem.",
    }


async def _update(session, user_id: UUID, args: UpdateProblemArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, user_id)
    patch = args.model_dump(exclude_unset=True, exclude={"problem_id"})
    old = {}
    for field in patch:
        value = getattr(problem, field, None)
        old[field] = value
    before_detail = await _problem_detail(session, problem)
    await problem_service.update_problem(session, problem, ProblemUpdate(**patch))
    await session.commit()
    await session.refresh(problem)
    after = await _problem_detail(session, problem)
    diff = {}
    for field in patch:
        new_value = after.get(field)
        if old.get(field) != new_value:
            diff[field] = {"old": _clip(str(old.get(field)), 500), "new": _clip(str(new_value), 500)}
    return {
        "status": "ok",
        "problem": _problem_compact(problem),
        "changed": sorted(diff),
        "diff": diff,
        "before": {"title": before_detail.get("title")},
    }


def _case_bases(
    cases: list[TestCase], existing: set[str], *, overwrite: bool = False
) -> list[tuple[str, TestCase]] | None:
    """Assign judge-recognised numeric names (1.in/1.out, ...).

    ``config.yaml`` only recognises ``1.in``/``a1.in``/``input1.txt`` style
    names, so descriptive names supplied by the model are intentionally ignored.
    """
    bases: list[tuple[str, TestCase]] = []
    index = 1
    for case in cases:
        while not overwrite and (f"{index}.in" in existing or f"{index}.out" in existing):
            index += 1
        base = str(index)
        index += 1
        bases.append((base, case))
    return bases


async def _add_cases(session, user_id: UUID, args: AddTestCasesArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, user_id)
    rows = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
    existing = {row.filename for row in rows}
    bases = _case_bases(args.cases, existing, overwrite=args.overwrite)
    if bases is None:
        return {"status": "invalid_parameters", "error": "DUPLICATE_OR_INVALID_CASE_NAME"}
    if not args.overwrite:
        collisions = [
            f"{base}.{suffix}"
            for base, _case in bases
            for suffix in ("in", "out")
            if f"{base}.{suffix}" in existing
        ]
        if collisions:
            return {
                "status": "invalid_parameters",
                "error": "CASE_EXISTS",
                "hint": f"这些测试文件已存在：{', '.join(collisions[:8])}。换名字，或传 overwrite=true。",
            }
    written: list[str] = []
    for base, case in bases:
        for suffix, content in (("in", case.input), ("out", case.output)):
            filename = f"{base}.{suffix}"
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, filename,
                (content or "").encode("utf-8"), overwrite=args.overwrite,
            )
            written.append(filename)
    set_testdata_status(problem, TESTDATA_UNVERIFIED)
    await session.commit()
    return {
        "status": "ok",
        "problem_id": str(problem.id),
        "display_id": problem.display_id,
        "files": written,
        "testdata_status": problem.testdata_status,
        "next_step": "Call validate_problem, then verify_problem with a reference solution.",
    }


async def _validate(session, user_id: UUID, args: ValidateProblemArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, user_id)
    rows = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
    names = {row.filename for row in rows}
    issues: list[str] = []
    in_names = sorted(name for name in names if name.endswith(".in"))
    out_names = sorted(name for name in names if name.endswith(".out"))
    for name in in_names:
        if f"{name[:-3]}.out" not in names:
            issues.append(f"{name} 缺少同名 .out")
    for name in out_names:
        if f"{name[:-4]}.in" not in names:
            issues.append(f"{name} 缺少同名 .in")
    if not in_names:
        issues.append("没有测试数据（至少需要一个 .in/.out 对）")
    parsed = None
    try:
        parsed = await problem_files.load_config(session, problem, allow_empty=True)
    except FormatConfigError as error:
        issues.append(f"config.yaml 无法解析：{error.message}")
    if not problem.examples:
        issues.append("没有题目样例")
    if not problem.supported_languages:
        issues.append("没有配置支持语言")

    if not in_names:
        next_status = TESTDATA_MISSING
    elif issues:
        next_status = TESTDATA_INVALID
    elif problem.testdata_status in (TESTDATA_MISSING, TESTDATA_INVALID, None):
        next_status = TESTDATA_UNVERIFIED
    else:
        next_status = problem.testdata_status
    if next_status != problem.testdata_status or issues:
        set_testdata_status(problem, next_status, error="；".join(issues) if issues else None)
        await session.commit()
    return {
        "status": "ok" if not issues else "invalid",
        "problem_id": str(problem.id),
        "testdata_status": next_status,
        "cases": len(parsed.cases) if parsed is not None else len(in_names),
        "issues": issues,
    }


async def _prepare_delete(session, runtime, args: DeleteProblemArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, runtime.user_id)
    for action in await pending_for_run(session, runtime.run_id, "delete_problem"):
        payload = action.payload or {}
        if str(payload.get("problem_id")) == str(problem.id):
            return {
                "status": "confirmation_required",
                "action_id": str(action.id),
                "problem": _problem_compact(problem),
                "message": "删除确认已经生成，等待用户在界面上点击确认。",
            }
    action = ToolAction(
        run_id=runtime.run_id,
        message_id=runtime.message_id,
        user_id=runtime.user_id,
        action="delete_problem",
        payload={"problem_id": str(problem.id), "display_id": problem.display_id, "title": problem.title},
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    session.add(action)
    await session.commit()
    await session.refresh(action)
    return {
        "status": "confirmation_required",
        "action_id": str(action.id),
        "problem": _problem_compact(problem),
        "message": "已生成删除确认，等待用户在界面上点击确认。",
    }


async def _verify(session, runtime, args: VerifyProblemArguments) -> dict:
    problem = await get_owned_problem(session, args.problem_id, runtime.user_id)
    if args.language not in (problem.supported_languages or []):
        return {"status": "invalid_parameters", "error": "UNSUPPORTED_LANGUAGE"}
    rows = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
    if not rows:
        set_testdata_status(problem, TESTDATA_MISSING, error="没有测试数据，无法校验")
        await session.commit()
        return {"status": "missing", "problem_id": str(problem.id), "message": "没有测试数据，无法校验"}
    testdata_hash = _testdata_hash(rows)
    set_testdata_status(problem, TESTDATA_VERIFYING)
    await session.commit()
    try:
        submission = Submission(
            problem_id=problem.id,
            user_id=runtime.user_id,
            language=args.language,
            code=args.code,
            status=judge_status.WAITING,
            submission_type="verify",
        )
        session.add(submission)
        await session.commit()
        await session.refresh(submission)
        submission_id = submission.id
    except Exception:
        set_testdata_status(problem, TESTDATA_UNVERIFIED, error="校验任务创建失败，请稍后重试。")
        await session.commit()
        return {
            "status": "unverified",
            "problem_id": str(problem.id),
            "message": "校验任务创建失败，测试数据保持未校验。",
        }

    deadline = time.monotonic() + max(1, int(runtime.verify_timeout))
    current = None
    cases: list[SubmissionCase] = []
    try:
        while time.monotonic() < deadline:
            async with session_factory() as poll:
                current = await poll.get(Submission, submission_id)
                if current is not None and judge_status.is_terminal(current.status):
                    cases = list(
                        (
                            await poll.scalars(
                                select(SubmissionCase)
                                .where(SubmissionCase.submission_id == submission_id)
                                .order_by(SubmissionCase.case_no.asc())
                            )
                        ).all()
                    )
                    break
            await asyncio.sleep(0.5)
    except Exception:
        set_testdata_status(problem, TESTDATA_UNVERIFIED, error="读取校验结果失败，请稍后重试。")
        await session.commit()
        return {
            "status": "unverified",
            "problem_id": str(problem.id),
            "submission_id": str(submission_id),
            "message": "读取校验结果失败，测试数据保持未校验。",
        }

    if current is None or not judge_status.is_terminal(current.status):
        set_testdata_status(
            problem, TESTDATA_UNVERIFIED,
            error="参考解校验超时：judge-worker 可能未运行或队列繁忙，请稍后重试。",
        )
        await session.commit()
        return {
            "status": "unverified",
            "problem_id": str(problem.id),
            "submission_id": str(submission_id),
            "message": "校验超时，测试数据保持未校验。",
        }

    fresh_rows = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
    if _testdata_hash(fresh_rows) != testdata_hash:
        set_testdata_status(problem, TESTDATA_UNVERIFIED, error="测试数据在校验期间被修改，请重新校验。")
        await session.commit()
        return {
            "status": "unverified",
            "problem_id": str(problem.id),
            "submission_id": str(submission_id),
            "message": "测试数据在校验期间被修改，结果已丢弃。",
        }

    outcome, reason = verification_outcome(current.status, cases, current.compile_output)
    if outcome == TESTDATA_VERIFIED:
        set_testdata_status(problem, TESTDATA_VERIFIED, method="reference_solution")
        await session.commit()
        return {
            "status": "verified",
            "problem_id": str(problem.id),
            "display_id": problem.display_id,
            "submission_id": str(submission_id),
            "cases": len(cases),
            "message": "参考解通过全部测试点，测试数据已标记为已校验。",
        }

    set_testdata_status(problem, TESTDATA_INVALID, error=reason)
    await session.commit()
    return {
        "status": "invalid",
        "problem_id": str(problem.id),
        "display_id": problem.display_id,
        "submission_id": str(submission_id),
        "cases": len(cases),
        "error": reason,
        "message": "参考解未通过全部测试点，测试数据已标记为校验失败。",
    }


async def _dispatch(name: str, args: BaseModel, runtime, context: dict) -> dict:
    if name == "search_problems":
        async with session_factory() as session:
            return await _search(session, runtime.user_id, args)
    if name == "get_problem":
        async with session_factory() as session:
            return await _get(session, runtime.user_id, args)
    if name == "get_problem_facets":
        async with session_factory() as session:
            return await _facets(session, runtime.user_id, args)
    if name == "create_problem":
        async with session_factory() as session:
            return await _create(session, runtime.user_id, args)
    if name == "update_problem":
        async with session_factory() as session:
            return await _update(session, runtime.user_id, args)
    if name == "add_test_cases":
        async with session_factory() as session:
            return await _add_cases(session, runtime.user_id, args)
    if name == "validate_problem":
        async with session_factory() as session:
            return await _validate(session, runtime.user_id, args)
    if name == "delete_problem":
        async with session_factory() as session:
            return await _prepare_delete(session, runtime, args)
    if name == "verify_problem":
        async with session_factory() as session:
            return await _verify(session, runtime, args)
    return {"status": "error", "error": "UNKNOWN_TOOL"}


async def _begin_invocation(runtime, call_id: str, name: str, payload: dict) -> tuple[UUID | None, dict | None]:
    if runtime.run_id is None or runtime.message_id is None or runtime.user_id is None:
        return None, None
    async with session_factory() as session:
        existing = await session.scalar(
            select(ToolInvocation).where(
                ToolInvocation.run_id == runtime.run_id,
                ToolInvocation.tool_call_id == call_id,
            )
        )
        if existing is not None:
            if existing.status == "running":
                return existing.id, {"status": "unavailable", "error": "TOOL_IN_PROGRESS"}
            return existing.id, existing.result or {"status": "ok", "cached": True}
        row = ToolInvocation(
            run_id=runtime.run_id,
            message_id=runtime.message_id,
            user_id=runtime.user_id,
            tool_call_id=call_id,
            tool_name=name,
            arguments_hash=_arguments_hash(payload),
            arguments_summary=_args_summary(name, payload),
            status="running",
        )
        session.add(row)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = await session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.run_id == runtime.run_id,
                    ToolInvocation.tool_call_id == call_id,
                )
            )
            if existing is not None:
                return existing.id, existing.result or {"status": "ok", "cached": True}
            return None, None
        await session.refresh(row)
        return row.id, None


async def _finish_invocation(invocation_id: UUID | None, summary: dict, failed: bool) -> None:
    if invocation_id is None:
        return
    async with session_factory() as session:
        row = await session.get(ToolInvocation, invocation_id)
        if row is None:
            return
        row.status = "failed" if failed else ("confirmation_required" if summary.get("status") == "confirmation_required" else "completed")
        row.result = _jsonable(summary)
        row.finished_at = datetime.now(UTC)
        await session.commit()


async def execute_tool(runtime, call: dict, context: dict) -> dict:
    if not isinstance(call, dict) or call.get("type") != "function":
        return {"status": "invalid_parameters", "error": "INVALID_TOOL_CALL"}
    function = call.get("function") or {}
    name = function.get("name")
    call_id = call.get("id")
    if not isinstance(name, str) or name not in TOOL_ARGUMENTS or not isinstance(call_id, str):
        return {"status": "invalid_parameters", "error": "UNKNOWN_TOOL"}
    raw_arguments = function.get("arguments")
    try:
        payload = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
        if not isinstance(payload, dict):
            raise ValueError("arguments must be an object")
        args = TOOL_ARGUMENTS[name].model_validate(payload)
    except (ValueError, TypeError, ValidationError) as error:
        return {
            "status": "invalid_parameters",
            "error": "INVALID_ARGUMENTS",
            "hint": str(error)[:500],
        }

    invocation_id: UUID | None = None
    if name in WRITE_TOOLS:
        invocation_id, cached = await _begin_invocation(runtime, call_id, name, payload)
        if cached is not None:
            return {"status": cached.get("status", "ok"), "cached": True, "summary": cached}

    await runtime.emit("tool.started", {
        "step_id": call_id, "tool": name, "title": TOOL_TITLES.get(name, name),
    })
    timeout = runtime.verify_timeout + 10 if name == "verify_problem" else runtime.tool_timeout
    try:
        async with asyncio.timeout(max(1, timeout)):
            result = await _dispatch(name, args, runtime, context)
    except TimeoutError:
        result = {"status": "timeout", "error": "TOOL_TIMEOUT", "hint": "工具执行超时，请稍后重试。"}
    except Exception as error:
        result = {"status": "unavailable", "error": "TOOL_FAILED", "hint": str(error)[:300]}

    summary = _summary(
        name,
        result.get("status", "ok"),
        **{
            key: result[key]
            for key in ("problem_id", "display_id", "title", "action_id", "submission_id",
                        "testdata_status", "changed", "diff", "files", "cases", "issues",
                        "error", "message")
            if key in result
        },
    )
    if "problem" in result and isinstance(result["problem"], dict):
        summary.setdefault("problem_id", result["problem"].get("id"))
        summary.setdefault("display_id", result["problem"].get("display_id"))
        summary.setdefault("title", result["problem"].get("title"))
    result["summary"] = summary
    failed = result.get("status") in {"timeout", "unavailable", "error"}
    await _finish_invocation(invocation_id, summary, failed)
    await runtime.emit("tool.completed", {
        "step_id": call_id, "tool": name, "title": TOOL_TITLES.get(name, name),
        "status": result.get("status", "ok"), "summary": summary,
    })
    return result
