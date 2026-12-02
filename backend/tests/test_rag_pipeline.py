"""Pure-logic tests for the RAG pipeline (no database, Redis or provider)."""

import uuid
from types import SimpleNamespace

import pytest

from app.rag import pools
from app.rag.assemble import compose_messages
from app.rag.query import build_queries, extract_terms, fallback_queries
from app.rag.retrieve import limit_per_document, retrieve_pool
from app.rag.style import CodeSample, build_style_card
from app.rag.tokenizer import searchable_text, tokenize, tsquery
from app.retrieval import RankedChunk


def chunk(content, *, document_id=None, score=1.0):
    return RankedChunk(chunk_id=uuid.uuid4(), content=content, score=score, document_id=document_id)


# --------------------------------------------------------------------------- #
# Tokenizer
# --------------------------------------------------------------------------- #
def test_cjk_runs_become_overlapping_bigrams():
    assert tokenize("二分查找") == ["二分", "分查", "查找"]


def test_single_cjk_character_is_kept():
    assert tokenize("栈") == ["栈"]


def test_latin_identifiers_are_lowercased_and_short_tokens_dropped():
    assert tokenize("Dijkstra SPFA a") == ["dijkstra", "spfa"]


def test_mixed_text_keeps_both_sides():
    tokens = tokenize("用Dijkstra算法求最短路")
    assert "dijkstra" in tokens
    assert "算法" in tokens
    assert "最短路" not in tokens  # 3 字 → 两个 bigram
    assert "短路" in tokens


def test_unique_mode_deduplicates_preserving_order():
    assert tokenize("栈 栈 队列 队列", unique=True) == ["栈", "队列"]


def test_limit_stops_tokenization():
    assert len(tokenize("一二三四五六七八", limit=3)) == 3


def test_searchable_text_prepends_title_and_section():
    text = searchable_text("二分笔记", "查找/边界", "循环不变式")
    assert "二分" in text and "查找" in text and "循环" in text


def test_tsquery_is_an_or_query_of_quoted_tokens():
    query = tsquery("二分 查找")
    assert query == "'二分' | '查找'"


def test_tsquery_drops_punctuation_only_input():
    assert tsquery("!!!???") == ""


