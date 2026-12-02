import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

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
    check_context_capacity(context["messages"], ctx.capacity,
                           requires_full_text=bool(context.get("files")))
    calls = state.get("model_calls", 0)
    try:
        # Never export prompts or node arguments through external tracing.
        for attempt in range(2):
            calls = await ctx.reserve_model() if ctx.reserve_model else calls + 1
            await ctx.emit("model.started", {"step_id": f"model-{calls}", "title": "整理回答"})
            try:
                with tracing_context(enabled=False):
                    content = await ctx.provider.complete(context["messages"], ctx.model,
                                                          stop_event=ctx.stop_event)
                break
            except Exception as error:
                from httpx import HTTPStatusError, TransportError
                transient = isinstance(error, (TransportError, TimeoutError, ConnectionError)) or (
                    isinstance(error, HTTPStatusError) and (error.response.status_code == 429 or error.response.status_code >= 500))
                if attempt or not transient or calls >= ctx.max_models:
                    raise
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
    context["messages"].append({"role": "assistant", "content": content})
    context["answer"] = content
    await ctx.save(context)
    await ctx.emit("model.completed", {"step_id": f"model-{calls}", "title": "整理回答", "status": "ok"})
    return {"model_calls": calls, "done": True}


def build_graph(checkpointer):
    graph = StateGraph(ControlState, context_schema=AgentRuntime)
    graph.add_node("model", model_node)
    graph.add_edge(START, "model")
    graph.add_edge("model", END)
    return graph.compile(checkpointer=checkpointer)
