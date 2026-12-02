"""Agent 运行时纯逻辑测试。

覆盖上下文预算、工具调用的参数校验/超时/重试、LangGraph 的轮数与预算收敛、
RRF 融合与 reranker 回退、上下文裁剪边界，以及检索查询改写。
这些用例不访问数据库或真实模型服务，全部使用本地替身。
"""

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.agent.budget import check_context_capacity
from app.agent.graph import AgentRuntime, build_graph, model_node, tools_node
from app.agent.tools import TOOL_SCHEMAS, execute_tool
from app.retrieval import (
    RankedChunk,
    assemble_neighbor_context,
    rerank_chunks,
    rerank_chunks_async,
    rrf_merge,
)
from app.services.context_budget import trim_history, trim_retrieved_chunks
from app.services.query_rewrite import build_retrieval_queries


# --------------------------------------------------------------------------- #
# 共用替身
# --------------------------------------------------------------------------- #
def make_chunk(content="内容", *, score=0.0, ordinal=None, context_content=None):
    """构造一个带随机 chunk_id 的检索切片。"""
    return RankedChunk(
        chunk_id=uuid.uuid4(),
        content=content,
        score=score,
        ordinal=ordinal,
        context_content=context_content,
    )


def make_turn(content=None, tool_calls=None):
    """构造 provider.complete 的返回值（最小可用结构）。"""
    return SimpleNamespace(
        message={"role": "assistant", "content": content}, tool_calls=tool_calls or []
    )


def make_tool_call(call_id="call-1", name="search_knowledge", arguments='{"query": "证据"}'):
    """构造 OpenAI 兼容格式的工具调用。"""
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


class StubProvider:
    """按预设序列返回结果的 chat provider 替身。"""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def complete(self, messages, model, tools=None, stop_event=None):
        self.calls.append({"messages": list(messages), "tools": tools})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def build_harness(
    provider,
    *,
    messages=None,
    capacity=100_000,
    allow_tools=True,
    max_models=4,
    max_tools=4,
    max_rounds=2,
    tool_timeout=5,
    search=None,
    read=None,
    reserve_model=None,
    reserve_tool=None,
    reserve_round=None,
    counts=None,
    stop_event=None,
):
    """组装 AgentRuntime 以及可观察的调用记录。"""
    box = {
        "ctx": {
            "messages": list(messages if messages is not None else [{"role": "user", "content": "问题"}]),
            "files": [],
            "chunks": {},
            "evidence_ids": [],
            "seen_calls": [],
        }
    }
    events = []
    calls = {"search": [], "read": []}

    async def load():
        return box["ctx"]

    async def save(value):
        box["ctx"] = value

    async def emit(name, data):
        events.append((name, data))

    async def default_search(query, limit):
        calls["search"].append((query, limit))
        return {
            "status": "ok",
            "evidence": [{"id": "evidence-1", "text": "片段", "locator": {}}],
        }

    async def default_read(evidence_id, radius):
        calls["read"].append((evidence_id, radius))
        return {"status": "ok", "evidence": [{"id": evidence_id, "text": "片段", "locator": {}}]}

    runtime = AgentRuntime(
        provider=provider,
        model="stub-model",
        load=load,
        save=save,
        emit=emit,
        search=search or default_search,
        read=read or default_read,
        capacity=capacity,
        allow_tools=allow_tools,
        stop_event=stop_event or asyncio.Event(),
        max_models=max_models,
        max_tools=max_tools,
        max_rounds=max_rounds,
        tool_timeout=tool_timeout,
        reserve_model=reserve_model,
        reserve_tool=reserve_tool,
        reserve_round=reserve_round,
        counts=counts,
    )
    return SimpleNamespace(runtime=runtime, box=box, events=events, calls=calls)


def node_context(runtime):
    """把 AgentRuntime 包成 LangGraph Runtime 的最小替身（节点只读 .context）。"""
    return SimpleNamespace(context=runtime)


INITIAL_STATE = {
    "model_calls": 0,
    "tool_calls": 0,
    "tool_rounds": 0,
    "has_tools": False,
    "done": False,
}


