"""Remove leaked tool-protocol markup from a model's final text.

Some OpenAI-compatible providers echo DeepSeek's internal DSML tool syntax as
plain assistant content when a tool loop ends. That text must never be stored
as the user-facing answer.
"""

from __future__ import annotations

import re

_TOOL_MARKUP = re.compile(r"<[^>]*(?:DSML|tool[▁_ -]?calls?|function[▁_ -]?calls?)[^>]*>.*$",
                          re.IGNORECASE | re.DOTALL)


def strip_tool_markup(value: str) -> str:
    text = value or ""
    if "DSML" not in text and "tool" not in text.lower() and "<|" not in text:
        return text.strip()
    return _TOOL_MARKUP.sub("", text).strip()
