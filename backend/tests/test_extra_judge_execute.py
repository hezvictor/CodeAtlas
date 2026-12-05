"""补充 ``app/judge/execute.py`` 的边界、异常与聚合测试。

已有 ``test_judge_execute.py`` 覆盖了 AC / WA / CE / TLE / 文件 IO / 自测等
主流程。本文件聚焦：

* ``sandbox_path`` / ``_run_input_source`` / ``compile_source`` / ``run_case``
  的纯函数分支；
* ``_aggregate_subtasks`` 的 max/sum/min、依赖满足与不满足；
* ``judge_submission`` 的语言、配置、测试数据缺失、内部异常等防御路径；
* ``_save_case`` 更新已存在用例行的分支。
"""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.judge import execute, status
from app.judge.config import (
    NormalizedSubtask,
    ParsedConfig,
    default_judge_config,
    parse_judge_config,
)
from app.judge.execute import (
    _aggregate_subtasks,
    _run_input_source,
    _save_case,
    compile_source,
    ensure_testdata,
    judge_submission,
    run_case,
    sandbox_path,
)
from app.judge.languages import CPP17, PYTHON3
from app.judge.sandbox import SandboxError
from app.judge.types import CaseResult
from app.models import ProblemFile, Submission, SubmissionCase
from app.schemas import ProblemCreate
from app.services import problem_files
from app.services.problems import create_problem

pytestmark = pytest.mark.integration


class FakeSandbox:
    """按顺序返回预置 go-judge 结果，并记录删除过的 fileId。"""

    def __init__(self, results=()):
        self.results = list(results)
        self.commands = []
        self.deleted = []

    async def run(self, cmd):
        self.commands.append(cmd)
        return self.results.pop(0)

    async def fetch_file(self, file_id):
        return b"3\n"

    async def delete_file(self, file_id):
        self.deleted.append(file_id)


class FakeEvents:
    """记录 SSE 事件序列。"""

    def __init__(self):
        self.events = []

    async def publish(self, submission_id, event, data):
        self.events.append((event, data))


def accepted(stdout="", file_ids=None, time_ns=1_000_000, memory=1024, status_text="Accepted"):
    return {
        "status": status_text,
        "files": {"stdout": stdout, "stderr": ""},
        "fileIds": file_ids or {},
        "time": time_ns,
        "memory": memory,
        "exitStatus": 0,
    }


def make_parsed(**overrides) -> ParsedConfig:
    base = dict(
        type="default",
        time_limit_ms=1000,
        memory_limit_kb=262144,
        filename=None,
        checker_type="default",
        cases=[],
        subtasks=[],
        languages=["cpp17", "python3"],
    )
    base.update(overrides)
    return ParsedConfig(**base)


def subtask(index, score, aggregate, case_numbers, depends_on=None) -> NormalizedSubtask:
    return NormalizedSubtask(
        index=index,
        score=score,
        aggregate=aggregate,
        time_limit_ms=1000,
        memory_limit_kb=262144,
        depends_on=depends_on or [],
        case_numbers=case_numbers,
    )


def case_result(case_no, score, result_status=status.ACCEPTED) -> CaseResult:
    return CaseResult(
        case_no=case_no,
        subtask_id=None,
        status=result_status,
        score=score,
        time_ms=1,
        memory_kb=1,
    )


async def _problem(session, user, title="Judge Extra"):
    return await create_problem(
        session,
        user.id,
        ProblemCreate(
            title=title,
            difficulty="入门",
            statement="s",
            input_description="i",
            output_description="o",
            examples=[{"input": "1 2", "output": "3"}],
            constraints="c",
        ),
    )


async def _add_testdata(session, problem, files=None, config=None):
    for name, data in (files or {"1.in": b"1 2\n", "1.out": b"3\n"}).items():
        await problem_files.put_file(session, problem, "testdata", name, data)
    await problem_files.save_config(session, problem, config or default_judge_config())
    await session.commit()


async def _submission(session, problem, user, *, language="cpp17", code="int main(){}", kind="submit", input_text=None, row_status=status.WAITING):
    row = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language=language,
        code=code,
        status=row_status,
        submission_type=kind,
        input=input_text,
    )
    session.add(row)
    await session.commit()
    return row


