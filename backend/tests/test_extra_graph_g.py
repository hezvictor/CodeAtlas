"""图谱节点、provider 错误文案与切块边界路径的补充测试。

只调用纯函数与单个 LangGraph 节点，不访问数据库与网络；覆盖
``app/agent/graph.py`` 与 ``app/chunking.py`` 里既有测试没走到的分支。
"""

import asyncio
import hashlib
import logging
from types import SimpleNamespace

import httpx
import pytest

from app.agent.graph import AgentRuntime, _provider_message, build_graph, model_node
from app.chunking import _structured_units, chunk_document
from app.parsers.base import ParsedBlock, ParsedDocument


class StubProvider:
    """按顺序回放结果：异常实例直接抛出，其余作为模型输出返回。"""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def complete(self, messages, model, *, stop_event=None):
        self.calls.append({"messages": list(messages), "model": model})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _runtime(provider, *, messages=None, capacity=100_000, max_models=4,
             reserve_model=None, counts=None, stop_event=None):
    box = {
        "ctx": {
            "messages": list(messages if messages is not None else [{"role": "user", "content": "问题"}]),
            "files": [],
            "chunks": {},
        }
    }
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


def _node_context(harness):
    return SimpleNamespace(context=harness.runtime)


def _error_with_payload(payload):
    """构造一个带 response.json(payload) 的 provider 错误对象。"""
    return SimpleNamespace(response=SimpleNamespace(json=lambda: payload))


def _http_error(status_code, message):
    request = httpx.Request("POST", "https://provider.invalid/v1/chat/completions")
    response = httpx.Response(
        status_code, request=request, json={"error": {"message": message}}
    )
    return httpx.HTTPStatusError(f"status {status_code}", request=request, response=response)


# --------------------------------------------------------------------------- #
# _provider_message：从 provider 响应里提取不含凭据的简短原因
# --------------------------------------------------------------------------- #
async def test_provider_message_prefers_top_level_message():
    assert _provider_message(_error_with_payload({"message": "rate limited"})) == "rate limited"


async def test_provider_message_falls_back_to_nested_error_message():
    error = _error_with_payload({"message": "", "error": {"message": "quota exceeded"}})
    assert _provider_message(error) == "quota exceeded"


async def test_provider_message_returns_empty_when_payload_has_no_message():
    assert _provider_message(_error_with_payload({})) == ""
    assert _provider_message(_error_with_payload({"error": None})) == ""


async def test_provider_message_returns_empty_when_body_is_not_json():
    def broken_json():
        raise ValueError("not json")

    error = SimpleNamespace(response=SimpleNamespace(json=broken_json))
    assert _provider_message(error) == ""


async def test_provider_message_truncates_to_300_chars():
    assert _provider_message(_error_with_payload({"message": "x" * 400})) == "x" * 300
    assert _provider_message(ValueError("y" * 400)) == "y" * 300


async def test_provider_message_without_response_uses_exception_text():
    assert _provider_message(ValueError("connection refused")) == "connection refused"
    error = SimpleNamespace(response=None)
    assert _provider_message(error) == str(error)[:300]


# --------------------------------------------------------------------------- #
# model_node：预算计数、reserve_model、取消与 HTTP 错误分类
# --------------------------------------------------------------------------- #
async def test_model_node_merges_external_counts_into_state():
    """counts() 的返回值覆盖 state 里的 model_calls，并参与预算判断。"""
    calls_of_counts = []

    async def counts():
        calls_of_counts.append(True)
        return {"model_calls": 4}

    harness = _runtime(StubProvider([]), counts=counts, max_models=4)

    result = await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert calls_of_counts == [True]
    # 只看 state 会误判为首次调用（0 < 4）而请求模型；合并 counts 后才正确停下。
    assert result == {"done": True}
    assert harness.box["ctx"]["answer"] == "已达到本次运行预算，现有资料不足以继续处理。"
    assert harness.events == []


