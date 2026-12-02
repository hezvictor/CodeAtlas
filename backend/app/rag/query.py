"""Construct retrieval queries from the user turn, the referenced problem and history."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..models import Problem

_TERM = re.compile(r"[A-Za-z][A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}")


def extract_terms(text: str, limit: int = 12) -> list[str]:
    terms: list[str] = []
    for term in _TERM.findall(text or ""):
        if term not in terms:
            terms.append(term)
        if len(terms) >= limit:
            break
    return terms


def _problem_hint(problem: Problem) -> str:
    tags = "、".join(problem.tags or [])
    return f"题目标题：{problem.title}\n题目标签：{tags}\n难度：{problem.difficulty}"


def build_queries(content: str, problem: Problem | None = None, history: list[dict] | None = None) -> list[str]:
    """Return at most two retrieval queries, ordered from literal to enriched."""
    base = (content or "").strip()
    if not base:
        return []
    enriched = base
    if problem is not None:
        enriched = f"{enriched}\n{_problem_hint(problem)}"
    if len(base) < 24 and history:
        last_user = next((item for item in reversed(history) if item.get("role") == "user"), None)
        terms = extract_terms(str(last_user.get("content", "")) if last_user else "")
        if terms:
            enriched = f"{enriched}\n{' '.join(terms)}"
    queries = [base]
    if enriched.strip() != base:
        queries.append(enriched)
    return queries[:2]


def fallback_queries(content: str, problem: Problem | None = None) -> list[str]:
    """Query used when the literal one returns nothing: the problem itself."""
    if problem is None:
        return []
    statement = (problem.statement or "")[:300]
    tags = "、".join(problem.tags or [])
    return [f"题目标题：{problem.title}\n题目标签：{tags}\n{statement}"]