# --------------------------------------------------------------------------- #
# sandbox_path / _run_input_source
# --------------------------------------------------------------------------- #


def test_sandbox_path_inside_cache_becomes_judge_data_uri(tmp_path, monkeypatch):
    """缓存目录内的文件映射为容器内 /judge-data 路径。"""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(tmp_path))
    target = tmp_path / "problems" / "p1" / "hash" / "1.in"
    target.parent.mkdir(parents=True)
    target.write_text("1 2")
    assert sandbox_path(target) == "/judge-data/problems/p1/hash/1.in"


def test_sandbox_path_outside_cache_returns_absolute_path(tmp_path, monkeypatch):
    """缓存目录外的文件退回宿主绝对路径（如手工挂载的测试数据）。"""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(tmp_path / "cache"))
    outside = tmp_path / "elsewhere" / "1.in"
    outside.parent.mkdir(parents=True)
    outside.write_text("1 2")
    assert sandbox_path(outside) == str(outside.resolve())


def test_run_input_source_prefers_self_test_input(monkeypatch):
    """自测（run）直接用提交里携带的 stdin，不读测试数据文件。"""
    parsed = parse_judge_config("", {"1.in", "1.out"})
    submission = SimpleNamespace(submission_type="run", input="40 2")
    source = _run_input_source(parsed, parsed.cases[0], {}, submission)
    assert source == {"content": "40 2"}


def test_run_input_source_uses_cache_path_and_rejects_missing_file(monkeypatch):
    """正式提交从缓存目录取输入；映射缺失时报格式错误。"""
    parsed = parse_judge_config("", {"1.in", "1.out"})
    submission = SimpleNamespace(submission_type="submit", input=None)
    monkeypatch.setattr(execute, "sandbox_path", lambda path: f"/judge-data/{path.name}")
    source = _run_input_source(parsed, parsed.cases[0], {"1.in": Path("1.in")}, submission)
    assert source == {"src": "/judge-data/1.in"}

    with pytest.raises(execute.FormatConfigError, match="测试数据缺失：1.in"):
        _run_input_source(parsed, parsed.cases[0], {}, submission)


# --------------------------------------------------------------------------- #
# compile_source
# --------------------------------------------------------------------------- #


async def test_compile_source_skips_sandbox_for_interpreted_language():
    """Python 没有编译步骤，直接返回 ACCEPTED 且没有 fileId。"""

    class ExplodingSandbox:
        async def run(self, cmd):
            raise AssertionError("interpreted language must not compile")

    result = await compile_source(ExplodingSandbox(), PYTHON3, "print(1)")
    assert result.file_id is None
    assert result.output == ""
    assert result.status == status.ACCEPTED


async def test_compile_source_sends_expected_command_and_reads_file_id():
    """C++ 编译命令包含源码与产物缓存，并取回 fileId。"""
    sandbox = FakeSandbox([accepted(file_ids={"main": "exe-1"})])
    result = await compile_source(sandbox, CPP17, "int main(){}")

    cmd = sandbox.commands[0]
    assert cmd["copyIn"] == {"main.cpp": {"content": "int main(){}"}}
    assert cmd["copyOutCached"] == ["main"]
    assert cmd["args"] == list(CPP17.compile_args)
    assert cmd["cpuLimit"] == 10_000_000_000
    assert result.file_id == "exe-1"
    assert result.status == status.ACCEPTED


@pytest.mark.parametrize(
    ("sandbox_status", "extra"),
    [
        ("Time Limit Exceeded", "编译超时。"),
        ("Memory Limit Exceeded", "编译内存超限。"),
        ("Nonzero Exit Status", ""),
    ],
)
async def test_compile_source_maps_failures_to_compile_error(sandbox_status, extra):
    """编译失败统一映射为 COMPILE_ERROR，并补充可读提示。"""
    sandbox = FakeSandbox(
        [{"status": sandbox_status, "files": {"stdout": "", "stderr": "boom"}}]
    )
    result = await compile_source(sandbox, CPP17, "int main(){")
    assert result.status == status.COMPILE_ERROR
    assert result.file_id is None
    assert "boom" in result.output
    if extra:
        assert extra in result.output


