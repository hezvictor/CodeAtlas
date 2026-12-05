"""Compile, run and score a single submission."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..models import Problem, ProblemFile, Submission, SubmissionCase
from ..services import problem_files
from . import status
from .checker import compare
from .config import (
    FormatConfigError,
    NormalizedCase,
    ParsedConfig,
    default_judge_config,
    effective_limits,
    parse_judge_config,
)
from .events import JudgeEvents
from .languages import Language, get_language
from .sandbox import ENV, SandboxClient, SandboxError
from .types import CaseResult, CompileResult, JudgeOutcome

logger = logging.getLogger(__name__)

_COMPILE_OUTPUT_MAX = 64 * 1024
_COMPILE_COPY_OUT_MAX = 64 * 1024 * 1024
_STDIO_MAX = 32 * 1024 * 1024
_COMPILE_TIME_NS = 10_000_000_000
_COMPILE_CLOCK_NS = 30_000_000_000
_COMPILE_MEMORY_BYTES = 512 * 1024 * 1024
_STACK_LIMIT = 256 * 1024 * 1024
_PROC_LIMIT = 32

_SANDBOX_STATUS = {
    "Accepted": status.ACCEPTED,
    "Time Limit Exceeded": status.TIME_LIMIT_EXCEEDED,
    "Memory Limit Exceeded": status.MEMORY_LIMIT_EXCEEDED,
    "Output Limit Exceeded": status.OUTPUT_LIMIT_EXCEEDED,
    "Nonzero Exit Status": status.RUNTIME_ERROR,
    "Signalled": status.RUNTIME_ERROR,
    "Dangerous Syscall": status.RUNTIME_ERROR,
    "File Error": status.RUNTIME_ERROR,
    "Internal Error": status.SYSTEM_ERROR,
}


def _clamp_text(value: str | None, limit: int = _COMPILE_OUTPUT_MAX) -> str:
    text = value or ""
    return text if len(text) <= limit else text[:limit] + "\n…（已截断）"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cache_dir(problem_id: UUID, rows: list[ProblemFile]) -> Path:
    root = Path(get_settings().judge_cache_dir) / "problems" / str(problem_id)
    signature = hashlib.sha256(
        "\n".join(f"{row.filename}:{row.sha256}" for row in sorted(rows, key=lambda x: x.filename)).encode()
    ).hexdigest()[:16]
    path = root / signature
    path.mkdir(parents=True, exist_ok=True)
    return path


async def ensure_testdata(
    session: AsyncSession, problem: Problem, rows: list[ProblemFile]
) -> dict[str, Path]:
    directory = _cache_dir(problem.id, rows)
    mapping: dict[str, Path] = {}
    for row in rows:
        target = directory / row.filename
        if not target.exists() or target.stat().st_size != row.size_bytes:
            data = await problem_files.read_file_bytes(problem, row)
            target.write_bytes(data)
        mapping[row.filename] = target
    return mapping


def sandbox_path(path: Path) -> str:
    root = Path(get_settings().judge_cache_dir).resolve()
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return str(resolved)
    return "/judge-data/" + relative.as_posix()


def _run_input_source(
    parsed: ParsedConfig, case: NormalizedCase, mapping: dict[str, Path], submission: Submission
) -> dict:
    if submission.submission_type == "run":
        return {"content": submission.input or ""}
    path = mapping.get(case.input_name)
    if path is None:
        raise FormatConfigError(f"测试数据缺失：{case.input_name}")
    return {"src": sandbox_path(path)}


async def compile_source(
    client: SandboxClient, language: Language, code: str
) -> CompileResult:
    if not language.compile_args or not language.target:
        return CompileResult(file_id=None, output="", status=status.ACCEPTED)
    result = await client.run(
        {
            "args": list(language.compile_args),
            "env": ENV,
            "files": [
                {"content": ""},
                {"name": "stdout", "max": _COMPILE_OUTPUT_MAX},
                {"name": "stderr", "max": _COMPILE_OUTPUT_MAX},
            ],
            "cpuLimit": _COMPILE_TIME_NS,
            "clockLimit": _COMPILE_CLOCK_NS,
            "memoryLimit": _COMPILE_MEMORY_BYTES,
            "stackLimit": _STACK_LIMIT,
            "procLimit": _PROC_LIMIT,
            "copyIn": {language.source_file: {"content": code}},
            "copyOutCached": [language.target],
            "copyOutMax": _COMPILE_COPY_OUT_MAX,
        }
    )
    output = (result.get("files") or {}).get("stdout", "") + (
        result.get("files") or {}
    ).get("stderr", "")
    sandbox_status = str(result.get("status"))
    if sandbox_status != "Accepted":
        if sandbox_status == "Time Limit Exceeded":
            output += "\n编译超时。"
        elif sandbox_status == "Memory Limit Exceeded":
            output += "\n编译内存超限。"
        return CompileResult(file_id=None, output=_clamp_text(output), status=status.COMPILE_ERROR)
    file_id = (result.get("fileIds") or {}).get(language.target)
    if not file_id:
        return CompileResult(
            file_id=None,
            output=_clamp_text(output + "\n未找到编译产物。"),
            status=status.COMPILE_ERROR,
        )
    return CompileResult(file_id=file_id, output=_clamp_text(output), status=status.ACCEPTED)


async def run_case(
    client: SandboxClient,
    language: Language,
    parsed: ParsedConfig,
    case: NormalizedCase,
    source: dict,
    executable_id: str | None,
    code: str,
) -> tuple[CaseResult, str | None, str | None]:
    time_limit_ms, memory_limit_kb = effective_limits(parsed, case, language.id)
    output_limit = _STDIO_MAX
    copy_in: dict = {}
    if executable_id:
        copy_in[language.target or "main"] = {"fileId": executable_id}
    else:
        copy_in[language.source_file] = {"content": code}

    if parsed.filename:
        copy_in[f"{parsed.filename}.in"] = source
        files = [{"content": ""}, {"name": "stdout", "max": output_limit}, {"name": "stderr", "max": output_limit}]
        copy_out_cached = [f"{parsed.filename}.out"]
    else:
        files = [source, {"name": "stdout", "max": output_limit}, {"name": "stderr", "max": output_limit}]
        copy_out_cached = []

    result = await client.run(
        {
            "args": list(language.run_args),
            "env": ENV,
            "files": files,
            "cpuLimit": time_limit_ms * 1_000_000,
            "clockLimit": time_limit_ms * 1_000_000 * 3,
            "memoryLimit": memory_limit_kb * 1024,
            "stackLimit": _STACK_LIMIT,
            "procLimit": _PROC_LIMIT,
            "copyIn": copy_in,
            "copyOutCached": copy_out_cached,
            "copyOutMax": output_limit,
        }
    )
    sandbox_status = str(result.get("status"))
    mapped = _SANDBOX_STATUS.get(sandbox_status, status.SYSTEM_ERROR)
    time_ms = max(0, int(result.get("time", 0) // 1_000_000))
    memory_kb = max(0, int(result.get("memory", 0) // 1024))
    stdout = ""
    stderr = (result.get("files") or {}).get("stderr", "") or result.get("error", "") or ""

    if mapped != status.ACCEPTED:
        if mapped == status.RUNTIME_ERROR and sandbox_status == "File Error":
            stderr = "运行文件缺失（可能是 filename 配置的输出文件未生成）。" + str(stderr)
        return (
            CaseResult(
                case_no=case.case_no,
                subtask_id=case.subtask_id,
                status=mapped,
                score=0,
                time_ms=time_ms,
                memory_kb=memory_kb,
                message=_clamp_text(str(stderr), 2000),
            ),
            None,
            _clamp_text(str(stderr), 2000),
        )

    if parsed.filename:
        file_id = (result.get("fileIds") or {}).get(f"{parsed.filename}.out")
        if not file_id:
            return (
                CaseResult(
                    case_no=case.case_no,
                    subtask_id=case.subtask_id,
                    status=status.RUNTIME_ERROR,
                    score=0,
                    time_ms=time_ms,
                    memory_kb=memory_kb,
                    message="输出文件不存在。",
                ),
                None,
                "输出文件不存在。",
            )
        raw = await client.fetch_file(file_id)
        await client.delete_file(file_id)
        stdout = raw.decode("utf-8", errors="replace")
    else:
        stdout = (result.get("files") or {}).get("stdout", "") or ""

    if mapped == status.ACCEPTED and time_ms > time_limit_ms:
        mapped = status.TIME_LIMIT_EXCEEDED
        stderr = f"运行耗时 {time_ms}ms 超过限制 {time_limit_ms}ms。"
    elif mapped == status.ACCEPTED and memory_kb > memory_limit_kb:
        mapped = status.MEMORY_LIMIT_EXCEEDED
        stderr = f"运行内存 {memory_kb}KB 超过限制 {memory_limit_kb}KB。"

    if mapped != status.ACCEPTED:
        return (
            CaseResult(
                case_no=case.case_no,
                subtask_id=case.subtask_id,
                status=mapped,
                score=0,
                time_ms=time_ms,
                memory_kb=memory_kb,
                message=_clamp_text(stderr, 2000),
            ),
            stdout,
            _clamp_text(stderr, 2000),
        )

    return (
        CaseResult(
            case_no=case.case_no,
            subtask_id=case.subtask_id,
            status=status.ACCEPTED,
            score=case.score,
            time_ms=time_ms,
            memory_kb=memory_kb,
            message="",
        ),
        stdout,
        _clamp_text(stderr, 2000),
    )


def _aggregate_subtasks(parsed: ParsedConfig, case_results: list[CaseResult]) -> int:
    by_no = {case.case_no: case for case in case_results}
    achieved: dict[int, int] = {}
    for subtask in parsed.subtasks:
        cases = [by_no.get(no) for no in subtask.case_numbers]
        scores = [case.score if case else 0 for case in cases]
        if subtask.aggregate == "max":
            value = max(scores) if scores else 0
        elif subtask.aggregate == "sum":
            value = sum(scores)
        else:
            value = min(scores) if scores else 0
        dependencies_ok = all(
            achieved.get(index, 0) >= parsed.subtasks[index].score
            for index in subtask.depends_on
            if index < len(parsed.subtasks)
        )
        achieved[subtask.index] = value if dependencies_ok else 0
    return sum(achieved.values())


async def judge_submission(
    session: AsyncSession,
    submission: Submission,
    problem: Problem,
    client: SandboxClient,
    events: JudgeEvents,
) -> JudgeOutcome:
    language = get_language(submission.language)
    if language is None:
        outcome = JudgeOutcome(
            status=status.SYSTEM_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            message="不支持的语言。",
        )
        await _finish(session, submission, outcome, events)
        return outcome

    rows = list(
        (
            await session.scalars(
                select(ProblemFile).where(
                    ProblemFile.problem_id == problem.id,
                    ProblemFile.kind == problem_files.TESTDATA,
                )
            )
        ).all()
    )
    names = {row.filename for row in rows}
    try:
        parsed = parse_judge_config(
            problem.judge_config or default_judge_config(problem.time_limit_ms, problem.memory_limit_kb),
            names,
            default_time_ms=problem.time_limit_ms,
            default_memory_kb=problem.memory_limit_kb,
            max_cases=get_settings().judge_testcases_max,
            total_time_limit_seconds=get_settings().judge_total_time_limit_seconds,
            allow_empty=submission.submission_type == "run",
        )
    except FormatConfigError as error:
        outcome = JudgeOutcome(
            status=status.FORMAT_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            message=error.message,
        )
        await _finish(session, submission, outcome, events)
        return outcome

    if submission.submission_type != "run" and submission.language not in parsed.languages:
        outcome = JudgeOutcome(
            status=status.FORMAT_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            message=f"该题不支持语言 {submission.language}。",
        )
        await _finish(session, submission, outcome, events)
        return outcome

    mapping = await ensure_testdata(session, problem, rows) if rows else {}
    compile_result = CompileResult(file_id=None, output="", status=status.ACCEPTED)
    submitted = False
    try:
        compile_result = await compile_source(client, language, submission.code)
        submission.status = status.COMPILING if compile_result.status == status.ACCEPTED else status.COMPILE_ERROR
        await session.commit()
        await events.publish(submission.id, "status", {"status": submission.status})
        if compile_result.status != status.ACCEPTED:
            outcome = JudgeOutcome(
                status=status.COMPILE_ERROR,
                score=0,
                time_ms=0,
                memory_kb=0,
                compile_output=compile_result.output,
                message="编译失败。",
            )
            await _finish(session, submission, outcome, events)
            return outcome

        if submission.submission_type == "run":
            run_case_obj = NormalizedCase(
                case_no=1,
                input_name="",
                output_name="",
                time_limit_ms=problem.time_limit_ms,
                memory_limit_kb=problem.memory_limit_kb,
                score=100,
            )
            cases = [run_case_obj]
        else:
            cases = parsed.cases

        submitted = True
        case_results: list[CaseResult] = []
        total_time = 0
        total_memory = 0
        stdout = None
        stderr = None
        for case in cases:
            source = _run_input_source(parsed, case, mapping, submission)
            case_result, case_stdout, case_stderr = await run_case(
                client,
                language,
                parsed,
                case,
                source,
                compile_result.file_id,
                submission.code,
            )
            if submission.submission_type == "run":
                case_result.score = 100 if case_result.status == status.ACCEPTED else 0
                stdout = case_stdout
                stderr = case_stderr
            elif case_result.status == status.ACCEPTED:
                expected_path = mapping.get(case.output_name)
                if expected_path is None:
                    case_result.status = status.FORMAT_ERROR
                    case_result.message = f"测试数据缺失：{case.output_name}"
                    case_result.score = 0
                else:
                    expected = expected_path.read_bytes()
                    actual = (case_stdout or "").encode("utf-8")
                    ok, diff = compare(
                        expected, actual, strict=parsed.checker_type == "strict"
                    )
                    if not ok:
                        case_result.status = status.WRONG_ANSWER
                        case_result.score = 0
                        case_result.message = diff
                    case_result.input_hash = _sha256(source.get("content", "").encode() if source.get("content") is not None else b"")
                    case_result.output_hash = _sha256(actual)

            case_results.append(case_result)
            total_time = max(total_time, case_result.time_ms)
            total_memory = max(total_memory, case_result.memory_kb)
            await _save_case(session, submission, case_result)
            submission.status = status.JUDGING
            submission.score = sum(item.score for item in case_results)
            submission.time_ms = total_time
            submission.memory_kb = total_memory
            await session.commit()
            await events.publish(
                submission.id,
                "case",
                {
                    "case_no": case_result.case_no,
                    "subtask_id": case_result.subtask_id,
                    "status": case_result.status,
                    "score": case_result.score,
                    "time_ms": case_result.time_ms,
                    "memory_kb": case_result.memory_kb,
                    "message": case_result.message,
                },
            )

        if parsed.subtasks and submission.submission_type != "run":
            final_score = _aggregate_subtasks(parsed, case_results)
        else:
            final_score = sum(item.score for item in case_results)
        final_status = status.worst([item.status for item in case_results])
        outcome = JudgeOutcome(
            status=final_status,
            score=final_score,
            time_ms=total_time,
            memory_kb=total_memory,
            compile_output=compile_result.output or None,
            stdout=stdout,
            stderr=stderr,
            message="" if final_status == status.ACCEPTED else _first_message(case_results),
            cases=case_results,
        )
        await _finish(session, submission, outcome, events)
        return outcome
    except SandboxError as error:
        outcome = JudgeOutcome(
            status=status.SYSTEM_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            compile_output=compile_result.output or None,
            message=f"评测机不可用：{error}",
        )
        await _finish(session, submission, outcome, events)
        return outcome
    except FormatConfigError as error:
        outcome = JudgeOutcome(
            status=status.FORMAT_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            compile_output=compile_result.output or None,
            message=error.message,
        )
        await _finish(session, submission, outcome, events)
        return outcome
    except Exception:
        logger.exception("judge failed", extra={"submission_id": str(submission.id)})
        outcome = JudgeOutcome(
            status=status.SYSTEM_ERROR,
            score=0,
            time_ms=0,
            memory_kb=0,
            compile_output=compile_result.output or None,
            message="评测过程中发生内部错误。",
        )
        await _finish(session, submission, outcome, events)
        return outcome
    finally:
        if compile_result.file_id:
            await client.delete_file(compile_result.file_id)
        if not submitted and submission.status not in status.TERMINAL:
            await session.rollback()


def _first_message(cases: list[CaseResult]) -> str:
    for case in cases:
        if case.status != status.ACCEPTED and case.message:
            return case.message
    return ""


async def _save_case(session: AsyncSession, submission: Submission, result: CaseResult) -> None:
    row = await session.scalar(
        select(SubmissionCase).where(
            SubmissionCase.submission_id == submission.id,
            SubmissionCase.case_no == result.case_no,
        )
    )
    if row is None:
        row = SubmissionCase(
            submission_id=submission.id,
            case_no=result.case_no,
            subtask_id=result.subtask_id,
            status=result.status,
            score=result.score,
            time_ms=result.time_ms,
            memory_kb=result.memory_kb,
            message=result.message or None,
            input_hash=result.input_hash,
            output_hash=result.output_hash,
        )
        session.add(row)
    else:
        row.status = result.status
        row.score = result.score
        row.time_ms = result.time_ms
        row.memory_kb = result.memory_kb
        row.message = result.message or None
        row.input_hash = result.input_hash
        row.output_hash = result.output_hash
    await session.flush()


async def _finish(
    session: AsyncSession, submission: Submission, outcome: JudgeOutcome, events: JudgeEvents
) -> None:
    submission.status = outcome.status
    submission.score = outcome.score
    submission.time_ms = outcome.time_ms
    submission.memory_kb = outcome.memory_kb
    submission.compile_output = outcome.compile_output
    submission.stdout = outcome.stdout
    submission.stderr = outcome.stderr
    submission.message = outcome.message
    submission.locked_at = None
    from datetime import UTC, datetime

    submission.judged_at = datetime.now(UTC)
    await session.commit()
    await events.publish(
        submission.id,
        "done",
        {
            "status": outcome.status,
            "score": outcome.score,
            "time_ms": outcome.time_ms,
            "memory_kb": outcome.memory_kb,
            "message": outcome.message,
        },
    )
