"""补充 ``app/judge/config.py`` 的分支与异常测试。

已有 ``test_judge_config.py`` 覆盖了主流程（自动发现、显式 cases、subtasks、
语言别名、默认配置）。本文件专门补齐边界值、非法输入、警告分支和几乎不会
出现在正常配置里的防御性代码。
"""

import pytest

from app.judge.config import (
    CPP,
    PYTHON,
    FormatConfigError,
    NormalizedCase,
    NormalizedSubtask,
    ParsedConfig,
    default_judge_config,
    effective_limits,
    normalize_language_id,
    parse_judge_config,
    parse_memory_kb,
    parse_time_ms,
    parsed_summary,
    update_config_limits,
)

FILES = {"1.in", "1.out", "2.in", "2.out"}
ONE_CASE = {"1.in", "1.out"}


def parse(yaml_text: str, files: set[str] | None = None, **kwargs):
    return parse_judge_config(yaml_text, ONE_CASE if files is None else files, **kwargs)


def test_format_error_as_dict_keeps_location():
    """FormatConfigError.as_dict 会带出消息与行列号，供 API 原样返回。"""
    error = FormatConfigError("bad", field="cases", line=3, column=7)
    assert error.as_dict() == {
        "message": "bad",
        "field": "cases",
        "line": 3,
        "column": 7,
    }
    assert str(error) == "bad"
    assert FormatConfigError("x").as_dict()["field"] is None


def test_case_by_no_finds_configured_case_and_returns_none_for_unknown():
    """ParsedConfig.case_by_no 命中返回对象，未知编号返回 None。"""
    parsed = parse("cases:\n  - input: 1.in\n    output: 1.out\n  - input: 2.in\n    output: 2.out\n", FILES)
    assert parsed.case_by_no(2).input_name == "2.in"
    assert parsed.case_by_no(99) is None


def test_normalize_language_accepts_only_strings():
    """非字符串、未知别名都归一化为 None。"""
    assert normalize_language_id(None) is None
    assert normalize_language_id(123) is None
    assert normalize_language_id("  CCP  ") is None
    assert normalize_language_id(" G++ ") == CPP


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "time must be a number"),
        (False, "time must be a number"),
        ({"seconds": 1}, "time must be a number"),
        ("0ms", "time must be positive"),
        ("61s", "time must not exceed 60s"),
    ],
)
def test_parse_time_rejects_bad_values(value, message):
    """布尔、映射、非正值和超过 60s 的时间都会被拒绝。"""
    with pytest.raises(FormatConfigError, match=message) as info:
        parse_time_ms(value)
    assert info.value.field == "time"


def test_parse_time_accepts_floats_and_boundaries():
    """浮点数按毫秒处理；1ms 与 60s 是合法边界。"""
    assert parse_time_ms(1.9) == 1
    assert parse_time_ms("1ms") == 1
    assert parse_time_ms("60s") == 60000


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "memory must be a number"),
        ({"size": 1}, "memory must be a number"),
        ("1.5gb", "memory must not exceed 512MB"),
        ("abc", "unsupported memory value"),
        ("512k", "memory must be at least 1MB"),
    ],
)
def test_parse_memory_rejects_bad_values(value, message):
    """布尔、映射、非法单位、过小和过大的内存都会被拒绝。"""
    with pytest.raises(FormatConfigError, match=message) as info:
        parse_memory_kb(value)
    assert info.value.field == "memory"


def test_parse_memory_accepts_boundaries_and_units():
    """1MB 与 512MB 是合法边界，gb 单位换算正确。"""
    assert parse_memory_kb("1m") == 1024
    assert parse_memory_kb("512m") == 524288
    assert parse_memory_kb("0.5g") == 524288