async def test_compile_source_reports_missing_artifact():
    """编译命令成功但没返回产物时按编译错误处理。"""
    sandbox = FakeSandbox([accepted(file_ids={})])
    result = await compile_source(sandbox, CPP17, "int main(){}")
    assert result.status == status.COMPILE_ERROR
    assert "未找到编译产物。" in result.output


# --------------------------------------------------------------------------- #
# run_case
# --------------------------------------------------------------------------- #


async def test_run_case_without_executable_passes_source_content():
    """无编译产物（Python）时把源码放进沙箱并应用 2 倍 Python 限额。"""
    parsed = parse_judge_config("", {"1.in", "1.out"})
    sandbox = FakeSandbox([accepted(stdout="3\n")])

    result, stdout, stderr = await run_case(
        sandbox,
        PYTHON3,
        parsed,
        parsed.cases[0],
        {"content": "1 2\n"},
        None,
        "print(3)",
    )

    cmd = sandbox.commands[0]
    assert cmd["copyIn"] == {"main.py": {"content": "print(3)"}}
    assert cmd["cpuLimit"] == 2_000_000_000
    assert cmd["memoryLimit"] == 524288 * 1024
    assert result.status == status.ACCEPTED
    assert result.score == parsed.cases[0].score
    assert stdout == "3\n"
    assert stderr == ""


async def test_run_case_file_error_mentions_missing_output_file():
    """go-judge 的 File Error 被翻译成中文提示。"""
    parsed = parse_judge_config("filename: data\n", {"1.in", "1.out"})
    sandbox = FakeSandbox(
        [
            {
                "status": "File Error",
                "files": {"stderr": "main: No such file"},
                "time": 0,
                "memory": 0,
            }
        ]
    )
    result, stdout, stderr = await run_case(
        sandbox, CPP17, parsed, parsed.cases[0], {"content": "1 2\n"}, None, "int main(){}"
    )
    assert result.status == status.RUNTIME_ERROR
    assert result.message.startswith("运行文件缺失（可能是 filename 配置的输出文件未生成）。")
    assert "main: No such file" in result.message
    assert stdout is None
    assert stderr == result.message


async def test_run_case_filename_mode_without_output_artifact():
    """filename 模式下未生成输出文件属于运行错误。"""
    parsed = parse_judge_config("filename: data\n", {"1.in", "1.out"})
    sandbox = FakeSandbox([accepted(file_ids={})])

    result, stdout, stderr = await run_case(
        sandbox, CPP17, parsed, parsed.cases[0], {"content": "1 2\n"}, None, "int main(){}"
    )

    assert result.status == status.RUNTIME_ERROR
    assert result.message == "输出文件不存在。"
    assert stdout is None
    assert stderr == "输出文件不存在。"


async def test_run_case_filename_mode_reads_output_by_file_id():
    """filename 模式通过 fileId 拉取输出文件，并在读取后删除缓存。"""
    parsed = parse_judge_config("filename: data\n", {"1.in", "1.out"})
    sandbox = FakeSandbox([accepted(file_ids={"data.out": "out-1"})])

    result, stdout, stderr = await run_case(
        sandbox, CPP17, parsed, parsed.cases[0], {"content": "1 2\n"}, None, "int main(){}"
    )

    assert result.status == status.ACCEPTED
    assert stdout == "3\n"
    assert sandbox.deleted == ["out-1"]
    assert sandbox.commands[0]["copyIn"]["data.in"] == {"content": "1 2\n"}


async def test_run_case_post_checks_time_limit():
    """沙箱报 Accepted 但耗时超过题目限制时改判 TLE。"""
    parsed = parse_judge_config("", {"1.in", "1.out"})
    sandbox = FakeSandbox([accepted(stdout="3\n", time_ns=2_000_000_000)])
    result, stdout, stderr = await run_case(
        sandbox, CPP17, parsed, parsed.cases[0], {"content": "1 2\n"}, None, "int main(){}"
    )
    assert result.status == status.TIME_LIMIT_EXCEEDED
    assert result.score == 0
    assert "运行耗时 2000ms 超过限制 1000ms。" in result.message
    assert stdout == "3\n"
    assert stderr == result.message


