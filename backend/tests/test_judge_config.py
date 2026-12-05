"""Unit tests for the Hydro-compatible config.yaml parser."""

import pytest

from app.judge.config import (
    FormatConfigError,
    default_judge_config,
    effective_limits,
    parse_judge_config,
    parse_memory_kb,
    parse_time_ms,
    update_config_limits,
)


def parse(yaml_text: str, files: set[str] | None = None, **kwargs):
    return parse_judge_config(
        yaml_text, {"1.in", "1.out"} if files is None else files, **kwargs
    )


def test_auto_detects_numbered_cases_and_splits_score():
    parsed = parse("type: default\ntime: 1s\nmemory: 256m\n", {"1.in", "1.out", "2.in", "2.out"})
    assert len(parsed.cases) == 2
    assert [case.score for case in parsed.cases] == [50, 50]
    assert parsed.cases[0].input_name == "1.in"
    assert parsed.time_limit_ms == 1000
    assert parsed.memory_limit_kb == 262144


def test_auto_detects_prefixed_and_input_txt_names():
    assert len(parse("", {"a1.in", "a1.out", "a2.in", "a2.ans"}).cases) == 2
    assert len(parse("", {"input1.txt", "output1.txt"}).cases) == 1


def test_missing_output_is_a_format_error():
    with pytest.raises(FormatConfigError, match="matching"):
        parse("", {"1.in"})


def test_explicit_cases_override_auto_detection():
    parsed = parse(
        """
type: default
cases:
  - input: 2.in
    output: 2.out
    time: 2s
    score: 30
""",
        {"1.in", "1.out", "2.in", "2.out"},
    )
    assert len(parsed.cases) == 1
    assert parsed.cases[0].score == 30
    assert parsed.cases[0].time_limit_ms == 2000


def test_subtasks_are_normalized_with_dependencies():
    parsed = parse(
        """
type: default
time: 1s
memory: 128m
subtasks:
  - score: 30
    type: min
    cases:
      - input: 1.in
        output: 1.out
  - score: 70
    if: [0]
    cases:
      - input: 2.in
        output: 2.out
""",
        {"1.in", "1.out", "2.in", "2.out"},
    )
    assert [subtask.score for subtask in parsed.subtasks] == [30, 70]
    assert parsed.subtasks[1].depends_on == [0]
    assert parsed.cases[1].score == 70
    assert parsed.cases[1].subtask_id == 1


def test_filename_and_language_aliases():
    parsed = parse(
        """
type: default
filename: foo
langs: [cc.cc17o2, py.py3]
time_limit_rate:
  py.py3: 3
memory_limit_rate:
  py.py3: 1.5
""",
        {"1.in", "1.out"},
    )
    assert parsed.filename == "foo"
    assert parsed.languages == ["cpp17", "python3"]
    assert parsed.time_rates["python3"] == 3
    assert parsed.memory_rates["python3"] == 1.5


def test_unsupported_problem_types_and_checkers_are_rejected():
    with pytest.raises(FormatConfigError, match="type"):
        parse("type: interactive\n", {"1.in", "1.out"})
    with pytest.raises(FormatConfigError, match="checker"):
        parse("checker: chk.cc\n", {"1.in", "1.out"})
    with pytest.raises(FormatConfigError, match="interactive"):
        parse("interactor: int.cc\n", {"1.in", "1.out"})
    with pytest.raises(FormatConfigError, match="checker_type"):
        parse("checker_type: testlib\n", {"1.in", "1.out"})


def test_allow_empty_supports_saving_before_testdata():
    parsed = parse("type: default\ntime: 1s\nmemory: 256m\n", set(), allow_empty=True)
    assert parsed.cases == []
    assert parsed.warnings
    with pytest.raises(FormatConfigError):
        parse("", set())


def test_units_and_limits():
    assert parse_time_ms("500ms") == 500
    assert parse_time_ms("1.5s") == 1500
    assert parse_time_ms(2000) == 2000
    assert parse_memory_kb("256m") == 262144
    assert parse_memory_kb("512mb") == 524288
    assert parse_memory_kb(128) == 131072
    with pytest.raises(FormatConfigError):
        parse_time_ms("2m")
    with pytest.raises(FormatConfigError):
        parse_memory_kb("2gb")


def test_python_effective_limits_get_a_rate():
    parsed = parse("time: 1s\nmemory: 256m\n", {"1.in", "1.out"})
    time_limit, memory_limit = effective_limits(parsed, parsed.cases[0], "python3")
    assert time_limit >= 2000
    assert memory_limit >= 524288


def test_update_limits_preserves_other_keys():
    updated = update_config_limits("type: default\ntime: 1s\nmemory: 256m\n", 2000, 524288)
    assert "time: 2s" in updated
    assert "memory: 512m" in updated
    assert "type: default" in updated


def test_default_config_is_parseable():
    parsed = parse(default_judge_config(), {"1.in", "1.out"})
    assert parsed.time_limit_ms == 1000
    assert parsed.memory_limit_kb == 262144