async def test_model_node_uses_reserve_model_call_number():
    reserved = []

    async def reserve_model():
        reserved.append(True)
        return 7

    harness = _runtime(StubProvider(["答案"]), reserve_model=reserve_model, max_models=10)

    result = await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert reserved == [True]
    assert result == {"model_calls": 7, "done": True}
    assert harness.events[0] == ("model.started", {"step_id": "model-7", "title": "整理回答"})
    assert harness.events[-1] == (
        "model.completed",
        {"step_id": "model-7", "title": "整理回答", "status": "ok"},
    )


async def test_model_node_propagates_provider_cancellation_unwrapped():
    """provider 抛出的 CancelledError 必须原样传播，不能被包成 MODEL_REQUEST_FAILED。"""
    harness = _runtime(StubProvider([asyncio.CancelledError()]))

    with pytest.raises(asyncio.CancelledError):
        await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert [name for name, _ in harness.events] == ["model.started"]
    assert "answer" not in harness.box["ctx"]


async def test_model_node_retries_server_error_with_json_body(caplog):
    harness = _runtime(StubProvider([_http_error(500, "upstream boom"), "恢复"]))

    with caplog.at_level(logging.WARNING, logger="app.agent.graph"):
        result = await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert result == {"model_calls": 2, "done": True}
    assert harness.box["ctx"]["answer"] == "恢复"
    assert [name for name, _ in harness.events] == [
        "model.started", "model.retrying", "model.started", "model.completed",
    ]
    # 重试成功后不再记录失败告警。
    assert caplog.records == []


async def test_model_node_retries_rate_limit():
    """429 属于可重试错误：第一次失败后重试成功。"""
    harness = _runtime(StubProvider([_http_error(429, "slow down"), "ok"]))

    result = await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert result == {"model_calls": 2, "done": True}
    assert harness.box["ctx"]["answer"] == "ok"


async def test_model_node_does_not_retry_client_error_and_logs_status(caplog):
    harness = _runtime(StubProvider([_http_error(400, "bad request")]))

    with caplog.at_level(logging.WARNING, logger="app.agent.graph"):
        with pytest.raises(RuntimeError, match="MODEL_REQUEST_FAILED") as exc_info:
            await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert len(harness.runtime.provider.calls) == 1
    assert exc_info.value.__cause__ is None
    assert "status=400" in caplog.text
    assert "bad request" in caplog.text
    assert [name for name, _ in harness.events] == ["model.started"]


async def test_model_node_raises_when_stop_event_was_set_before_start():
    """运行开始前已被停止时，节点不加载上下文、不写事件。"""
    stop_event = asyncio.Event()
    stop_event.set()
    harness = _runtime(StubProvider([]), stop_event=stop_event)

    with pytest.raises(asyncio.CancelledError):
        await model_node({"model_calls": 0, "done": False}, _node_context(harness))

    assert harness.events == []
    assert "answer" not in harness.box["ctx"]


async def test_graph_runs_the_single_model_node_end_to_end():
    harness = _runtime(StubProvider(["图答案"]))
    graph = build_graph(None)

    result = await graph.ainvoke({"model_calls": 0, "done": False}, context=harness.runtime)

    assert result == {"model_calls": 1, "done": True}
    assert harness.box["ctx"]["answer"] == "图答案"
    assert harness.box["ctx"]["messages"][-1] == {"role": "assistant", "content": "图答案"}
    assert [name for name, _ in harness.events] == ["model.started", "model.completed"]


# --------------------------------------------------------------------------- #
# chunking：结构化切分的边界分支
# --------------------------------------------------------------------------- #
def _document(text, **block_kwargs):
    block = ParsedBlock(text, **block_kwargs)
    return ParsedDocument(text=text, blocks=[block])


async def test_short_block_is_a_single_content_addressed_chunk():
    chunk = chunk_document(_document("短文本", section_path="s"))[0]

    assert (chunk.ordinal, chunk.content, chunk.section_path) == (0, "短文本", "s")
    assert chunk.token_count == 1
    assert chunk.content_hash == hashlib.sha256("短文本".encode()).hexdigest()