async def test_run_case_post_checks_memory_limit():
    """沙箱报 Accepted 但内存超过题目限制时改判 MLE。"""
    parsed = parse_judge_config("", {"1.in", "1.out"})
    sandbox = FakeSandbox([accepted(stdout="3\n", time_ns=1_000_000, memory=1_000_000_000)])
    result, stdout, stderr = await run_case(
        sandbox, CPP17, parsed, parsed.cases[0], {"content": "1 2\n"}, None, "int main(){}"
    )
    assert result.status == status.MEMORY_LIMIT_EXCEEDED
    assert result.score == 0
    assert "运行内存 976562KB 超过限制 262144KB。" in result.message
    assert stdout == "3\n"
    assert stderr == result.message


# --------------------------------------------------------------------------- #
# _aggregate_subtasks
# --------------------------------------------------------------------------- #


def test_aggregate_subtasks_unsatisfied_dependency_zeroes_later_subtasks():
    """max/sum/min 聚合并按依赖门控：前置未满分时后续子任务记 0。"""
    parsed = make_parsed(
        subtasks=[
            subtask(0, 30, "max", [1, 2]),
            subtask(1, 70, "sum", [3, 4], depends_on=[0]),
            subtask(2, 100, "min", [5, 6], depends_on=[1]),
        ]
    )
    results = [
        case_result(1, 10),
        case_result(2, 20),
        case_result(3, 5),
        case_result(4, 5),
        case_result(5, 10),
        case_result(6, 30),
    ]
    assert _aggregate_subtasks(parsed, results) == 20


def test_aggregate_subtasks_satisfied_dependency_and_out_of_range_ref():
    """依赖满足时取聚合值；越界的依赖下标被忽略；空用例列表记 0。"""
    parsed = make_parsed(
        subtasks=[
            subtask(0, 10, "max", [1]),
            subtask(1, 10, "sum", [2, 3], depends_on=[0, 5]),
            subtask(2, 7, "min", [4, 5], depends_on=[1]),
            subtask(3, 0, "max", []),
            subtask(4, 0, "min", []),
        ]
    )
    results = [
        case_result(1, 10),
        case_result(2, 5),
        case_result(3, 5),
        case_result(4, 7),
        case_result(5, 9),
    ]
    assert _aggregate_subtasks(parsed, results) == 27


def test_aggregate_subtasks_missing_case_result_counts_as_zero():
    """某用例没有结果时按 0 分参与聚合（例如评测中断）。"""
    parsed = make_parsed(subtasks=[subtask(0, 100, "min", [1, 2])])
    assert _aggregate_subtasks(parsed, [case_result(1, 100)]) == 0


# --------------------------------------------------------------------------- #
# judge_submission：早退与错误路径
# --------------------------------------------------------------------------- #


async def test_judge_submission_rejects_unsupported_language(session, user):
    """语言不在 LANGUAGES 表里时直接 SYSTEM_ERROR，不访问沙箱。"""
    problem = await _problem(session, user)
    submission = await _submission(session, problem, user, language="java")
    sandbox = FakeSandbox()
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, sandbox, events)

    assert outcome.status == status.SYSTEM_ERROR
    assert outcome.message == "不支持的语言。"
    assert sandbox.commands == []
    await session.refresh(submission)
    assert submission.status == status.SYSTEM_ERROR
    assert submission.judged_at is not None
    assert submission.locked_at is None
    assert [event for event, _ in events.events] == ["done"]


async def test_judge_submission_reports_invalid_config(session, user):
    """题目 config 非法时返回 FORMAT_ERROR 并落库错误信息。"""
    problem = await _problem(session, user)
    problem.judge_config = "interactor: int.cc\n"
    await session.commit()
    submission = await _submission(session, problem, user)
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, FakeSandbox(), events)

    assert outcome.status == status.FORMAT_ERROR
    assert outcome.message == "interactive problems are not supported yet"
    await session.refresh(submission)
    assert submission.status == status.FORMAT_ERROR
    assert [event for event, _ in events.events] == ["done"]


