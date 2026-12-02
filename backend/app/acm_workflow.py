"""Safety net for ACM analysis mode.

The prompt already forbids full code, but a model can still ignore it. This
deterministic post-processing removes fenced code blocks and complete program
entry points from the stored answer so analysis mode never ships a submission.
"""

import re

_FENCED_CODE = re.compile(r"```(?:[a-zA-Z0-9_+#-]+)?\s*.*?```", re.DOTALL)
_COMPLETE_PROGRAM = re.compile(r"\b(?:int\s+main\s*\(|public\s+static\s+void\s+main\s*\(|if\s+__name__\s*==)")


def sanitize_analysis_output(text: str) -> str:
    removed_code = bool(_FENCED_CODE.search(text))
    cleaned = _FENCED_CODE.sub("", text)
    if removed_code or _COMPLETE_PROGRAM.search(cleaned):
        cleaned = _COMPLETE_PROGRAM.sub("", cleaned)
        cleaned = "分析模式不输出完整代码。\n" + cleaned
    return cleaned.strip()
