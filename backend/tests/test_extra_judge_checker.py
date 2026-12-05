"""补充 ``app/judge/checker.py`` 的截断与兜底分支测试。"""

from app.judge import checker
from app.judge.checker import _clip, compare, diff_message


def test_clip_truncates_long_differences():
    """超长行会被截断并追加省略号，避免把整行输出灌进 SSE。"""
    long_line = "x" * 400
    assert _clip(long_line) == "x" * 300 + "…"
    assert _clip("short") == "short"
    assert _clip("a\nb") == "a\\nb"


def test_diff_message_reports_long_line_with_ellipsis():
    """实际不一致的长行在 diff 消息里被截断。"""
    expected = "a" * 400
    actual = "b" * 400
    ok, message = compare(expected, actual)
    assert not ok
    assert "第 1 行不一致" in message
    assert "…" in message
    assert len(message) < 800


def test_diff_message_fallback_when_texts_compare_equal_line_by_line():
    """逐行比较完全一致时返回兜底文案（防御性分支）。"""
    assert diff_message("same", "same") == "输出不一致"


def test_diff_message_fallback_is_clipped_by_max_chars(monkeypatch):
    """兜底文案理论上也可能超过长度上限，此时按上限截断。"""
    monkeypatch.setattr(checker, "_MAX_DIFF_CHARS", 1)
    assert diff_message("same", "same") == "输"