async def test_blank_blocks_are_skipped_without_producing_chunks():
    document = ParsedDocument(text="有效", blocks=[ParsedBlock("   "), ParsedBlock("有效")])

    chunks = chunk_document(document)

    assert [chunk.content for chunk in chunks] == ["有效"]
    assert chunks[0].ordinal == 0


async def test_locator_only_contains_known_offsets():
    block = ParsedBlock(
        "内容",
        section_path="s",
        page_start=2,
        page_end=3,
        line_start=1,
        line_end=2,
        char_start=0,
        char_end=2,
    )
    chunk = chunk_document(ParsedDocument(text="内容", blocks=[block]))[0]

    locator = chunk.locator
    assert locator["section_path"] == "s"
    assert (locator["page_start"], locator["page_end"]) == (2, 3)
    assert (locator["line_start"], locator["line_end"]) == (1, 2)
    assert (locator["char_start"], locator["char_end"]) == (0, 2)
    assert len(locator["parent_id"]) == 24
    # 未提供的偏移不会出现在定位信息里，只有 parent_id 是必有的。
    assert set(chunk_document(_document("x"))[0].locator) == {"parent_id"}


async def test_structured_units_ignores_trailing_blank_lines():
    """文本以空行结尾时 flush 拿到空内容，不应产出空单元。"""
    assert _structured_units("A\n\n\n\n") == [("A", 0, 3)]


async def test_fenced_block_flushes_pending_paragraph():
    """围栏代码块前已累积的段落先成块，再单独输出代码块。"""
    code = "```py\nx = 1\n```"
    text = "前言前言前言\n\n" + code

    chunks = chunk_document(_document(text), max_chars=20)

    assert [chunk.content for chunk in chunks] == ["前言前言前言", code]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [(0, 8), (8, 23)]


async def test_structured_units_skips_repeated_blank_lines():
    """连续空行不产生空单元，且后续单元的 char_start 跳过空白。"""
    # 单元 end 包含分隔空行的换行，下一个单元起点跳过所有空行。
    assert _structured_units("A\n\n\n\nB") == [("A", 0, 3), ("B", 5, 6)]


async def test_chunks_keep_offsets_after_blank_lines():
    chunks = chunk_document(_document("A\n\n\n\nB"), max_chars=2)

    assert [chunk.content for chunk in chunks] == ["A", "B"]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [(0, 3), (5, 6)]


async def test_pending_is_flushed_before_oversized_paragraph():
    """小段落先落盘，再对超长段落做窗口切分，偏移仍指向原文。"""
    text = "前言\n\n" + "a" * 250

    chunks = chunk_document(_document(text), max_chars=100, overlap_chars=0)

    assert [chunk.content for chunk in chunks] == ["前言", "a" * 100, "a" * 100, "a" * 50]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [
        (0, 4), (4, 104), (104, 204), (204, 254),
    ]


async def test_fenced_block_without_pending_is_emitted_alone():
    """围栏代码是第一个单元时直接成块，不会拼上前缀段落。"""
    text = "```py\nprint(1)\n```\n\n说明"

    chunks = chunk_document(_document(text), max_chars=20)

    assert [chunk.content for chunk in chunks] == ["```py\nprint(1)\n```", "说明"]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [(0, 19), (20, 22)]


async def test_pending_paragraph_flushed_when_next_unit_would_overflow():
    """待合并段落加上下一个单元会超限时，先把已累积内容切成块。"""
    text = "aaaa\n\nbbbb\n\ncccc"

    chunks = chunk_document(_document(text), max_chars=10)

    assert [chunk.content for chunk in chunks] == ["aaaa", "bbbb", "cccc"]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [
        (0, 6), (6, 12), (12, 16),
    ]


async def test_zero_max_chars_terminates_with_empty_slices():
    """max_chars=0 时靠 cursor 自增终止循环，产出空内容切片（见报告：缺参数校验）。"""
    chunks = chunk_document(_document("abc"), max_chars=0)

    assert [chunk.content for chunk in chunks] == ["", "", ""]
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [(0, 0), (1, 1), (2, 2)]
