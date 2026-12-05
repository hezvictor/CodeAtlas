"""Parse and normalize Hydro-style ``config.yaml`` files.

Only the subset needed by the first release is implemented:

* ``type: default``
* global ``time`` / ``memory``
* ``filename`` (file IO)
* ``checker_type: default|strict``
* ``cases`` and ``subtasks`` (``min|max|sum`` and simple ``if`` dependencies)
* ``langs`` / ``time_limit_rate`` / ``memory_limit_rate``
* automatic testcase discovery from ``1.in`` / ``1.out`` style names

SPJ (``checker``/``interactor``), interactive and objective problems are
explicitly rejected with a format error.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import yaml

CPP = "cpp17"
PYTHON = "python3"
SUPPORTED_LANGUAGES = (CPP, PYTHON)

_LANGUAGE_ALIASES = {
    "cpp17": CPP,
    "cpp": CPP,
    "c++": CPP,
    "cc": CPP,
    "cc.cc17": CPP,
    "cc.cc17o2": CPP,
    "cc.cc17o2.exe": CPP,
    "g++": CPP,
    "python3": PYTHON,
    "python": PYTHON,
    "py3": PYTHON,
    "py": PYTHON,
    "py.py3": PYTHON,
    "pypy3": PYTHON,
}

_TIME_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s)\s*$", re.IGNORECASE)
_MEMORY_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(kb|k|mb|m|gb|g)\s*$", re.IGNORECASE)
_IN_RE = re.compile(r"^([A-Za-z]*)(\d+)\.in$")
_INPUT_TXT_RE = re.compile(r"^input(\d+)\.txt$")
_SAFE_FILENAME_RE = re.compile(r"^[^/\\\x00-\x1f]+$")


class FormatConfigError(ValueError):
    """A problem's judge configuration or testdata layout is invalid."""

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        line: int | None = None,
        column: int | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.field = field
        self.line = line
        self.column = column

    def as_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "field": self.field,
            "line": self.line,
            "column": self.column,
        }


@dataclass(frozen=True)
class NormalizedCase:
    case_no: int
    input_name: str
    output_name: str
    time_limit_ms: int
    memory_limit_kb: int
    score: int
    subtask_id: int | None = None


@dataclass
class NormalizedSubtask:
    index: int
    score: int
    aggregate: str
    time_limit_ms: int
    memory_limit_kb: int
    depends_on: list[int] = field(default_factory=list)
    case_numbers: list[int] = field(default_factory=list)


@dataclass
class ParsedConfig:
    type: str
    time_limit_ms: int
    memory_limit_kb: int
    filename: str | None
    checker_type: str
    cases: list[NormalizedCase]
    subtasks: list[NormalizedSubtask]
    languages: list[str]
    time_rates: dict[str, float] = field(default_factory=dict)
    memory_rates: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    total_score: int = 100

    def case_by_no(self, case_no: int) -> NormalizedCase | None:
        for case in self.cases:
            if case.case_no == case_no:
                return case
        return None


def normalize_language_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return _LANGUAGE_ALIASES.get(value.strip().lower())


def parse_time_ms(value: Any, *, default: int = 1000) -> int:
    """Parse ``1s`` / ``500ms`` / bare-number-as-ms into milliseconds."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise FormatConfigError("time must be a number or a duration string", field="time")
    if isinstance(value, (int, float)):
        result = int(value)
    elif isinstance(value, str):
        match = _TIME_RE.match(value)
        if not match:
            raise FormatConfigError(
                f"unsupported time value: {value!r} (use e.g. 1s or 500ms)",
                field="time",
            )
        amount = float(match.group(1))
        unit = match.group(2).lower()
        result = int(amount * 1000) if unit == "s" else int(amount)
    else:
        raise FormatConfigError("time must be a number or a duration string", field="time")
    if result < 1:
        raise FormatConfigError("time must be positive", field="time")
    if result > 60_000:
        raise FormatConfigError("time must not exceed 60s", field="time")
    return result


def parse_memory_kb(value: Any, *, default: int = 262144) -> int:
    """Parse ``256m`` / ``512mb`` / ``64k`` / bare-number-as-MB into kilobytes."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise FormatConfigError("memory must be a number or a size string", field="memory")
    if isinstance(value, (int, float)):
        result = int(value * 1024)
    elif isinstance(value, str):
        match = _MEMORY_RE.match(value)
        if not match:
            raise FormatConfigError(
                f"unsupported memory value: {value!r} (use e.g. 256m or 512mb)",
                field="memory",
            )
        amount = float(match.group(1))
        unit = match.group(2).lower()
        factors = {"k": 1, "kb": 1, "m": 1024, "mb": 1024, "g": 1024 * 1024, "gb": 1024 * 1024}
        result = int(amount * factors[unit])
    else:
        raise FormatConfigError("memory must be a number or a size string", field="memory")
    if result < 1024:
        raise FormatConfigError("memory must be at least 1MB", field="memory")
    if result > 524288:
        raise FormatConfigError("memory must not exceed 512MB", field="memory")
    return result


