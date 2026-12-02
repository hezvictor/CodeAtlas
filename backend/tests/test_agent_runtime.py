"""Agent runtime pure-logic tests after removing tool calling.

Covers context budgeting, the single model node, retries, budget/stop handling,
context trimming, retrieval fusion and query rewriting. No database or network
access is required.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.agent.budget import check_context_capacity
from app.agent.graph import AgentRuntime, build_graph, model_node
from app.retrieval import RankedChunk, rerank_chunks_async, rrf_merge
from app.services.context_budget import trim_history, trim_retrieved_chunks


def make_chunk(content="内容", *, score=0.0):
    return RankedChunk(chunk_id=uuid.uuid4(), content=content, score=score)


class StubProvider:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def complete(self, messages, model, *, stop_event=None):
        self.calls.append({"messages": list(messages), "model": model})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def build_harness(provider, *, messages=None, capacity=100_000, max_models=4,
                  reserve_model=None, counts=None, stop_event=None):
    box = {"ctx": {"messages": list(messages if messages is not None else [{"role": "user", "content": "问题"}]),
                   "files": [], "chunks": {}}}
    events = []

    async def load():
        return box["ctx"]

    async def save(value):
        box["ctx"] = value

    async def emit(name, data):
        events.append((name, data))

    runtime = AgentRuntime(
        provider=provider,
        model="stub-model",
        load=load,
        save=save,
        emit=emit,
        capacity=capacity,
        stop_event=stop_event or asyncio.Event(),
        max_models=max_models,
        reserve_model=reserve_model,
        counts=counts,
    )
    return SimpleNamespace(runtime=runtime, box=box, events=events)


def node_context(runtime):
    return SimpleNamespace(context=runtime)


INITIAL_STATE = {"model_calls": 0, "done": False}


def budget_upper_bound(messages):
    return len(json.dumps(messages, ensure_ascii=False).encode()) + 64 * len(messages)


# --------------------------------------------------------------------------- #
# Context budget
# --------------------------------------------------------------------------- #
def test_check_context_capacity_allows_unknown_capacity():
    check_context_capacity([{"role": "user", "content": "x" * 100_000}], None)


def test_check_context_capacity_accepts_exact_boundary_and_rejects_one_byte_over():
    messages = [{"role": "user", "content": "你好世界"}, {"role": "assistant", "content": "回答"}]
    upper = budget_upper_bound(messages)
    check_context_capacity(messages, upper + 4096)
    check_context_capacity(messages, upper, reserve=0)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, upper + 4095)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, upper - 1, reserve=0)


def test_check_context_capacity_counts_utf8_bytes():
    messages = [{"role": "user", "content": "你" * 100}]
    # 按字符（100）而不是 UTF-8 字节（300）估算会误放行，这里确认实现按字节拒绝。
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, 100 + 64 + 4096)


def test_check_context_capacity_accounts_for_empty_payloads():
    upper = budget_upper_bound([])
    check_context_capacity([], upper + 4096)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity([], upper + 4095)


# --------------------------------------------------------------------------- #
# Single model node
# --------------------------------------------------------------------------- #
async def test_model_node_calls_provider_once_and_stores_answer():
    provider = StubProvider(["最终答案"])
    harness = build_harness(provider)

    result = await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert result == {"model_calls": 1, "done": True}
    assert harness.box["ctx"]["answer"] == "最终答案"
    assert harness.box["ctx"]["messages"][-1] == {"role": "assistant", "content": "最终答案"}
    assert [name for name, _ in harness.events] == ["model.started", "model.completed"]
    assert provider.calls[0]["model"] == "stub-model"


async def test_model_node_stops_at_model_budget_without_calling_provider():
    provider = StubProvider([])
    harness = build_harness(provider, max_models=1)

    result = await model_node({"model_calls": 1, "done": False}, node_context(harness.runtime))

    assert result == {"done": True}
    assert "预算" in harness.box["ctx"]["answer"]
    assert provider.calls == []


async def test_model_node_raises_when_stop_event_is_set():
    harness = build_harness(StubProvider([]))
    harness.runtime.stop_event.set()
    with pytest.raises(asyncio.CancelledError):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))


async def test_model_node_wraps_provider_failure():
    harness = build_harness(StubProvider([ValueError("bad response")]))
    with pytest.raises(RuntimeError, match="MODEL_REQUEST_FAILED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))


async def test_model_node_retries_transient_provider_error():
    provider = StubProvider([httpx.ConnectError("offline"), "恢复"])
    harness = build_harness(provider)

    result = await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert result == {"model_calls": 2, "done": True}
    assert harness.box["ctx"]["answer"] == "恢复"
    assert [name for name, _ in harness.events] == [
        "model.started", "model.retrying", "model.started", "model.completed",
    ]


async def test_model_node_does_not_retry_when_budget_is_exhausted():
    provider = StubProvider([httpx.ConnectError("offline")])
    harness = build_harness(provider, max_models=1)
    with pytest.raises(RuntimeError, match="MODEL_REQUEST_FAILED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))
    assert len(provider.calls) == 1


async def test_model_node_enforces_context_capacity():
    harness = build_harness(StubProvider(["ok"]), capacity=10)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))


async def test_graph_runs_the_single_model_node():
    provider = StubProvider(["图答案"])
    harness = build_harness(provider)
    graph = build_graph(None)

    result = await graph.ainvoke(dict(INITIAL_STATE), context=harness.runtime)

    assert result["done"] is True
    assert harness.box["ctx"]["answer"] == "图答案"
    assert len(provider.calls) == 1


# --------------------------------------------------------------------------- #
# Context trimming / retrieval helpers
# --------------------------------------------------------------------------- #
def test_trim_history_keeps_newest_messages_within_limits():
    history = [
        {"role": "user", "content": "a" * 10},
        {"role": "assistant", "content": "b" * 10},
        {"role": "user", "content": "c" * 10},
    ]
    assert trim_history(history, max_chars=25, max_messages=10) == history[1:]
    assert trim_history(history, max_chars=100, max_messages=2) == history[1:]


def test_trim_retrieved_chunks_drops_duplicates_and_oversized_items():
    chunks = [make_chunk("a" * 10), make_chunk("b" * 20), make_chunk("a" * 10)]
    assert trim_retrieved_chunks(chunks, max_chars=15, limit=10) == [chunks[0]]


def test_rrf_merge_rewards_items_found_by_both_channels():
    shared = make_chunk("shared")
    keyword = [shared, make_chunk("keyword-only")]
    vector = [shared, make_chunk("vector-only")]
    merged = rrf_merge(keyword, vector, limit=3)
    assert merged[0].chunk_id == shared.chunk_id
    assert len(merged) == 3


async def test_rerank_failure_falls_back_to_rrf_result():
    chunks = [make_chunk("a"), make_chunk("b")]

    async def broken(_query, _chunks):
        raise RuntimeError("provider down")

    assert await rerank_chunks_async("q", chunks, broken) == chunks
