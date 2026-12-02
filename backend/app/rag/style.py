"""Deterministic code-style extraction from the user's own code bucket.

The card is advisory context for ACM solution answers. It never calls a model,
so it adds no latency and no cost, and it is fully unit-testable.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

_LANGUAGES = {
    ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".h": "C/C++", ".c": "C",
    ".java": "Java", ".py": "Python",
}
_INCLUDE = re.compile(r"^\s*#include\s*[<\"]([^>\"]+)[>\"]", re.MULTILINE)
_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.MULTILINE)
_DEFINE = re.compile(r"^\s*#define\s+([A-Za-z_]\w*)", re.MULTILINE)
_TYPEDEF = re.compile(r"^\s*typedef\b[^;]*\b([A-Za-z_]\w*)\s*;", re.MULTILINE)
_IDENTIFIER = re.compile(r"\b[a-z][A-Za-z0-9_]{2,}\b")
_CJK_TEXT = re.compile(r"[\u4e00-\u9fff]")
_COMMENT_LINE = re.compile(r"^\s*(?://|/\*|\*|#)")

_IO_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("scanf/printf", re.compile(r"\b(?:scanf|printf)\s*\(")),
    ("cin/cout", re.compile(r"\b(?:cin|cout)\s*(?:>>|<<)")),
    ("关闭流同步", re.compile(r"sync_with_stdio")),
    ("BufferedReader", re.compile(r"\bBufferedReader\b")),
    ("sys.stdin", re.compile(r"sys\.stdin")),
    ("input()", re.compile(r"\binput\s*\(\)")),
    ("endl", re.compile(r"\bendl\b")),
]

_STRUCTURES: list[tuple[str, re.Pattern[str]]] = [
    ("using namespace std;", re.compile(r"using\s+namespace\s+std\s*;")),
    ("solve() 入口", re.compile(r"\bsolve\s*\(")),
    ("int main(", re.compile(r"\bint\s+main\s*\(")),
    ("public static void main", re.compile(r"public\s+static\s+void\s+main")),
    ("if __name__ == '__main__'", re.compile(r"if\s+__name__\s*==")),
]


@dataclass(slots=True)
class CodeSample:
    filename: str
    extension: str
    content: str


@dataclass(slots=True)
class StyleCard:
    samples: int = 0
    languages: list[tuple[str, int]] = field(default_factory=list)
    headers: list[tuple[str, int]] = field(default_factory=list)
    io: list[tuple[str, int]] = field(default_factory=list)
    macros: list[str] = field(default_factory=list)
    comments: str = ""
    comment_ratio: float = 0.0
    naming: str = ""
    indentation: str = ""
    structure: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.samples == 0

    def render(self) -> str:
        if self.empty:
            return ""
        lines = [f"选手代码风格（统计自你的 {self.samples} 份历史代码，仅作写法参考）："]
        if self.languages:
            lines.append("语言：" + "、".join(f"{name} {count} 份" for name, count in self.languages))
        if self.headers:
            lines.append("头文件/导入：" + "、".join(f"{name}（{count}）" for name, count in self.headers[:6]))
        if self.io:
            lines.append("输入输出：" + "、".join(f"{name} {count} 次" for name, count in self.io[:4]))
        if self.macros:
            lines.append("宏与类型：" + "、".join(self.macros[:6]))
        if self.comments:
            lines.append(self.comments)
        if self.naming:
            lines.append(f"命名：{self.naming}")
        if self.indentation:
            lines.append(f"缩进：{self.indentation}")
        if self.structure:
            lines.append("结构：" + "、".join(self.structure))
        return "\n".join(lines)


def build_style_card(samples: list[CodeSample]) -> StyleCard:
    if not samples:
        return StyleCard()
    languages: Counter[str] = Counter()
    headers: Counter[str] = Counter()
    io: Counter[str] = Counter()
    macros: Counter[str] = Counter()
    structures: Counter[str] = set()
    comment_lines = 0
    total_lines = 0
    cjk_comments = 0
    ascii_comments = 0
    snake = camel = 0
    tabs = spaces_two = spaces_four = 0
    for sample in samples:
        language = _LANGUAGES.get(sample.extension.lower())
        if language:
            languages[language] += 1
        for match in _INCLUDE.finditer(sample.content):
            headers[match.group(1)] += 1
        for match in _IMPORT.finditer(sample.content):
            headers[match.group(1) or match.group(2)] += 1
        for match in _DEFINE.finditer(sample.content):
            macros[match.group(1)] += 1
        for match in _TYPEDEF.finditer(sample.content):
            macros[match.group(1)] += 1
        for label, pattern in _IO_PATTERNS:
            found = len(pattern.findall(sample.content))
            if found:
                io[label] += found
        for label, pattern in _STRUCTURES:
            if pattern.search(sample.content):
                structures.add(label)
        lines = sample.content.splitlines()
        total_lines += len(lines)
        is_python = sample.extension.lower() == ".py"
        comment_text: list[str] = []
        for line in lines:
            stripped = line.strip()
            comment_start = stripped.startswith("//") or (is_python and stripped.startswith("#"))
            if comment_start or _COMMENT_LINE.match(stripped):
                comment_lines += 1
                comment_text.append(stripped)
            if stripped.startswith("\t"):
                tabs += 1
            elif stripped.startswith("    "):
                spaces_four += 1
            elif stripped.startswith("  "):
                spaces_two += 1
        body = "\n".join(comment_text)
        cjk_comments += len(_CJK_TEXT.findall(body))
        ascii_comments += len(re.findall(r"[A-Za-z]", body))
        for identifier in _IDENTIFIER.findall(sample.content):
            if "_" in identifier:
                snake += 1
            elif any(character.isupper() for character in identifier):
                camel += 1
    ratio = comment_lines / total_lines if total_lines else 0.0
    if cjk_comments > ascii_comments * 2:
        comment_language = "注释以中文为主"
    elif ascii_comments > cjk_comments * 2:
        comment_language = "注释以英文为主"
    elif cjk_comments or ascii_comments:
        comment_language = "注释中英混用"
    else:
        comment_language = "注释较少"
    comments = f"注释：{comment_language}，注释行占比约 {ratio * 100:.0f}%"
    naming = "snake_case 变量为主" if snake > camel * 1.5 else "camelCase 变量为主" if camel > snake * 1.5 else "snake_case 与 camelCase 混用"
    if tabs > max(spaces_four, spaces_two):
        indentation = "Tab 缩进"
    elif spaces_four >= spaces_two:
        indentation = "4 空格缩进"
    else:
        indentation = "2 空格缩进"
    return StyleCard(
        samples=len(samples),
        languages=languages.most_common(),
        headers=headers.most_common(8),
        io=io.most_common(),
        macros=[name for name, _count in macros.most_common(8)],
        comments=comments,
        comment_ratio=ratio,
        naming=naming,
        indentation=indentation,
        structure=sorted(structures),
    )
