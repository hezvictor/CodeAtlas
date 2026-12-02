"""Lexical tokenisation shared by indexing and retrieval.

PostgreSQL's ``simple`` text-search configuration treats a whole run of CJK
characters as a single lexeme, so a Chinese query almost never matches a
Chinese document. We therefore build the indexed text ourselves: every run of
CJK characters becomes overlapping bigrams (single-character runs are kept),
while latin identifiers and numbers are lower-cased and kept verbatim. The same
function runs on the query side, which keeps both sides of the inverted index
consistent.

The strings produced here are only used for lexical search. Embeddings and
prompts keep the original text.
"""

from __future__ import annotations

import re

CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN = re.compile(rf"[{CJK}]+|[A-Za-z0-9][A-Za-z0-9_+#.\-]*")
_CJK_START = re.compile(rf"^[{CJK}]")


def _is_cjk(value: str) -> bool:
    return bool(_CJK_START.match(value))


def tokenize(text: str, *, unique: bool = False, limit: int | None = None) -> list[str]:
    """Split text into lexical tokens used by ``to_tsvector``/``to_tsquery``."""
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _TOKEN.finditer(text or ""):
        value = match.group(0)
        if _is_cjk(value):
            produced = [value] if len(value) == 1 else [value[i : i + 2] for i in range(len(value) - 1)]
        else:
            lowered = value.lower().strip("._-")
            produced = [lowered] if lowered and (len(lowered) >= 2 or lowered.isdigit()) else []
        for token in produced:
            if unique and token in seen:
                continue
            seen.add(token)
            tokens.append(token)
            if limit is not None and len(tokens) >= limit:
                return tokens
    return tokens


def searchable_text(title: str | None, section: str | None, content: str) -> str:
    """Token stream stored in ``document_chunks.search_vector``.

    Document title and section path are prepended so a chunk can be found by the
    heading it belongs to even when the body never repeats the heading.
    """
    parts = [part for part in (title, section, content) if part]
    return " ".join(tokenize("\n".join(parts), unique=True))


def tsquery(text: str, limit: int = 48) -> str:
    """Build an OR query string for ``to_tsquery('simple', ...)``.

    Tokens only contain CJK characters, latin letters, digits and ``_+#.-`` so
    quoting each token is enough to keep the query parser safe.
    """
    tokens = tokenize(text, unique=True, limit=limit)
    return " | ".join(f"'{token}'" for token in tokens)
