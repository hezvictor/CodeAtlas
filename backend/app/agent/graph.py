import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from ..providers.chat import ModelTurn
from .budget import check_context_capacity

logger = logging.getLogger(__name__)


def _provider_message(error: Exception) -> str:
    """A short, credential-free reason from the provider response for logs."""
    response = getattr(error, "response", None)
    if response is None:
        return str(error)[:300]
    try:
        payload = response.json()
        message = payload.get("message") or (payload.get("error") or {}).get("message") or ""
        return str(message)[:300]
    except Exception:
        return ""


class ControlState(TypedDict, total=False):
    model_calls: int
    tool_calls: int
    tool_rounds: int
    has_tools: bool
    done: bool


@dataclass
class AgentRuntime:
    provider: object
    model: str
    load: Callable[[], Awaitable[dict]]
    save: Callable[[dict], Awaitable[None]]
    emit: Callable[[str, dict], Awaitable[None]]
    capacity: int | None = None
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    max_models: int = 4
    reserve_model: Callable[[], Awaitable[int]] | None = None
    counts: Callable[[], Awaitable[dict]] | None = None
    # Tool calling is opt-in per run. Without these fields the graph behaves
    # exactly like the previous single-model-node runtime.
    allow_tools: bool = False
    tools: list[dict] = field(default_factory=list)
    execute_tool: Callable[[dict, dict], Awaitable[dict]] | None = None
    max_tools: int = 12
    max_rounds: int = 8
    reserve_tool: Callable[[], Awaitable[int]] | None = None
    reserve_round: Callable[[], Awaitable[int]] | None = None
    # Identity and read-only context used by the tool executor.
    user_id: object | None = None
    run_id: object | None = None
    message_id: object | None = None
    files: list[dict] = field(default_factory=list)
    problem_id: str | None = None
    max_output_tokens: int = 4096
    tool_timeout: int = 20
    verify_timeout: int = 120
    max_tool_result_chars: int = 8000


async def _complete_turn(ctx: "AgentRuntime", messages: list[dict], tools: list[dict] | None,
                         stop_event: asyncio.Event) -> ModelTurn:
    complete_turn = getattr(ctx.provider, "complete_turn", None)
    if complete_turn is not None:
        return await complete_turn(
            messages, ctx.model, tools=tools, stop_event=stop_event,
            max_tokens=ctx.max_output_tokens,
        )
    content = await ctx.provider.complete(messages, ctx.model, stop_event=stop_event)
    return ModelTurn({"role": "assistant", "content": content})


async def model_node(state: ControlState, runtime: Runtime[AgentRuntime]):
    ctx = runtime.context
    if ctx.stop_event.is_set():
        raise asyncio.CancelledError
    context = await ctx.load()
    if ctx.counts:
        state = {**state, **await ctx.counts()}
    if state.get("model_calls", 0) >= ctx.max_models:
        context["answer"] = "已达到本次运行预算，现有资料不足以继续处理。"
        await ctx.save(context)
        return {"done": True}
    offer_tools = bool(
        ctx.allow_tools
        and ctx.tools
        and ctx.execute_tool
        and state.get("tool_rounds", 0) < ctx.max_rounds
        and state.get("tool_calls", 0) < ctx.max_tools
        and state.get("model_calls", 0) < ctx.max_models - 1
    )
    tools = ctx.tools if offer_tools else None
    check_context_capacity(context["messages"], ctx.capacity, tools=tools,
                           requires_full_text=bool(context.get("files")))
    calls = state.get("model_calls", 0)
    try:
        # Never export prompts or node arguments through external tracing.
        for attempt in range(2):
            calls = await ctx.reserve_model() if ctx.reserve_model else calls + 1
            await ctx.emit("model.started", {"step_id": f"model-{calls}", "title": "整理回答"})
            try:
                with tracing_context(enabled=False):
                    turn = await _complete_turn(ctx, context["messages"], tools, ctx.stop_event)
                break
            except Exception as error:
                from httpx import HTTPStatusError, TransportError
                transient = isinstance(error, (TransportError, TimeoutError, ConnectionError)) or (
                    isinstance(error, HTTPStatusError) and (error.response.status_code == 429 or error.response.status_code >= 500))
                if attempt or not transient or calls >= ctx.max_models:
                    raise
                # The last request must complete the answer, with no further tool round.
                if calls >= ctx.max_models - 1:
                    tools, offer_tools = None, False
                await ctx.emit("model.retrying", {"step_id": f"model-{calls}", "title": "重试模型请求"})
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning(
            "chat model request failed: type=%s status=%s provider=%s",
            type(error).__name__,
            getattr(getattr(error, "response", None), "status_code", None),
            _provider_message(error),
        )
        raise RuntimeError("MODEL_REQUEST_FAILED") from None
    if turn.tool_calls and not offer_tools:
        raise RuntimeError("MODEL_TOOL_PROTOCOL_ERROR")
    context["messages"].append(turn.message)
    context["pending_calls"] = list(turn.tool_calls)
    if turn.tool_calls:
        await ctx.save(context)
        await ctx.emit("model.completed", {"step_id": f"model-{calls}", "title": "整理回答", "status": "ok"})
        return {"model_calls": calls, "has_tools": True, "done": False}
    context["answer"] = str(turn.content or "")
    await ctx.save(context)
    await ctx.emit("model.completed", {"step_id": f"model-{calls}", "title": "整理回答", "status": "ok"})
    return {"model_calls": calls, "done": True}


