from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CompileResult:
    file_id: str | None
    output: str
    status: int


@dataclass
class CaseResult:
    case_no: int
    subtask_id: int | None
    status: int
    score: int
    time_ms: int
    memory_kb: int
    message: str = ""
    input_hash: str = ""
    output_hash: str = ""


@dataclass
class JudgeOutcome:
    status: int
    score: int
    time_ms: int
    memory_kb: int
    compile_output: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    message: str | None = None
    cases: list[CaseResult] = field(default_factory=list)