def budget_upper_bound(messages, tools):
    """复算实现里的保守字节上界，用于验证边界条件。"""
    return (
        len(json.dumps(messages, ensure_ascii=False).encode())
        + len(json.dumps(tools, ensure_ascii=False).encode())
        + 64 * len(messages)
    )


# --------------------------------------------------------------------------- #
# 上下文预算 check_context_capacity
# --------------------------------------------------------------------------- #
def test_check_context_capacity_allows_unknown_capacity():
    """capacity 未知（None）时不做任何限制，即使消息极大。"""
    check_context_capacity([{"role": "user", "content": "x" * 100_000}], TOOL_SCHEMAS, None)


def test_check_context_capacity_accepts_exact_boundary_and_rejects_one_byte_over():
    """上界恰好等于 capacity-reserve 时放行，再少一个字节就拒绝。"""
    messages = [{"role": "user", "content": "你好世界"}, {"role": "assistant", "content": "回答"}]
    upper = budget_upper_bound(messages, TOOL_SCHEMAS)

    check_context_capacity(messages, TOOL_SCHEMAS, upper + 4096)
    check_context_capacity(messages, TOOL_SCHEMAS, upper, reserve=0)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, TOOL_SCHEMAS, upper + 4095)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, TOOL_SCHEMAS, upper - 1, reserve=0)


def test_check_context_capacity_counts_utf8_bytes_and_tools():
    """中文按 UTF-8 字节计费，工具 schema 与每条消息的固定开销都计入上界。"""
    messages = [{"role": "user", "content": "你" * 100}]
    # 仅消息部分的宽松预算：因为工具 schema 的存在，仍然应被拒绝。
    messages_only = len(json.dumps(messages, ensure_ascii=False).encode()) + 64 * len(messages)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, TOOL_SCHEMAS, messages_only + 4096)

    # 换成按字符（100）而不是字节（300）估算会误放行，这里确认实现按字节拒绝。
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity(messages, [], 100 + 64 + 4096)


def test_check_context_capacity_accounts_for_empty_payloads():
    """消息与工具都为空时，序列化后的 "[]" 与默认预留仍计入预算。"""
    upper = budget_upper_bound([], [])
    check_context_capacity([], [], upper + 4096)
    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        check_context_capacity([], [], upper + 4095)


# --------------------------------------------------------------------------- #
# 工具调用 execute_tool
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("call", "expected_error"),
    [
        ({"id": "c1", "type": "function", "function": {"name": "unknown_tool", "arguments": "{}"}}, "UNKNOWN_TOOL"),
        ({"id": "c1", "type": "retrieval", "function": {"name": "search_knowledge", "arguments": "{}"}}, "UNKNOWN_TOOL"),
        ({"type": "function", "function": {"name": "search_knowledge", "arguments": "{}"}}, "UNKNOWN_TOOL"),
        ({"id": "c1", "type": "function", "function": {"name": "search_knowledge", "arguments": "not-json"}}, "INVALID_ARGUMENTS"),
        ({"id": "c1", "type": "function", "function": {"name": "search_knowledge", "arguments": "{}"}}, "INVALID_ARGUMENTS"),
        (
            {"id": "c1", "type": "function", "function": {"name": "search_knowledge", "arguments": '{"query": "x", "limit": 11}'}},
            "INVALID_ARGUMENTS",
        ),
        (
            {"id": "c1", "type": "function", "function": {"name": "search_knowledge", "arguments": '{"query": "x", "extra": 1}'}},
            "INVALID_ARGUMENTS",
        ),
        (
            {"id": "c1", "type": "function", "function": {"name": "read_knowledge_context", "arguments": '{"evidence_id": "e", "radius": 3}'}},
            "INVALID_ARGUMENTS",
        ),
    ],
)
async def test_execute_tool_rejects_invalid_calls(call, expected_error):
    """未知工具、非 function 类型、缺 id、非法 JSON 与越界参数都被拒绝。"""
    harness = build_harness(StubProvider([]))
    result = await execute_tool(harness.runtime, call, harness.box["ctx"])

    assert result["status"] == "invalid_parameters"
    assert result["evidence"] == []
    assert result["error"] == expected_error
    assert harness.calls["search"] == []
    assert harness.events == []