async def tools_node(state: ControlState, runtime: Runtime[AgentRuntime]):
    ctx = runtime.context
    context = await ctx.load()
    if ctx.counts:
        state = {**state, **await ctx.counts()}
    count = state.get("tool_calls", 0)
    context.setdefault("tool_results", [])
    if state.get("tool_rounds", 0) >= ctx.max_rounds:
        for call in context.get("pending_calls", []):
            context["messages"].append({
                "role": "tool",
                "tool_call_id": call.get("id", "invalid"),
                "content": json.dumps({"status": "budget_exceeded", "error": "TOOL_ROUND_BUDGET_EXCEEDED"}),
            })
        context["pending_calls"] = []
        await ctx.save(context)
        return {"tool_calls": count, "tool_rounds": state.get("tool_rounds", 0), "has_tools": False}
    rounds = await ctx.reserve_round() if ctx.reserve_round else state.get("tool_rounds", 0) + 1
    for call in context.get("pending_calls", []):
        if ctx.stop_event.is_set():
            raise asyncio.CancelledError
        if ctx.counts:
            count = (await ctx.counts()).get("tool_calls", count)
        if count >= ctx.max_tools:
            result = {"status": "budget_exceeded", "error": "TOOL_BUDGET_EXCEEDED"}
        else:
            count = await ctx.reserve_tool() if ctx.reserve_tool else count + 1
            if ctx.execute_tool is None:
                result = {"status": "unavailable", "error": "TOOL_UNAVAILABLE"}
            else:
                try:
                    result = await ctx.execute_tool(call, context)
                except Exception:
                    logger.exception("tool execution failed: %s", call.get("id"))
                    raise
        summary = result.pop("summary", None)
        if isinstance(summary, dict):
            context["tool_results"].append(summary)
        content = json.dumps(result, ensure_ascii=False, default=str)
        if len(content) > ctx.max_tool_result_chars:
            content = content[:ctx.max_tool_result_chars] + "…（工具结果已截断）"
        context["messages"].append({
            "role": "tool",
            "tool_call_id": call.get("id", "invalid"),
            "content": content,
        })
    context["pending_calls"] = []
    await ctx.save(context)
    if ctx.counts:
        count = (await ctx.counts()).get("tool_calls", count)
    return {"tool_calls": count, "tool_rounds": rounds, "has_tools": False}


def build_graph(checkpointer):
    graph = StateGraph(ControlState, context_schema=AgentRuntime)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", lambda state: "tools" if state.get("has_tools") else END)
    graph.add_edge("tools", "model")
    return graph.compile(checkpointer=checkpointer)
