"""Output comparison for the default and strict checkers."""

from __future__ import annotations

_MAX_DIFF_CHARS = 1200


def _text(data: bytes | str) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def normalize_default(data: bytes | str) -> str:
    """Ignore line-ending differences, trailing spaces and trailing blank lines."""
    text = _text(data).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip(" \t") for line in text.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def normalize_strict(data: bytes | str) -> str:
    """Only normalize line endings; every other byte must match."""
    return _text(data).replace("\r\n", "\n").replace("\r", "\n")


def _clip(value: str, limit: int = 300) -> str:
    value = value.replace("\n", "\\n")
    if len(value) <= limit:
        return value
    return value[:limit] + "…"


def diff_message(expected: str, actual: str) -> str:
    expected_lines = expected.split("\n")
    actual_lines = actual.split("\n")
    for index in range(max(len(expected_lines), len(actual_lines))):
        expected_line = expected_lines[index] if index < len(expected_lines) else "<missing>"
        actual_line = actual_lines[index] if index < len(actual_lines) else "<missing>"
        if expected_line != actual_line:
            return (
                f"第 {index + 1} 行不一致：期望 {_clip(expected_line)}，"
                f"实际 {_clip(actual_line)}"
            )
    message = "输出不一致"
    if len(message) > _MAX_DIFF_CHARS:
        return message[:_MAX_DIFF_CHARS]
    return message


def compare(expected: bytes | str, actual: bytes | str, *, strict: bool = False) -> tuple[bool, str]:
    if strict:
        expected_text = normalize_strict(expected)
        actual_text = normalize_strict(actual)
    else:
        expected_text = normalize_default(expected)
        actual_text = normalize_default(actual)
    if expected_text == actual_text:
        return True, ""
    return False, diff_message(expected_text, actual_text)