async def test_execute_tool_detects_repeated_call():
    """完全相同的参数只执行一次，第二次返回 no_progress 且不再发事件。"""
    harness = build_harness(StubProvider([]))
    call = make_tool_call(arguments='{"query": "重复查询", "limit": 3}')

    first = await execute_tool(harness.runtime, call, harness.box["ctx"])
    second = await execute_tool(harness.runtime, call, harness.box["ctx"])

    assert first["status"] == "ok"
    assert second == {"status": "no_progress", "evidence": [], "error": "REPEATED_CALL"}
    assert len(harness.box["ctx"]["seen_calls"]) == 1
    assert harness.calls["search"] == [("重复查询", 3)]
    assert [name for name, _data in harness.events] == ["tool.started", "tool.completed"]


async def test_execute_tool_forbids_evidence_ids_outside_the_run():
    """read 工具只能读取本次运行已返回过的证据 id。"""
    harness = build_harness(StubProvider([]))
    context = harness.box["ctx"]
    context["evidence_ids"] = ["evidence-1"]

    forbidden = await execute_tool(
        harness.runtime,
        make_tool_call(name="read_knowledge_context", arguments='{"evidence_id": "other"}'),
        context,
    )
    assert forbidden == {
        "status": "forbidden",
        "evidence": [],
        "error": "UNAUTHORIZED_EVIDENCE",
    }
    assert harness.calls["read"] == []

    allowed = await execute_tool(
        harness.runtime,
        make_tool_call(name="read_knowledge_context", arguments='{"evidence_id": "evidence-1", "radius": 2}'),
        context,
    )
    assert allowed["status"] == "ok"
    assert harness.calls["read"] == [("evidence-1", 2)]


async def test_execute_tool_rejects_temporary_full_text_as_search_query():
    """把临时资料全文当查询词会被拒绝，只有部分词可以正常检索。"""
    harness = build_harness(StubProvider([]))
    context = harness.box["ctx"]
    context["files"] = [{"text": "AlphaBeta Gamma"}]

    rejected = await execute_tool(
        harness.runtime,
        make_tool_call(arguments='{"query": " AlphaBetaGamma "}'),
        context,
    )
    assert rejected == {
        "status": "invalid_parameters",
        "evidence": [],
        "error": "FULL_FILE_IS_NOT_A_SEARCH_QUERY",
    }
    assert harness.calls["search"] == []

    allowed = await execute_tool(
        harness.runtime, make_tool_call(arguments='{"query": "AlphaBeta"}'), context
    )
    assert allowed["status"] == "ok"


async def test_execute_tool_merges_chunks_and_evidence_ids():
    """成功结果会把 _chunks 收进上下文，并把证据 id 去重累积。"""

    async def search(query, limit):
        return {
            "status": "ok",
            "evidence": [{"id": "evidence-1", "text": "片段"}],
            "_chunks": {"chunk-1": {"content": "片段"}},
        }

    harness = build_harness(StubProvider([]), search=search)
    context = harness.box["ctx"]

    first = await execute_tool(harness.runtime, make_tool_call(), context)
    assert "_chunks" not in first
    assert context["chunks"] == {"chunk-1": {"content": "片段"}}
    assert context["evidence_ids"] == ["evidence-1"]

    second = await execute_tool(
        harness.runtime, make_tool_call(call_id="call-2", arguments='{"query": "另一个"}'), context
    )
    assert second["status"] == "ok"
    assert context["evidence_ids"] == ["evidence-1"]


async def test_execute_tool_reports_no_hit():
    """工具层原样透传检索结果；无命中时 status 为 no_hit。"""

    async def search(query, limit):
        return {"status": "no_hit", "evidence": []}

    harness = build_harness(StubProvider([]), search=search)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result == {"status": "no_hit", "evidence": []}
    completed = [data for name, data in harness.events if name == "tool.completed"]
    assert completed and completed[0]["status"] == "no_hit" and completed[0]["count"] == 0


async def test_execute_tool_times_out():
    """工具执行超过 tool_timeout 时返回 TOOL_TIMEOUT 且不再等待。"""

    async def search(query, limit):
        await asyncio.sleep(0.2)
        return {"status": "ok", "evidence": []}

    harness = build_harness(StubProvider([]), search=search, tool_timeout=0.02)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result == {"status": "timeout", "evidence": [], "error": "TOOL_TIMEOUT"}
    completed = [data for name, data in harness.events if name == "tool.completed"]
    assert completed and completed[0]["status"] == "timeout"