async def test_judge_submission_reports_language_not_enabled_by_problem(session, user):
    """题目 langs 只允许 cpp17 时，python3 提交被拒。"""
    problem = await _problem(session, user)
    await _add_testdata(
        session,
        problem,
        config="type: default\ntime: 1s\nmemory: 256m\nlangs: [cpp17]\n",
    )
    submission = await _submission(session, problem, user, language="python3", code="print(1)")
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, FakeSandbox(), events)

    assert outcome.status == status.FORMAT_ERROR
    assert outcome.message == "该题不支持语言 python3。"
    await session.refresh(submission)
    assert submission.status == status.FORMAT_ERROR
    assert [event for event, _ in events.events] == ["done"]


async def test_judge_submission_marks_missing_expected_output_as_format_error(
    session, user, monkeypatch
):
    """评测时预期输出文件缺失：该用例记 FORMAT_ERROR 且 0 分。"""
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox([accepted(file_ids={"main": "exe"}), accepted(stdout="3\n")])
    events = FakeEvents()

    async def only_input(session_, problem_, rows):
        return {"1.in": Path("1.in")}

    monkeypatch.setattr(execute, "ensure_testdata", only_input)

    outcome = await judge_submission(session, submission, problem, sandbox, events)

    assert outcome.status == status.FORMAT_ERROR
    assert outcome.score == 0
    assert outcome.cases[0].status == status.FORMAT_ERROR
    assert outcome.cases[0].message == "测试数据缺失：1.out"
    assert outcome.cases[0].input_hash == ""
    await session.refresh(submission)
    assert submission.status == status.FORMAT_ERROR
    assert [event for event, _ in events.events] == ["status", "case", "done"]
    case_event = events.events[1][1]
    assert case_event["status"] == status.FORMAT_ERROR
    assert case_event["case_no"] == 1


async def test_judge_submission_missing_input_mapping_is_format_error(
    session, user, monkeypatch
):
    """运行前发现输入文件不在缓存映射里：整题 FORMAT_ERROR，并清理编译产物。"""
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox([accepted(file_ids={"main": "exe"})])

    async def empty_mapping(session_, problem_, rows):
        return {}

    monkeypatch.setattr(execute, "ensure_testdata", empty_mapping)

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.FORMAT_ERROR
    assert outcome.message == "测试数据缺失：1.in"
    assert outcome.compile_output is None
    assert sandbox.deleted == ["exe"]


async def test_judge_submission_unexpected_exception_becomes_system_error(session, user):
    """沙箱之外的未知异常被兜底成 SYSTEM_ERROR，不向上冒泡。"""

    class ExplodingSandbox(FakeSandbox):
        async def run(self, cmd):
            raise RuntimeError("unexpected")

    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user, row_status=status.JUDGING)
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, ExplodingSandbox(), events)

    assert outcome.status == status.SYSTEM_ERROR
    assert outcome.message == "评测过程中发生内部错误。"
    assert outcome.compile_output is None
    await session.refresh(submission)
    assert submission.status == status.SYSTEM_ERROR
    assert submission.message == "评测过程中发生内部错误。"
    assert [event for event, _ in events.events] == ["done"]


async def test_judge_submission_sandbox_error_becomes_system_error(session, user):
    """SandboxError 带上评测机原因，方便运维定位。"""

    class OfflineSandbox(FakeSandbox):
        async def run(self, cmd):
            raise SandboxError("connection refused")

    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)

    outcome = await judge_submission(session, submission, problem, OfflineSandbox(), FakeEvents())

    assert outcome.status == status.SYSTEM_ERROR
    assert outcome.message == "评测机不可用：connection refused"