# --------------------------------------------------------------------------- #
# Query construction
# --------------------------------------------------------------------------- #
def problem(**overrides):
    base = dict(
        title="最短路径", tags=["图论", "最短路"], difficulty="medium",
        statement="给定有向带权图，求单源最短路。" * 10,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_build_queries_without_problem_returns_literal_query():
    assert build_queries("怎么优化这段代码") == ["怎么优化这段代码"]


def test_build_queries_appends_problem_hint():
    queries = build_queries("这题怎么做", problem())
    assert len(queries) == 2
    assert "最短路径" in queries[1]
    assert "图论" in queries[1]


def test_build_queries_adds_history_terms_for_short_questions():
    history = [{"role": "user", "content": "Dijkstra 堆优化怎么写"}, {"role": "assistant", "content": "先建图"}]
    queries = build_queries("那 SPFA 呢", history=history)
    assert len(queries) == 2
    assert "Dijkstra" in queries[1]
    assert "先建图" not in queries[1]


def test_build_queries_is_capped_at_two():
    queries = build_queries("短问题", problem(), [{"role": "user", "content": "历史关键词"}])
    assert len(queries) == 2


def test_fallback_queries_use_problem_statement():
    fallback = fallback_queries("这题", problem())
    assert len(fallback) == 1
    assert "最短路径" in fallback[0]
    assert len(fallback[0]) < 400
    assert fallback_queries("这题") == []


def test_extract_terms_is_bounded_and_deduplicated():
    terms = extract_terms("二分 二分 查找 线段树 动态规划", limit=3)
    assert terms == ["二分", "查找", "线段树"]


# --------------------------------------------------------------------------- #
# Style card
# --------------------------------------------------------------------------- #
CPP = """#include <bits/stdc++.h>
#define rep(i,a,b) for(int i=(a);i<(b);++i)
typedef long long ll;
using namespace std;
// 单源最短路
int main(){ int n; scanf("%d",&n); printf("%d",n); return 0; }
"""

PYTHON = """import sys
# 读取输入
n = int(sys.stdin.readline())
if __name__ == "__main__":
    print(n)
"""


def test_style_card_extracts_cpp_habits():
    card = build_style_card([CodeSample("a.cpp", ".cpp", CPP)])
    rendered = card.render()
    assert card.samples == 1
    assert "C++" in rendered
    assert "bits/stdc++.h" in rendered
    assert "scanf/printf" in rendered
    assert "rep" in rendered
    assert "4 空格" in rendered or "Tab" in rendered


def test_style_card_extracts_python_imports_and_io():
    card = build_style_card([CodeSample("b.py", ".py", PYTHON)])
    rendered = card.render()
    assert "Python" in rendered
    assert "sys" in rendered
    assert "sys.stdin" in rendered


def test_style_card_is_empty_without_samples():
    card = build_style_card([])
    assert card.empty
    assert card.render() == ""


# --------------------------------------------------------------------------- #
# Per-document quota
# --------------------------------------------------------------------------- #
def test_limit_per_document_keeps_quota_per_document():
    first, second = uuid.uuid4(), uuid.uuid4()
    chunks = [chunk("a1", document_id=first), chunk("a2", document_id=first), chunk("a3", document_id=first),
              chunk("b1", document_id=second)]
    kept = limit_per_document(chunks, 2)
    assert [item.content for item in kept] == ["a1", "a2", "b1"]


def test_limit_per_document_zero_disables_cap():
    first = uuid.uuid4()
    chunks = [chunk("a1", document_id=first), chunk("a2", document_id=first)]
    assert len(limit_per_document(chunks, 0)) == 2


# --------------------------------------------------------------------------- #
# Pool retrieval and fallback
# --------------------------------------------------------------------------- #
async def test_retrieve_pool_applies_quota_and_limit(monkeypatch):
    first, second = uuid.uuid4(), uuid.uuid4()
    candidates = [chunk("a1", document_id=first), chunk("a2", document_id=first),
                  chunk("a3", document_id=first), chunk("b1", document_id=second)]

    async def fake(*_args, **_kwargs):
        return list(candidates)

    monkeypatch.setattr("app.rag.retrieve.retrieve_chunks", fake)
    outcome = await retrieve_pool(None, uuid.uuid4(), pools.MATERIAL, ["q"], limit=3, candidate_limit=20, per_document=2)
    assert outcome.status == "ok"
    assert [item.content for item in outcome.chunks] == ["a1", "a2", "b1"]
    assert outcome.candidates == 4


async def test_retrieve_pool_falls_back_to_problem_query(monkeypatch):
    calls = []

    async def fake(_session, _user, _kind, query, **kwargs):
        calls.append((query, kwargs.get("reranker")))
        return [] if len(calls) == 1 else [chunk("only", document_id=uuid.uuid4())]

    monkeypatch.setattr("app.rag.retrieve.retrieve_chunks", fake)
    outcome = await retrieve_pool(
        None, uuid.uuid4(), pools.MATERIAL, ["q"], limit=3, candidate_limit=20, per_document=2,
        reranker=lambda query, chunks: chunks, fallback=["题目标题"],
    )
    assert outcome.status == "ok"
    assert outcome.fallback == "problem_query"
    assert calls[0][0] == "q"
    assert calls[1] == ("题目标题", None)


async def test_retrieve_pool_reports_failure(monkeypatch):
    async def fake(*_args, **_kwargs):
        raise RuntimeError("embedding down")

    monkeypatch.setattr("app.rag.retrieve.retrieve_chunks", fake)
    outcome = await retrieve_pool(None, uuid.uuid4(), pools.MATERIAL, ["q"], limit=3, candidate_limit=20, per_document=2)
    assert outcome.status == "failed"
    assert outcome.chunks == []


async def test_retrieve_pool_without_queries_is_no_hit():
    outcome = await retrieve_pool(None, uuid.uuid4(), pools.MATERIAL, [], limit=3, candidate_limit=20, per_document=2)
    assert outcome.status == "no_hit"


# --------------------------------------------------------------------------- #
# Prompt assembly budget
# --------------------------------------------------------------------------- #
def test_compose_messages_drops_old_history_but_keeps_temporary_files():
    history = [{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"}]
    files = [{"text": "临时资料全文"}]
    messages = compose_messages(
        system="系统", history=history, prompt="新问题", files=files, capacity=None,
        max_history_chars=10_000, max_history_messages=10,
    )
    assert messages[0]["role"] == "system"
    assert "临时资料全文" in messages[-1]["content"]
    assert messages[-2]["content"] == "新问题"


def test_compose_messages_trims_until_capacity_fits():
    history = [{"role": "user", "content": "长" * 500}, {"role": "assistant", "content": "答" * 500}]
    messages = compose_messages(
        system="系统", history=history, prompt="新问题", files=[], capacity=5_000,
        max_history_chars=10_000, max_history_messages=10,
    )
    assert len(messages) < 4


def test_compose_messages_rejects_impossible_budget():
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        compose_messages(
            system="系统", history=[], prompt="问题" * 5000, files=[], capacity=5_000,
            max_history_chars=10_000, max_history_messages=10,
        )