async def test_execute_tool_retries_transient_failure_once():
    """连接错误重试一次，并在重试前扣减工具预算。"""
    attempts = {"count": 0}

    async def search(query, limit):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ConnectionError("boom")
        return {"status": "ok", "evidence": [{"id": "evidence-1", "text": "片段"}]}

    reserve_calls = []

    async def reserve_tool():
        reserve_calls.append("reserve")
        return 1

    harness = build_harness(StubProvider([]), search=search, reserve_tool=reserve_tool)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result["status"] == "ok"
    assert attempts["count"] == 2
    assert reserve_calls == ["reserve"]
    assert [name for name, _data in harness.events] == [
        "tool.started",
        "tool.retrying",
        "tool.completed",
    ]


@pytest.mark.parametrize("status_code", [400, 404])
async def test_execute_tool_does_not_retry_permanent_http_errors(status_code):
    """4xx（非 429）视为永久错误，不重试，直接返回 unavailable。"""
    attempts = {"count": 0}
    request = httpx.Request("POST", "http://provider.invalid/v1/chat")

    async def search(query, limit):
        attempts["count"] += 1
        raise httpx.HTTPStatusError(
            "bad request", request=request, response=httpx.Response(status_code, request=request)
        )

    harness = build_harness(StubProvider([]), search=search)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result == {"status": "unavailable", "evidence": [], "error": "TOOL_UNAVAILABLE"}
    assert attempts["count"] == 1


async def test_execute_tool_retries_rate_limit_then_succeeds():
    """429 属于可重试错误，第二次成功后返回正常结果。"""
    attempts = {"count": 0}
    request = httpx.Request("POST", "http://provider.invalid/v1/chat")

    async def search(query, limit):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.HTTPStatusError(
                "rate limited", request=request, response=httpx.Response(429, request=request)
            )
        return {"status": "ok", "evidence": []}

    harness = build_harness(StubProvider([]), search=search)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result == {"status": "ok", "evidence": []}
    assert attempts["count"] == 2


async def test_execute_tool_gives_up_after_one_retry():
    """两次尝试都失败后返回 unavailable，且只重试一次。"""
    attempts = {"count": 0}

    async def search(query, limit):
        attempts["count"] += 1
        raise ConnectionError("still down")

    harness = build_harness(StubProvider([]), search=search)
    result = await execute_tool(harness.runtime, make_tool_call(), harness.box["ctx"])

    assert result == {"status": "unavailable", "evidence": [], "error": "TOOL_UNAVAILABLE"}
    assert attempts["count"] == 2