def _safe_name(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FormatConfigError(f"{field_name} must be a non-empty filename", field=field_name)
    name = value.strip()
    if not _SAFE_FILENAME_RE.match(name) or name in {".", ".."}:
        raise FormatConfigError(f"unsafe {field_name}: {name}", field=field_name)
    return name


def _ensure_file_exists(name: str, files: set[str], field_name: str) -> None:
    if name not in files:
        raise FormatConfigError(
            f"{field_name} references a missing testdata file: {name}", field=field_name
        )


def _as_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FormatConfigError(f"{field_name} must be a number", field=field_name)
    if value <= 0:
        raise FormatConfigError(f"{field_name} must be positive", field=field_name)
    return float(value)


def _rate_map(value: Any, field_name: str, warnings: list[str]) -> dict[str, float]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise FormatConfigError(f"{field_name} must be a mapping", field=field_name)
    result: dict[str, float] = {}
    for key, rate in value.items():
        language = normalize_language_id(key)
        if not language:
            warnings.append(f"{field_name}: ignored unsupported language {key!r}")
            continue
        result[language] = _as_number(rate, f"{field_name}.{key}")
    return result


def _language_list(value: Any, warnings: list[str]) -> list[str]:
    if value is None:
        return list(SUPPORTED_LANGUAGES)
    if isinstance(value, str):
        raw = [item.strip() for item in value.split(",") if item.strip()]
    elif isinstance(value, list):
        raw = value
    else:
        raise FormatConfigError("langs must be a list or comma-separated string", field="langs")
    mapped: list[str] = []
    for item in raw:
        language = normalize_language_id(item)
        if not language:
            warnings.append(f"langs: ignored unsupported language {item!r}")
            continue
        if language not in mapped:
            mapped.append(language)
    if not mapped:
        raise FormatConfigError(
            "langs does not contain a supported language (cpp17 / python3)", field="langs"
        )
    return mapped


def _auto_detect_cases(
    files: set[str], time_limit_ms: int, memory_limit_kb: int
) -> list[NormalizedCase]:
    detected: list[tuple[int, str, str, str]] = []
    for name in files:
        match = _IN_RE.match(name)
        if match:
            prefix, number = match.group(1), match.group(2)
            output = f"{prefix}{number}.out"
            if output not in files:
                output = f"{prefix}{number}.ans"
            if output not in files:
                raise FormatConfigError(
                    f"testcase {name} has no matching .out/.ans file", field="testdata"
                )
            detected.append((int(number), name, output, name))
            continue
        match = _INPUT_TXT_RE.match(name)
        if match:
            number = match.group(1)
            output = f"output{number}.txt"
            if output not in files:
                raise FormatConfigError(
                    f"testcase {name} has no matching {output}", field="testdata"
                )
            detected.append((int(number), name, output, name))
    if not detected:
        raise FormatConfigError(
            "no testcases found (expected 1.in/1.out, a1.in/a1.out or input1.txt/output1.txt)",
            field="testdata",
        )
    detected.sort(key=lambda item: (item[0], item[3]))
    return [
        NormalizedCase(
            case_no=index,
            input_name=input_name,
            output_name=output_name,
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
            score=0,
        )
        for index, (_, input_name, output_name, _) in enumerate(detected, start=1)
    ]


def _parse_cases(
    raw_cases: Any,
    files: set[str],
    default_time_ms: int,
    default_memory_kb: int,
    warnings: list[str],
) -> list[NormalizedCase]:
    if not isinstance(raw_cases, list) or not raw_cases:
        raise FormatConfigError("cases must be a non-empty list", field="cases")
    cases: list[NormalizedCase] = []
    for index, item in enumerate(raw_cases, start=1):
        if not isinstance(item, dict):
            raise FormatConfigError(f"cases[{index - 1}] must be a mapping", field="cases")
        input_name = _safe_name(item.get("input"), f"cases[{index - 1}].input")
        output_name = _safe_name(item.get("output"), f"cases[{index - 1}].output")
        _ensure_file_exists(input_name, files, f"cases[{index - 1}].input")
        _ensure_file_exists(output_name, files, f"cases[{index - 1}].output")
        case_time = parse_time_ms(item.get("time"), default=default_time_ms)
        case_memory = parse_memory_kb(item.get("memory"), default=default_memory_kb)
        score = item.get("score")
        score = int(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else 0
        if score < 0 or score > 100:
            raise FormatConfigError(f"cases[{index - 1}].score must be in 0..100", field="cases")
        cases.append(
            NormalizedCase(
                case_no=index,
                input_name=input_name,
                output_name=output_name,
                time_limit_ms=case_time,
                memory_limit_kb=case_memory,
                score=score,
            )
        )
    return cases


def _parse_subtasks(
    raw_subtasks: Any,
    files: set[str],
    default_time_ms: int,
    default_memory_kb: int,
    warnings: list[str],
) -> tuple[list[NormalizedCase], list[NormalizedSubtask]]:
    if not isinstance(raw_subtasks, list) or not raw_subtasks:
        raise FormatConfigError("subtasks must be a non-empty list", field="subtasks")
    cases: list[NormalizedCase] = []
    subtasks: list[NormalizedSubtask] = []
    case_no = 0
    for index, item in enumerate(raw_subtasks, start=1):
        if not isinstance(item, dict):
            raise FormatConfigError(f"subtasks[{index - 1}] must be a mapping", field="subtasks")
        score = item.get("score", 0)
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise FormatConfigError(f"subtasks[{index - 1}].score must be a number", field="subtasks")
        score = int(score)
        if score < 0 or score > 100:
            raise FormatConfigError(f"subtasks[{index - 1}].score must be in 0..100", field="subtasks")
        aggregate = str(item.get("type") or "min").lower()
        if aggregate not in {"min", "max", "sum"}:
            raise FormatConfigError(f"subtasks[{index - 1}].type must be min/max/sum", field="subtasks")
        sub_time = parse_time_ms(item.get("time"), default=default_time_ms)
        sub_memory = parse_memory_kb(item.get("memory"), default=default_memory_kb)
        raw_cases = item.get("cases")
        if not isinstance(raw_cases, list) or not raw_cases:
            raise FormatConfigError(f"subtasks[{index - 1}].cases must be non-empty", field="subtasks")
        per_case_score = score / len(raw_cases) if raw_cases else 0
        case_numbers: list[int] = []
        for case_index, case_item in enumerate(raw_cases):
            if not isinstance(case_item, dict):
                raise FormatConfigError(f"subtasks[{index - 1}].cases[{case_index}] must be a mapping", field="subtasks")
            input_name = _safe_name(case_item.get("input"), f"subtasks[{index - 1}].cases[{case_index}].input")
            output_name = _safe_name(case_item.get("output"), f"subtasks[{index - 1}].cases[{case_index}].output")
            _ensure_file_exists(input_name, files, f"subtasks[{index - 1}].cases[{case_index}].input")
            _ensure_file_exists(output_name, files, f"subtasks[{index - 1}].cases[{case_index}].output")
            case_no += 1
            case_numbers.append(case_no)
            cases.append(
                NormalizedCase(
                    case_no=case_no,
                    input_name=input_name,
                    output_name=output_name,
                    time_limit_ms=parse_time_ms(case_item.get("time"), default=sub_time),
                    memory_limit_kb=parse_memory_kb(case_item.get("memory"), default=sub_memory),
                    score=int(per_case_score),
                    subtask_id=index - 1,
                )
            )
        depends_on = item.get("if") or []
        if not isinstance(depends_on, list) or any(
            not isinstance(value, int) or value < 0 for value in depends_on
        ):
            raise FormatConfigError(f"subtasks[{index - 1}].if must be a list of indices", field="subtasks")
        bad = [value for value in depends_on if value >= index - 1]
        if bad:
            raise FormatConfigError(
                f"subtasks[{index - 1}].if may only reference earlier subtasks", field="subtasks"
            )
        subtasks.append(
            NormalizedSubtask(
                index=index - 1,
                score=score,
                aggregate=aggregate,
                time_limit_ms=sub_time,
                memory_limit_kb=sub_memory,
                depends_on=list(depends_on),
                case_numbers=case_numbers,
            )
        )
    return cases, subtasks


def _assign_flat_scores(cases: list[NormalizedCase]) -> list[NormalizedCase]:
    if any(case.score > 0 for case in cases):
        return cases
    count = len(cases)
    base = 100 // count if count else 0
    remainder = 100 - base * count
    result: list[NormalizedCase] = []
    for index, case in enumerate(cases):
        score = base + (remainder if index == count - 1 else 0)
        result.append(
            NormalizedCase(
                case_no=case.case_no,
                input_name=case.input_name,
                output_name=case.output_name,
                time_limit_ms=case.time_limit_ms,
                memory_limit_kb=case.memory_limit_kb,
                score=score,
                subtask_id=case.subtask_id,
            )
        )
    return result


def parse_judge_config(
    yaml_text: str,
    files: Iterable[str],
    *,
    default_time_ms: int = 1000,
    default_memory_kb: int = 262144,
    max_cases: int = 100,
    total_time_limit_seconds: int = 60,
    allow_empty: bool = False,
) -> ParsedConfig:
    """Parse ``yaml_text`` against the available testdata file names."""
    warnings: list[str] = []
    try:
        raw = yaml.safe_load(yaml_text or "") or {}
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        raise FormatConfigError(
            f"invalid YAML: {error}",
            line=(mark.line + 1) if mark is not None else None,
            column=(mark.column + 1) if mark is not None else None,
        ) from error
    if not isinstance(raw, dict):
        raise FormatConfigError("config.yaml must be a mapping")
    if "interactor" in raw:
        raise FormatConfigError("interactive problems are not supported yet", field="interactor")
    if "checker" in raw:
        raise FormatConfigError("special judge (checker) is not supported yet", field="checker")
    problem_type = str(raw.get("type") or "default").strip().lower()
    if problem_type != "default":
        raise FormatConfigError(
            f"unsupported problem type: {problem_type} (only default is supported)", field="type"
        )
    checker_type = str(raw.get("checker_type") or "default").strip().lower()
    if checker_type not in {"default", "strict"}:
        raise FormatConfigError(
            f"unsupported checker_type: {checker_type} (only default/strict)", field="checker_type"
        )
    filename = raw.get("filename")
    if filename is not None:
        filename = _safe_name(filename, "filename")
        if filename.endswith(".in"):
            filename = filename[:-3]
        if filename.endswith(".out"):
            filename = filename[:-4]
        if not filename:
            raise FormatConfigError("filename must not be empty", field="filename")

    global_time = parse_time_ms(raw.get("time"), default=default_time_ms)
    global_memory = parse_memory_kb(raw.get("memory"), default=default_memory_kb)
    languages = _language_list(raw.get("langs"), warnings)
    time_rates = _rate_map(raw.get("time_limit_rate"), "time_limit_rate", warnings)
    memory_rates = _rate_map(raw.get("memory_limit_rate"), "memory_limit_rate", warnings)

    for key in ("user_extra_files", "judge_extra_files", "multi_pass"):
        if key in raw:
            warnings.append(f"{key} is not supported yet and will be ignored")

    available = {name for name in files if name and not name.lower().startswith(".")}
    cases: list[NormalizedCase] = []
    subtasks: list[NormalizedSubtask] = []
    if raw.get("cases"):
        if raw.get("subtasks"):
            warnings.append("both cases and subtasks are present; cases take precedence")
        cases = _parse_cases(raw["cases"], available, global_time, global_memory, warnings)
        cases = _assign_flat_scores(cases)
    elif raw.get("subtasks"):
        cases, subtasks = _parse_subtasks(
            raw["subtasks"], available, global_time, global_memory, warnings
        )
    elif available:
        cases = _auto_detect_cases(available, global_time, global_memory)
        cases = _assign_flat_scores(cases)
    elif allow_empty:
        warnings.append("尚未上传测试数据，保存后仍不能提交评测")
    else:
        raise FormatConfigError("no testcases configured", field="testdata")

    if not cases and not allow_empty:
        raise FormatConfigError("no testcases configured", field="testdata")
    if len(cases) > max_cases:
        raise FormatConfigError(
            f"too many testcases: {len(cases)} (max {max_cases})", field="testdata"
        )
    if sum(case.time_limit_ms for case in cases) > total_time_limit_seconds * 1000:
        raise FormatConfigError(
            f"total time limit exceeds {total_time_limit_seconds}s", field="time"
        )

    total_score = sum(subtask.score for subtask in subtasks) if subtasks else 100
    return ParsedConfig(
        type=problem_type,
        time_limit_ms=global_time,
        memory_limit_kb=global_memory,
        filename=filename,
        checker_type=checker_type,
        cases=cases,
        subtasks=subtasks,
        languages=languages,
        time_rates=time_rates,
        memory_rates=memory_rates,
        warnings=warnings,
        raw=raw,
        total_score=total_score,
    )


def default_judge_config(
    time_limit_ms: int = 1000, memory_limit_kb: int = 262144
) -> str:
    seconds = time_limit_ms / 1000
    time_text = f"{seconds:g}s"
    memory_text = f"{max(1, round(memory_limit_kb / 1024))}m"
    return f"type: default\ntime: {time_text}\nmemory: {memory_text}\n"


def update_config_limits(yaml_text: str, time_limit_ms: int, memory_limit_kb: int) -> str:
    """Rewrite the top-level time/memory while preserving other config keys."""
    try:
        raw = yaml.safe_load(yaml_text or "") or {}
    except yaml.YAMLError as error:
        raise FormatConfigError(f"invalid YAML: {error}") from error
    if not isinstance(raw, dict):
        raise FormatConfigError("config.yaml must be a mapping")
    raw["time"] = f"{time_limit_ms / 1000:g}s"
    raw["memory"] = f"{max(1, round(memory_limit_kb / 1024))}m"
    return yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)


def parsed_summary(parsed: ParsedConfig) -> dict[str, Any]:
    return {
        "type": parsed.type,
        "time_limit_ms": parsed.time_limit_ms,
        "memory_limit_kb": parsed.memory_limit_kb,
        "checker_type": parsed.checker_type,
        "filename": parsed.filename,
        "cases": [
            {
                "case_no": case.case_no,
                "subtask_id": case.subtask_id,
                "input": case.input_name,
                "output": case.output_name,
                "time_limit_ms": case.time_limit_ms,
                "memory_limit_kb": case.memory_limit_kb,
                "score": case.score,
            }
            for case in parsed.cases
        ],
        "subtasks": [
            {
                "index": subtask.index,
                "score": subtask.score,
                "type": subtask.aggregate,
                "depends_on": subtask.depends_on,
                "case_numbers": subtask.case_numbers,
            }
            for subtask in parsed.subtasks
        ],
        "languages": parsed.languages,
        "total_score": parsed.total_score,
    }


def effective_limits(parsed: ParsedConfig, case: NormalizedCase, language: str) -> tuple[int, int]:
    time_rate = parsed.time_rates.get(language, 1.0)
    memory_rate = parsed.memory_rates.get(language, 1.0)
    if language == PYTHON:
        time_rate = max(time_rate, 2.0)
        memory_rate = max(memory_rate, 2.0)
    return (
        max(1, int(math.ceil(case.time_limit_ms * time_rate))),
        max(1024, int(case.memory_limit_kb * memory_rate)),
    )