async def test_judge_submission_rolls_back_when_finalize_fails(session, user, monkeypatch):
    """写最终结果失败时 finally 回滚未标记终态的事务（防御性清理）。"""
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)

    class ExplodingSandbox(FakeSandbox):
        async def run(self, cmd):
            raise RuntimeError("boom")

    rollbacks = []
    real_rollback = session.rollback

    async def spy_rollback():
        rollbacks.append(True)
        await real_rollback()

    async def failing_finish(session_, submission_, outcome_, events_):
        raise RuntimeError("finalize failed")

    monkeypatch.setattr(session, "rollback", spy_rollback)
    monkeypatch.setattr(execute, "_finish", failing_finish)

    with pytest.raises(RuntimeError, match="finalize failed"):
        await judge_submission(session, submission, problem, ExplodingSandbox(), FakeEvents())

    assert rollbacks


# --------------------------------------------------------------------------- #
# judge_submission：subtask 聚合与 case 事件
# --------------------------------------------------------------------------- #


async def test_judge_submission_uses_subtask_aggregation(session, user):
    """有 subtasks 时最终得分来自子任务聚合而不是简单求和。"""
    problem = await _problem(session, user)
    await _add_testdata(
        session,
        problem,
        files={"1.in": b"1\n", "1.out": b"3\n", "2.in": b"2\n", "2.out": b"4\n"},
        config=(
            "type: default\ntime: 1s\nmemory: 256m\n"
            "subtasks:\n"
            "  - score: 40\n"
            "    type: sum\n"
            "    cases: [{input: 1.in, output: 1.out}]\n"
            "  - score: 60\n"
            "    if: [0]\n"
            "    type: min\n"
            "    cases: [{input: 2.in, output: 2.out}]\n"
        ),
    )
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [
            accepted(file_ids={"main": "exe"}),
            accepted(stdout="3\n"),
            accepted(stdout="4\n"),
        ]
    )
    events = FakeEvents()

    outcome = await judge_submission(session, submission, problem, sandbox, events)

    assert outcome.status == status.ACCEPTED
    assert outcome.score == 100
    assert [case.subtask_id for case in outcome.cases] == [0, 1]
    assert [case.score for case in outcome.cases] == [40, 60]
    assert [event for event, _ in events.events] == ["status", "case", "case", "done"]


async def test_judge_submission_stores_hashes_from_accepted_case(session, user):
    """AC 用例记录输出哈希；文件型输入的 input_hash 目前恒为空串哈希。

    注意：``execute.py`` 只对 ``source["content"]`` 求哈希，而正式提交的输入是
    ``{"src": ...}``，因此 ``input_hash`` 实际等于 ``sha256(b"")``。这看起来是
    产品缺陷（见最终报告），测试只锁定当前真实行为。
    """
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox([accepted(file_ids={"main": "exe"}), accepted(stdout="3\n")])

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    result = outcome.cases[0]
    assert result.input_hash == execute._sha256(b"")
    assert result.output_hash == execute._sha256(b"3\n")


# --------------------------------------------------------------------------- #
# _save_case
# --------------------------------------------------------------------------- #


async def test_save_case_updates_existing_row(session, user):
    """同一 case_no 已存在时原位更新，而不是插入重复行。

    注意：更新分支没有回写 ``subtask_id``（插入分支有），所以重测带有
    subtask 的用例时该列会保持旧值。这里按当前真实行为断言并在报告中记录。
    """
    problem = await _problem(session, user)
    submission = await _submission(session, problem, user)
    session.add(
        SubmissionCase(
            submission_id=submission.id,
            case_no=1,
            subtask_id=None,
            status=status.WAITING,
            score=0,
            time_ms=0,
            memory_kb=0,
        )
    )
    await session.commit()

    await _save_case(
        session,
        submission,
        CaseResult(
            case_no=1,
            subtask_id=0,
            status=status.WRONG_ANSWER,
            score=0,
            time_ms=12,
            memory_kb=34,
            message="第 1 行不一致",
            input_hash="in-hash",
            output_hash="out-hash",
        ),
    )

    rows = (
        await session.scalars(
            select(SubmissionCase).where(SubmissionCase.submission_id == submission.id)
        )
    ).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.status == status.WRONG_ANSWER
    # 更新分支遗漏 subtask_id；插入分支才会写入。见最终报告。
    assert row.subtask_id is None
    assert row.time_ms == 12
    assert row.memory_kb == 34
    assert row.message == "第 1 行不一致"
    assert row.input_hash == "in-hash"
    assert row.output_hash == "out-hash"
    count = await session.scalar(
        select(func.count()).select_from(SubmissionCase).where(
            SubmissionCase.submission_id == submission.id
        )
    )
    assert count == 1