def test_filename_safety_checks():
    """filename 必须是单段安全文件名。"""
    with pytest.raises(FormatConfigError, match="non-empty filename"):
        parse("filename: ''\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match="non-empty filename"):
        parse("filename: 123\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match="unsafe filename"):
        parse("filename: ../evil\n", ONE_CASE)


def test_case_file_references_must_exist():
    """cases 引用的测试数据必须在文件清单里。"""
    with pytest.raises(FormatConfigError, match="missing testdata file: nope.in"):
        parse("cases:\n  - input: nope.in\n    output: 1.out\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match="missing testdata file: nope.out"):
        parse("cases:\n  - input: 1.in\n    output: nope.out\n", ONE_CASE)


def test_rate_map_validates_type_and_language():
    """倍率表必须是非负数值映射，未知语言只警告不报错。"""
    with pytest.raises(FormatConfigError, match="must be a mapping") as info:
        parse("time_limit_rate: [1]\n", ONE_CASE)
    assert info.value.field == "time_limit_rate"
    with pytest.raises(FormatConfigError, match="must be a number"):
        parse("time_limit_rate:\n  cpp17: fast\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match="must be positive"):
        parse("memory_limit_rate:\n  cpp17: 0\n", ONE_CASE)
    parsed = parse("time_limit_rate:\n  java: 2\n  cpp17: 3\n", ONE_CASE)
    assert parsed.time_rates == {CPP: 3.0}
    assert any("time_limit_rate" in warning and "java" in warning for warning in parsed.warnings)


def test_language_list_accepts_comma_string_and_warns_unknown():
    """langs 支持逗号分隔字符串，未知语言警告，重复别名去重。"""
    parsed = parse("langs: cpp17, python3, java\n", ONE_CASE)
    assert parsed.languages == [CPP, PYTHON]
    assert any("langs" in warning and "java" in warning for warning in parsed.warnings)

    duplicated = parse("langs: [cpp17, cpp, python3, py3, java]\n", ONE_CASE)
    assert duplicated.languages == [CPP, PYTHON]
    assert any("java" in warning for warning in duplicated.warnings)


def test_language_list_rejects_wrong_type_and_empty_result():
    """langs 类型错误或没有任何受支持语言时报格式错误。"""
    with pytest.raises(FormatConfigError, match="langs must be a list") as info:
        parse("langs: 123\n", ONE_CASE)
    assert info.value.field == "langs"
    with pytest.raises(FormatConfigError, match="does not contain a supported language"):
        parse("langs: [java, rust]\n", ONE_CASE)


def test_auto_detect_input_txt_requires_output_txt():
    """inputN.txt 必须有同名 outputN.txt。"""
    with pytest.raises(FormatConfigError, match="has no matching output1.txt"):
        parse("", {"input1.txt"})


def test_auto_detect_without_any_match_reports_format_error():
    """目录里没有可识别的测试数据时给出明确提示。"""
    with pytest.raises(FormatConfigError, match="no testcases found"):
        parse("", {"readme.md", ".hidden"})


def test_cases_rejects_non_list_and_non_mapping_items():
    """cases 必须是映射列表。"""
    with pytest.raises(FormatConfigError, match="cases must be a non-empty list") as info:
        parse("cases: not-a-list\n", ONE_CASE)
    assert info.value.field == "cases"
    with pytest.raises(FormatConfigError, match=r"cases\[0\] must be a mapping"):
        parse("cases:\n  - just-a-string\n", ONE_CASE)


def test_cases_score_must_be_in_range():
    """单个 case 的 score 必须在 0..100。"""
    with pytest.raises(FormatConfigError, match=r"cases\[0\]\.score must be in 0\.\.100"):
        parse("cases:\n  - input: 1.in\n    output: 1.out\n    score: 101\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"cases\[0\]\.score must be in 0\.\.100"):
        parse("cases:\n  - input: 1.in\n    output: 1.out\n    score: -1\n", ONE_CASE)


def test_subtasks_validation_errors():
    """subtasks 的各类结构错误都会带上具体下标。"""
    with pytest.raises(FormatConfigError, match="subtasks must be a non-empty list"):
        parse("subtasks: not-a-list\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\] must be a mapping"):
        parse("subtasks:\n  - just-a-string\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\]\.score must be a number"):
        parse("subtasks:\n  - score: high\n    cases: [{input: 1.in, output: 1.out}]\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\]\.score must be in 0\.\.100"):
        parse("subtasks:\n  - score: 101\n    cases: [{input: 1.in, output: 1.out}]\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\]\.type must be min/max/sum"):
        parse(
            "subtasks:\n  - score: 10\n    type: median\n    cases: [{input: 1.in, output: 1.out}]\n",
            ONE_CASE,
        )
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\]\.cases must be non-empty"):
        parse("subtasks:\n  - score: 10\n    cases: []\n", ONE_CASE)
    with pytest.raises(FormatConfigError, match=r"subtasks\[0\]\.cases\[0\] must be a mapping"):
        parse("subtasks:\n  - score: 10\n    cases: [just-a-string]\n", ONE_CASE)


def test_subtask_dependencies_must_reference_earlier_subtasks():
    """if 只能引用更早的 subtask，且元素必须是非负整数。"""
    with pytest.raises(FormatConfigError, match=r"\.if must be a list of indices"):
        parse(
            "subtasks:\n  - score: 10\n    if: '0'\n    cases: [{input: 1.in, output: 1.out}]\n",
            ONE_CASE,
        )
    with pytest.raises(FormatConfigError, match=r"\.if must be a list of indices"):
        parse(
            "subtasks:\n  - score: 10\n    if: [-1]\n    cases: [{input: 1.in, output: 1.out}]\n",
            ONE_CASE,
        )
    with pytest.raises(FormatConfigError, match="may only reference earlier subtasks"):
        parse(
            "subtasks:\n  - score: 10\n    if: [0]\n    cases: [{input: 1.in, output: 1.out}]\n",
            ONE_CASE,
        )
    with pytest.raises(FormatConfigError, match="may only reference earlier subtasks"):
        parse(
            """
subtasks:
  - score: 10
    cases: [{input: 1.in, output: 1.out}]
  - score: 20
    if: [1]
    cases: [{input: 2.in, output: 2.out}]
""",
            FILES,
        )


def test_subtask_cases_inherit_limits_and_split_score():
    """subtask 内的 case 继承 subtask 的时间/内存，并把分值均分（向下取整）。"""
    parsed = parse(
        """
subtasks:
  - score: 10
    type: sum
    time: 2s
    memory: 128m
    cases:
      - input: 1.in
        output: 1.out
      - input: 2.in
        output: 2.out
""",
        FILES,
    )
    assert [case.score for case in parsed.cases] == [5, 5]
    assert all(case.time_limit_ms == 2000 for case in parsed.cases)
    assert all(case.memory_limit_kb == 131072 for case in parsed.cases)
    assert [case.subtask_id for case in parsed.cases] == [0, 0]
    assert parsed.total_score == 10


def test_invalid_yaml_reports_line_and_column():
    """YAML 语法错误会附带问题所在行列。"""
    with pytest.raises(FormatConfigError, match="invalid YAML") as info:
        parse("time: [unclosed\n", ONE_CASE)
    assert info.value.line is not None
    assert info.value.column is not None


def test_config_must_be_a_mapping():
    """顶层不是映射时直接拒绝。"""
    with pytest.raises(FormatConfigError, match="must be a mapping"):
        parse("just-a-string\n", ONE_CASE)


def test_filename_is_stripped_of_in_and_out_suffixes():
    """filename 允许写成 foo.in / foo.out，最终只保留主干。"""
    assert parse("filename: data.in\n", ONE_CASE).filename == "data"
    assert parse("filename: data.out\n", ONE_CASE).filename == "data"
    with pytest.raises(FormatConfigError, match="filename must not be empty"):
        parse("filename: .in\n", ONE_CASE)


def test_unsupported_extra_file_keys_are_warnings():
    """user_extra_files 等键尚未支持，只产生警告而不是错误。"""
    parsed = parse(
        "user_extra_files: [a.txt]\njudge_extra_files: [b.txt]\nmulti_pass: true\n",
        ONE_CASE,
    )
    assert len(parsed.warnings) == 3
    assert all("not supported yet" in warning for warning in parsed.warnings)


def test_cases_take_precedence_over_subtasks_with_warning():
    """cases 与 subtasks 同时出现时 cases 生效并给出警告。"""
    parsed = parse(
        """
cases:
  - input: 1.in
    output: 1.out
    score: 100
subtasks:
  - score: 10
    cases: [{input: 2.in, output: 2.out}]
""",
        FILES,
    )
    assert len(parsed.cases) == 1
    assert parsed.subtasks == []
    assert any("take precedence" in warning for warning in parsed.warnings)


def test_too_many_cases_and_total_time_limit():
    """用例数上限与总时间上限都会触发格式错误。"""
    with pytest.raises(FormatConfigError, match="too many testcases: 2"):
        parse("", FILES, max_cases=1)
    with pytest.raises(FormatConfigError, match="total time limit exceeds 1s") as info:
        parse(
            "cases:\n  - input: 1.in\n    output: 1.out\n    time: 1s\n  - input: 2.in\n    output: 2.out\n    time: 1s\n",
            FILES,
            total_time_limit_seconds=1,
        )
    assert info.value.field == "time"


def test_split_scores_distribute_remainder_to_last_case():
    """自动分配分数时整除余数全部给最后一个用例。"""
    parsed = parse("", {"1.in", "1.out", "2.in", "2.out", "3.in", "3.out"})
    assert [case.score for case in parsed.cases] == [33, 33, 34]


def test_update_limits_rejects_invalid_yaml_and_non_mapping():
    """update_config_limits 对坏 YAML / 非映射给出格式错误。"""
    with pytest.raises(FormatConfigError, match="invalid YAML"):
        update_config_limits("time: [unclosed\n", 1000, 262144)
    with pytest.raises(FormatConfigError, match="must be a mapping"):
        update_config_limits("just-a-string\n", 1000, 262144)


def test_update_limits_rewrites_time_and_memory():
    """update_config_limits 按毫秒/KB 重新写回 time/memory。"""
    updated = update_config_limits("type: default\ntime: 1s\nmemory: 256m\n", 1500, 65536)
    parsed = parse(updated, ONE_CASE)
    assert parsed.time_limit_ms == 1500
    assert parsed.memory_limit_kb == 65536


def test_default_judge_config_round_trip_boundaries():
    """default_judge_config 对非整秒与最小内存做合理格式化。"""
    text = default_judge_config(1500, 1024)
    assert "time: 1.5s" in text
    assert "memory: 1m" in text
    assert parse(text, ONE_CASE).time_limit_ms == 1500


def test_parsed_summary_is_json_friendly():
    """parsed_summary 输出前端可直接消费的纯数据。"""
    parsed = parse(
        "filename: data\ntime: 1s\nmemory: 128m\ncases:\n  - input: 1.in\n    output: 1.out\n    score: 100\n",
        ONE_CASE,
    )
    summary = parsed_summary(parsed)
    assert summary["type"] == "default"
    assert summary["time_limit_ms"] == 1000
    assert summary["memory_limit_kb"] == 131072
    assert summary["checker_type"] == "default"
    assert summary["filename"] == "data"
    assert summary["cases"][0]["input"] == "1.in"
    assert summary["cases"][0]["score"] == 100
    assert summary["subtasks"] == []
    assert summary["languages"] == [CPP, PYTHON]
    assert summary["total_score"] == 100


def test_effective_limits_honours_rates_and_floor():
    """倍率向上取整，并保证 Python 至少 2 倍、内存至少 1MB。"""
    parsed = ParsedConfig(
        type="default",
        time_limit_ms=1000,
        memory_limit_kb=1024,
        filename=None,
        checker_type="default",
        cases=[],
        subtasks=[],
        languages=[CPP, PYTHON],
        time_rates={CPP: 0.5},
        memory_rates={CPP: 0.1},
    )
    case = NormalizedCase(1, "1.in", "1.out", 1001, 1024, 100)
    assert effective_limits(parsed, case, CPP) == (501, 1024)
    time_limit, memory_limit = effective_limits(parsed, case, PYTHON)
    assert time_limit == max(1, 2002)
    assert memory_limit >= 2048


def test_subtask_aggregate_defaults_to_min():
    """未写 type 时聚合方式默认是 min。"""
    parsed = parse(
        "subtasks:\n  - score: 10\n    cases: [{input: 1.in, output: 1.out}]\n", ONE_CASE
    )
    assert parsed.subtasks[0].aggregate == "min"
    assert parsed.subtasks[0].depends_on == []
    assert parsed.subtasks[0].case_numbers == [1]


def test_normalized_case_defaults_subtask_id_none():
    """自动发现的 case 不属于任何 subtask。"""
    parsed = parse("", ONE_CASE)
    assert parsed.cases[0].subtask_id is None
    assert isinstance(parsed.cases[0], NormalizedCase)
    assert isinstance(parsed.raw, dict)


def test_parse_time_rejects_unknown_unit():
    """时间字符串必须带 ms/s 单位。"""
    with pytest.raises(FormatConfigError, match="unsupported time value") as info:
        parse_time_ms("2m")
    assert info.value.field == "time"


def test_parse_memory_accepts_bare_number_as_mb():
    """裸数字按 MB 解释。"""
    assert parse_memory_kb(128) == 131072


def test_auto_detect_prefers_out_then_falls_back_to_ans():
    """编号用例优先匹配 .out，缺失时回退 .ans；两者都没有才报错。"""
    parsed = parse("", {"a1.in", "a1.ans"})
    assert parsed.cases[0].output_name == "a1.ans"
    with pytest.raises(FormatConfigError, match="has no matching .out/.ans file"):
        parse("", {"b1.in"})


def test_auto_detect_input_txt_pairs():
    """inputN.txt 与 outputN.txt 成对识别。"""
    parsed = parse("", {"input3.txt", "output3.txt"})
    assert parsed.cases[0].input_name == "input3.txt"
    assert parsed.cases[0].output_name == "output3.txt"


def test_problem_type_and_checker_guards():
    """interactor/checker/type/checker_type 的非法取值逐个拒绝。"""
    with pytest.raises(FormatConfigError, match="interactive problems are not supported") as info:
        parse("interactor: int.cc\n", ONE_CASE)
    assert info.value.field == "interactor"
    with pytest.raises(FormatConfigError, match="special judge") as info:
        parse("checker: chk.cc\n", ONE_CASE)
    assert info.value.field == "checker"
    with pytest.raises(FormatConfigError, match="unsupported problem type: interactive") as info:
        parse("type: interactive\n", ONE_CASE)
    assert info.value.field == "type"
    with pytest.raises(FormatConfigError, match="unsupported checker_type: testlib") as info:
        parse("checker_type: testlib\n", ONE_CASE)
    assert info.value.field == "checker_type"
    assert parse("checker_type: strict\n", ONE_CASE).checker_type == "strict"


def test_allow_empty_before_testdata_upload():
    """allow_empty 允许题目还没有任何测试数据，并记录一条警告。"""
    parsed = parse("type: default\ntime: 1s\nmemory: 256m\n", set(), allow_empty=True)
    assert parsed.cases == []
    assert parsed.subtasks == []
    assert any("尚未上传测试数据" in warning for warning in parsed.warnings)
    with pytest.raises(FormatConfigError, match="no testcases configured"):
        parse("", set(), allow_empty=False)


def test_subtask_dataclass_defaults():
    """NormalizedSubtask 默认依赖与用例列表为空。"""
    subtask = NormalizedSubtask(
        index=0, score=100, aggregate="min", time_limit_ms=1000, memory_limit_kb=262144
    )
    assert subtask.depends_on == []
    assert subtask.case_numbers == []