# --------------------------------------------------------------------------- #
# LangGraph 编排
# --------------------------------------------------------------------------- #
async def test_graph_converges_within_tool_round_limit():
    """一轮工具调用后模型给出最终答案，图在 max_rounds=1 内收敛。"""
    provider = StubProvider([make_turn(tool_calls=[make_tool_call()]), make_turn("最终答案")])
    harness = build_harness(provider, max_rounds=1)
    graph = build_graph(None)

    result = await graph.ainvoke(
        dict(INITIAL_STATE),
        config={"configurable": {"thread_id": "graph-round-limit"}, "recursion_limit": 12},
        context=harness.runtime,
    )

    assert result == {
        "model_calls": 2,
        "tool_calls": 1,
        "tool_rounds": 1,
        "has_tools": False,
        "done": True,
    }
    assert len(provider.calls) == 2
    assert provider.calls[0]["tools"] == TOOL_SCHEMAS
    assert provider.calls[1]["tools"] is None
    assert harness.calls["search"] == [("证据", 5)]
    assert harness.box["ctx"]["answer"] == "最终答案"
    assert harness.box["ctx"]["evidence_ids"] == ["evidence-1"]
    tool_messages = [item for item in harness.box["ctx"]["messages"] if item.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call-1"
    events = [name for name, _data in harness.events]
    assert events == [
        "model.started",
        "model.completed",
        "tool.started",
        "tool.completed",
        "model.started",
        "model.completed",
    ]


async def test_graph_rejects_tool_calls_when_budget_forbids_tools():
    """模型预算耗尽后不再提供工具，此时仍返回 tool_calls 视为协议错误。"""
    provider = StubProvider([make_turn(tool_calls=[make_tool_call()]), make_turn(tool_calls=[make_tool_call("call-2")])])
    harness = build_harness(provider, max_models=2, max_rounds=5, max_tools=5)
    graph = build_graph(None)

    with pytest.raises(RuntimeError, match="MODEL_TOOL_PROTOCOL_ERROR"):
        await graph.ainvoke(
            dict(INITIAL_STATE),
            config={"configurable": {"thread_id": "graph-protocol"}, "recursion_limit": 12},
            context=harness.runtime,
        )

    assert len(provider.calls) == 2
    assert provider.calls[1]["tools"] is None
    assert len(harness.calls["search"]) == 1


async def test_model_node_stops_at_model_budget():
    """model_calls 达到上限时直接写入预算提示并结束，不再调用 provider。"""
    provider = StubProvider([])
    harness = build_harness(provider, max_models=2)

    result = await model_node({"model_calls": 2, "tool_calls": 0, "tool_rounds": 0}, node_context(harness.runtime))

    assert result == {"done": True, "has_tools": False}
    assert provider.calls == []
    assert "预算" in harness.box["ctx"]["answer"]
    assert harness.events == []


async def test_model_node_raises_when_stop_event_is_set():
    """运行被停止时模型节点立刻抛 CancelledError，不发起请求。"""
    provider = StubProvider([])
    harness = build_harness(provider)
    harness.runtime.stop_event.set()

    with pytest.raises(asyncio.CancelledError):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert provider.calls == []


async def test_model_node_wraps_provider_failure():
    """provider 的非瞬时异常统一映射为 MODEL_REQUEST_FAILED。"""
    provider = StubProvider([ValueError("bad model output")])
    harness = build_harness(provider)

    with pytest.raises(RuntimeError, match="MODEL_REQUEST_FAILED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert len(provider.calls) == 1


async def test_model_node_retries_transient_provider_error():
    """瞬时错误重试一次并继续累计 model_calls。"""
    provider = StubProvider([ConnectionError("blip"), make_turn("恢复后的回答")])
    counts = {"value": 0}

    async def reserve_model():
        counts["value"] += 1
        return counts["value"]

    harness = build_harness(provider, reserve_model=reserve_model)

    result = await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert result == {"model_calls": 2, "has_tools": False, "done": True}
    assert len(provider.calls) == 2
    assert harness.box["ctx"]["answer"] == "恢复后的回答"
    assert [name for name, _data in harness.events] == [
        "model.started",
        "model.retrying",
        "model.started",
        "model.completed",
    ]


async def test_model_node_does_not_retry_when_model_budget_is_exhausted():
    """最后一次模型预算用完后瞬时错误不再重试。"""
    provider = StubProvider([ConnectionError("blip")])
    counts = {"value": 1}

    async def reserve_model():
        counts["value"] += 1
        return counts["value"]

    harness = build_harness(provider, max_models=1, reserve_model=reserve_model)

    with pytest.raises(RuntimeError, match="MODEL_REQUEST_FAILED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert len(provider.calls) == 1


async def test_model_node_enforces_context_capacity():
    """模型调用前先做容量检查，超限时既不调用 provider 也不保存状态。"""
    provider = StubProvider([make_turn("不该被调用")])
    messages = [{"role": "user", "content": "x" * 2000}]
    harness = build_harness(provider, messages=messages, capacity=500)

    with pytest.raises(ValueError, match="CONTEXT_CAPACITY_EXCEEDED"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert provider.calls == []
    assert harness.events == []


async def test_model_node_denies_tools_when_capability_missing():
    """工具能力未验证时不下发 tools；模型仍返回 tool_calls 视为协议错误。"""
    provider = StubProvider([make_turn(tool_calls=[make_tool_call()])])
    harness = build_harness(provider, allow_tools=False)

    with pytest.raises(RuntimeError, match="MODEL_TOOL_PROTOCOL_ERROR"):
        await model_node(dict(INITIAL_STATE), node_context(harness.runtime))

    assert len(provider.calls) == 1
    assert provider.calls[0]["tools"] is None


async def test_tools_node_enforces_tool_budget():
    """工具预算不足时超出的调用以 budget_exceeded 结果回填，不执行工具。"""
    executed = []

    async def search(query, limit):
        executed.append(query)
        return {"status": "ok", "evidence": [{"id": "evidence-1", "text": "片段"}]}

    reserved = {"value": 3}

    async def reserve_tool():
        reserved["value"] += 1
        return reserved["value"]

    harness = build_harness(StubProvider([]), search=search, max_tools=4, reserve_tool=reserve_tool)
    context = harness.box["ctx"]
    context["pending_calls"] = [make_tool_call("call-1"), make_tool_call("call-2", arguments='{"query": "第二"}')]

    result = await tools_node(
        {"tool_calls": 3, "tool_rounds": 0}, node_context(harness.runtime)
    )

    assert result == {"tool_calls": 4, "tool_rounds": 1, "has_tools": False}
    assert executed == ["证据"]
    tool_messages = [item for item in context["messages"] if item.get("role") == "tool"]
    assert [item["tool_call_id"] for item in tool_messages] == ["call-1", "call-2"]
    assert json.loads(tool_messages[0]["content"])["status"] == "ok"
    assert json.loads(tool_messages[1]["content"])["status"] == "budget_exceeded"
    assert context["pending_calls"] == []


async def test_tools_node_honours_stop_event():
    """停止标记存在时不执行任何工具。"""
    executed = []

    async def search(query, limit):
        executed.append(query)
        return {"status": "ok", "evidence": []}

    harness = build_harness(StubProvider([]), search=search)
    harness.box["ctx"]["pending_calls"] = [make_tool_call()]
    harness.runtime.stop_event.set()

    with pytest.raises(asyncio.CancelledError):
        await tools_node({"tool_calls": 0, "tool_rounds": 0}, node_context(harness.runtime))

    assert executed == []


# --------------------------------------------------------------------------- #
# 检索：RRF 融合、reranker 回退、邻居上下文
# --------------------------------------------------------------------------- #
def test_rrf_merge_fuses_scores_and_dedupes():
    """同一 chunk 出现在两路结果中只保留一份，分数累加并按融合分排序。"""
    alpha, beta, gamma = make_chunk("alpha"), make_chunk("beta"), make_chunk("gamma")

    merged = rrf_merge([alpha, beta], [beta, gamma], limit=10, k=60)

    assert [item.chunk_id for item in merged] == [beta.chunk_id, alpha.chunk_id, gamma.chunk_id]
    assert merged[0] is beta
    assert merged[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert merged[1].score == pytest.approx(1 / 61)
    assert merged[2].score == pytest.approx(1 / 62)
    # 输入对象被就地更新为融合分。
    assert alpha.score == pytest.approx(1 / 61)
    assert gamma.score == pytest.approx(1 / 62)


def test_rrf_merge_breaks_ties_by_first_seen_order():
    """分数相同时按首次出现顺序稳定排序（关键字结果优先）。"""
    keyword_only = make_chunk("keyword")
    vector_only = make_chunk("vector")

    merged = rrf_merge([keyword_only], [vector_only])

    assert [item.chunk_id for item in merged] == [keyword_only.chunk_id, vector_only.chunk_id]


def test_rrf_merge_respects_limit_and_empty_inputs():
    """limit 截断生效；任一路为空时另一路照常排序。"""
    alpha, beta, gamma = make_chunk("a"), make_chunk("b"), make_chunk("c")

    assert [item.chunk_id for item in rrf_merge([alpha, beta], [beta, gamma], limit=1)] == [
        beta.chunk_id
    ]
    assert [item.chunk_id for item in rrf_merge([], [alpha, beta])] == [
        alpha.chunk_id,
        beta.chunk_id,
    ]
    assert [item.chunk_id for item in rrf_merge([alpha], [])] == [alpha.chunk_id]
    assert rrf_merge([], []) == []


def test_rerank_chunks_uses_provider_order():
    """提供 reranker 时按其顺序返回（而不是原始 RRF 顺序）。"""
    first, second = make_chunk("first"), make_chunk("second")

    result = rerank_chunks("query", [first, second], lambda query, chunks: [second, first])

    assert result == [second, first]


@pytest.mark.parametrize(
    "provider",
    [
        lambda query, chunks: [],
        lambda query, chunks: (_ for _ in ()).throw(RuntimeError("reranker down")),
    ],
)
def test_rerank_chunks_falls_back_to_rrf_result(provider):
    """reranker 返回空或抛错时回退到原始 RRF 结果。"""
    first, second = make_chunk("first"), make_chunk("second")

    assert rerank_chunks("query", [first, second], provider) == [first, second]


def test_rerank_chunks_without_provider_or_chunks_keeps_input():
    """没有 reranker 或没有切片时直接返回原列表，且不调用 provider。"""
    calls = []

    def provider(query, chunks):
        calls.append(query)
        return []

    first = make_chunk("first")
    assert rerank_chunks("query", [first], None) == [first]
    assert rerank_chunks("query", [], provider) == []
    assert calls == []


async def test_rerank_chunks_async_supports_sync_and_async_providers():
    """异步封装同时接受同步与异步 provider，异常时回退。"""
    first, second = make_chunk("first"), make_chunk("second")

    async def async_provider(query, chunks):
        return [second, first]

    def sync_provider(query, chunks):
        return [second, first]

    def broken_provider(query, chunks):
        raise RuntimeError("down")

    async def empty_provider(query, chunks):
        return []

    assert await rerank_chunks_async("q", [first, second], async_provider) == [second, first]
    assert await rerank_chunks_async("q", [first, second], sync_provider) == [second, first]
    assert await rerank_chunks_async("q", [first, second], broken_provider) == [first, second]
    assert await rerank_chunks_async("q", [first, second], empty_provider) == [first, second]
    assert await rerank_chunks_async("q", [first, second], None) == [first, second]
    assert await rerank_chunks_async("q", [], sync_provider) == []


def test_assemble_neighbor_context_keeps_anchor_first_and_dedupes():
    """锚点始终在最前，邻居按 ordinal 升序（None 视为 0），重复 id 只出现一次。"""
    anchor = make_chunk("anchor", ordinal=5)
    later = make_chunk("later", ordinal=2)
    earlier = make_chunk("earlier", ordinal=1)
    unknown = make_chunk("unknown", ordinal=None)

    text = assemble_neighbor_context(anchor, [later, earlier, unknown, anchor])

    assert text == "anchor\n\nunknown\n\nearlier\n\nlater"


def test_assemble_neighbor_context_without_neighbors():
    """没有邻居时只返回锚点内容。"""
    anchor = make_chunk("anchor")

    assert assemble_neighbor_context(anchor, []) == "anchor"


# --------------------------------------------------------------------------- #
# 上下文裁剪
# --------------------------------------------------------------------------- #
def test_trim_history_keeps_most_recent_messages_in_order():
    """历史裁剪从最新往回保留，结果仍按时间正序。"""
    history = [
        {"role": "user", "content": "一"},
        {"role": "assistant", "content": "二"},
        {"role": "user", "content": "三"},
        {"role": "assistant", "content": "四"},
    ]

    trimmed = trim_history(history, max_chars=1000, max_messages=2)

    assert trimmed == [{"role": "user", "content": "三"}, {"role": "assistant", "content": "四"}]


def test_trim_history_skips_oversized_messages_instead_of_stopping():
    """超长的单条消息被跳过，但更早的短消息仍可进入结果。"""
    history = [
        {"role": "user", "content": "1" * 10},
        {"role": "assistant", "content": "2" * 1000},
        {"role": "user", "content": "3" * 10},
    ]

    trimmed = trim_history(history, max_chars=30, max_messages=10)

    assert trimmed == [{"role": "user", "content": "1" * 10}, {"role": "user", "content": "3" * 10}]


def test_trim_history_character_budget_boundary():
    """字符预算恰好够用时保留，少一个字符就丢弃。"""
    history = [{"role": "user", "content": "abc"}]

    assert trim_history(history, max_chars=3, max_messages=1) == history
    assert trim_history(history, max_chars=2, max_messages=1) == []


def test_trim_history_handles_empty_and_zero_limits():
    """空历史或零上限都返回空列表。"""
    assert trim_history([], max_chars=100, max_messages=10) == []
    assert trim_history([{"role": "user", "content": "x"}], max_chars=100, max_messages=0) == []
    assert trim_history([{"role": "user", "content": "x"}], max_chars=0, max_messages=10) == []


def test_trim_retrieved_chunks_dedupes_and_limits():
    """切片按顺序去重（以 content 判定），并受条数与字符预算限制。"""
    first = make_chunk("alpha")
    duplicate = make_chunk("alpha")
    second = make_chunk("beta")
    third = make_chunk("gamma")

    trimmed = trim_retrieved_chunks([first, duplicate, second, third], max_chars=1000, limit=2)

    assert [item.chunk_id for item in trimmed] == [first.chunk_id, second.chunk_id]
    assert trim_retrieved_chunks([first, second], max_chars=1000, limit=0) == []


def test_trim_retrieved_chunks_budgets_prompt_content():
    """字符预算按 prompt_content 计算，而不是原始 content。"""
    wide = make_chunk("aa", context_content="x" * 100)
    narrow = make_chunk("bb")

    trimmed = trim_retrieved_chunks([wide, narrow], max_chars=50, limit=10)

    assert trimmed == [narrow]


def test_trim_retrieved_chunks_character_budget_boundary():
    """预算恰好等于 prompt_content 长度时保留，少一个字符就丢弃。"""
    item = make_chunk("abcde")

    assert trim_retrieved_chunks([item], max_chars=5, limit=10) == [item]
    assert trim_retrieved_chunks([item], max_chars=4, limit=10) == []


# --------------------------------------------------------------------------- #
# 检索查询改写
# --------------------------------------------------------------------------- #
def test_build_retrieval_queries_returns_empty_for_blank_query():
    """空白查询不产生任何检索词。"""
    assert build_retrieval_queries("") == []
    assert build_retrieval_queries("   \n\t ") == []


def test_build_retrieval_queries_keeps_long_query_unchanged():
    """长查询（超过 24 字符）不再用历史扩展。"""
    query = "这是一个超过二十四个字符的很长很长的问题描述文本内容"
    assert len(query) > 24

    assert build_retrieval_queries(query, [{"role": "user", "content": "动态规划"}]) == [query]


def test_build_retrieval_queries_without_history_returns_original():
    """没有历史时短查询原样返回。"""
    assert build_retrieval_queries("怎么解") == ["怎么解"]


def test_build_retrieval_queries_expands_short_query_with_history_terms():
    """短查询会拼接最近历史中的关键词，去重且顺序稳定。"""
    history = [{"role": "user", "content": "动态规划 背包问题 动态规划"}]

    queries = build_retrieval_queries("怎么解", history)

    assert queries == ["怎么解", "怎么解 动态规划 背包问题"]


def test_build_retrieval_queries_limits_history_window():
    """只使用最近 max_history_messages 条历史。"""
    history = [
        {"role": "user", "content": "早期词汇"},
        {"role": "assistant", "content": "近期词汇"},
        {"role": "user", "content": "另一个词"},
        {"role": "assistant", "content": "结尾词"},
    ]

    queries = build_retrieval_queries("怎么解", history, max_history_messages=2)

    assert queries[0] == "怎么解"
    assert "早期词汇" not in queries[1]
    assert "近期词汇" not in queries[1]
    assert "另一个词" in queries[1]
    assert "结尾词" in queries[1]


def test_build_retrieval_queries_truncates_terms_to_twelve():
    """扩展词最多取 12 个。"""
    terms = [f"kw{index:02d}" for index in range(14)]
    history = [{"role": "user", "content": " ".join(terms)}]

    queries = build_retrieval_queries("怎么解", history)

    assert len(queries) == 2
    assert queries[1] == "怎么解 " + " ".join(terms[:12])


def test_build_retrieval_queries_strips_query_and_ignores_short_terms():
    """查询两侧空白会被去掉，过短（少于 3 字符）的英文词不参与扩展。"""
    history = [{"role": "user", "content": "ab abc 动态规划"}]

    queries = build_retrieval_queries("  怎么解  ", history)

    assert queries == ["怎么解", "怎么解 abc 动态规划"]