async def test_ensure_testdata_rewrites_changed_file(session, user, tmp_path, monkeypatch):
    """缓存文件大小与元数据不一致时会重新从对象存储拉取。"""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(tmp_path / "cache"))
    problem = await _problem(session, user)
    await _add_testdata(session, problem)

    rows = list(
        (
            await session.scalars(
                select(ProblemFile).where(ProblemFile.problem_id == problem.id)
            )
        ).all()
    )
    mapping = await ensure_testdata(session, problem, rows)
    assert mapping["1.in"].read_bytes() == b"1 2\n"

    # 篡改缓存文件大小，强制下一轮重新下载。
    mapping["1.in"].write_bytes(b"stale")
    rows_by_name = {row.filename: row for row in rows}
    refreshed = await ensure_testdata(session, problem, [rows_by_name["1.in"]])
    assert refreshed["1.in"].read_bytes() == b"1 2\n"


def test_sha256_helper_matches_hashlib():
    """_sha256 输出与标准实现一致。"""
    assert execute._sha256(b"data") == hashlib.sha256(b"data").hexdigest()


async def test_ensure_testdata_reuses_unchanged_cache(session, user, tmp_path, monkeypatch):
    """缓存文件已存在且大小一致时不再访问对象存储。"""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "judge_cache_dir", str(tmp_path / "cache-reuse"))
    problem = await _problem(session, user, title="Judge Cache")
    await _add_testdata(session, problem)
    rows = list(
        (
            await session.scalars(
                select(ProblemFile).where(ProblemFile.problem_id == problem.id)
            )
        ).all()
    )
    await ensure_testdata(session, problem, rows)

    async def boom(problem_, row):
        raise AssertionError("unchanged cache must not be re-downloaded")

    monkeypatch.setattr(execute.problem_files, "read_file_bytes", boom)
    mapping = await ensure_testdata(session, problem, rows)
    assert mapping["1.in"].read_bytes() == b"1 2\n"


async def test_judge_submission_runtime_error_without_message(session, user):
    """沙箱只给出 Signalled、没有任何 stderr 时，最终 message 为空串。"""
    problem = await _problem(session, user)
    await _add_testdata(session, problem)
    submission = await _submission(session, problem, user)
    sandbox = FakeSandbox(
        [
            accepted(file_ids={"main": "exe"}),
            {"status": "Signalled", "files": {}, "time": 0, "memory": 0},
        ]
    )

    outcome = await judge_submission(session, submission, problem, sandbox, FakeEvents())

    assert outcome.status == status.RUNTIME_ERROR
    assert outcome.cases[0].message == ""
    assert outcome.message == ""


def test_first_message_skips_accepted_and_falls_back_to_empty():
    """_first_message 跳过 AC 用例，全部为空时返回空串。"""
    ac = case_result(1, 100)
    failed = CaseResult(
        case_no=2,
        subtask_id=None,
        status=status.WRONG_ANSWER,
        score=0,
        time_ms=1,
        memory_kb=1,
        message="第 1 行不一致",
    )
    assert execute._first_message([ac, failed]) == "第 1 行不一致"
    assert execute._first_message([ac]) == ""


def test_run_case_status_mapping_table_covers_all_sandbox_states():
    """go-judge 状态到内部状态的映射覆盖已知取值。"""
    for sandbox_status, expected in execute._SANDBOX_STATUS.items():
        if sandbox_status == "Accepted":
            assert expected == status.ACCEPTED
        elif sandbox_status == "Internal Error":
            assert expected == status.SYSTEM_ERROR
        else:
            assert expected in {status.TIME_LIMIT_EXCEEDED, status.MEMORY_LIMIT_EXCEEDED, status.OUTPUT_LIMIT_EXCEEDED, status.RUNTIME_ERROR}
    assert execute._SANDBOX_STATUS.get("Unknown", status.SYSTEM_ERROR) == status.SYSTEM_ERROR
