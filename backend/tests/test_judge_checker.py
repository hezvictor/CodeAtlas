"""Output checker tests."""

from app.judge.checker import compare, normalize_default, normalize_strict


def test_default_checker_ignores_line_endings_and_trailing_spaces():
    assert normalize_default(b"1 2 \r\n3") == "1 2\n3"
    assert compare(b"1 2\n3\n", b"1 2   \n3") == (True, "")


def test_default_checker_reports_first_different_line():
    ok, message = compare("1\n2\n3\n", "1\n9\n3\n")
    assert not ok
    assert "第 2 行" in message
    assert "2" in message and "9" in message


def test_strict_checker_keeps_trailing_spaces():
    assert normalize_strict(b"a \n") == "a \n"
    ok, _ = compare("a \n", "a\n", strict=True)
    assert not ok


def test_strict_checker_normalizes_line_endings_only():
    assert compare("a\nb\n", "a\r\nb\r\n", strict=True) == (True, "")


def test_missing_lines_are_reported():
    ok, message = compare("a\nb\n", "a\n")
    assert not ok
    assert "第 2 行" in message
