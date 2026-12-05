"""Agent tool loop and argument-validation tests (no database/network)."""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.graph import AgentRuntime, build_graph
from app.agent.tools import execute_tool
from app.providers.chat import ModelTurn


class ToolProvider:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    async def complete_turn(self, messages, model, *, tools=None, stop_event=None, max_tokens=4096):
        self.calls.append({"messages": list(messages), "tools": tools})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def complete(self, messages, model, *, stop_event=None, max_tokens=4096):
        turn = await self.complete_turn(messages, model, stop_event=stop_event, max_tokens=max_tokens)
        return turn.content


def _runtime(provider, execute):
    context = {"messages": [{"role": "user", "content": "帮我建一道题"}], "files": [], "tool_results": []}
    events = []

    async def load():
        return context

    async def save(value):
        nonlocal context
        context = value

    async def emit(name, data):
        events.append((name, data))

    runtime = AgentRuntime(
        provider=provider,
        model="stub",
        load=load,
        save=save,
        emit=emit,
        capacity=100_000,
        allow_tools=True,
        tools=[{"type": "function", "function": {"name": "search_problems", "parameters": {}}}],
        execute_tool=execute,
        max_models=4,
        max_tools=4,
        max_rounds=2,
        max_output_tokens=2048,
    )
    return SimpleNamespace(runtime=runtime, context=context, events=events, get_context=lambda: context)


def _tool_call(call_id="call-1", name="search_problems"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": "{}"},
        }],
    }


async def test_graph_runs_model_tools_model_and_records_summary():
    provider = ToolProvider([ModelTurn(_tool_call()), ModelTurn({"role": "assistant", "content": "题目已创建"})])
    seen = []

    async def execute(call, context):
        seen.append(call["id"])
        return {"status": "ok", "summary": {"tool": "search_problems", "status": "ok", "title": "搜索题库"}}

    harness = _runtime(provider, execute)
    graph = build_graph(None)
    result = await graph.ainvoke({"model_calls": 0, "tool_calls": 0, "tool_rounds": 0, "done": False},
                                 context=harness.runtime)

    assert result["done"] is True
    assert seen == ["call-1"]
    assert harness.get_context()["answer"] == "题目已创建"
    assert any(item.get("role") == "tool" and item.get("tool_call_id") == "call-1"
               for item in harness.get_context()["messages"])
    assert harness.get_context()["tool_results"][0]["title"] == "搜索题库"
    assert [name for name, _ in harness.events] == [
        "model.started", "model.completed", "model.started", "model.completed",
    ]


async def test_tool_loop_stops_after_max_rounds_and_still_answers():
    provider = ToolProvider([
        ModelTurn(_tool_call("call-1")),
        ModelTurn(_tool_call("call-2")),
        ModelTurn({"role": "assistant", "content": "资料不足，先回答"}),
    ])

    async def execute(call, context):
        return {"status": "ok", "summary": {"tool": "search_problems", "status": "ok"}}

    harness = _runtime(provider, execute)
    graph = build_graph(None)
    result = await graph.ainvoke({"model_calls": 0, "tool_calls": 0, "tool_rounds": 0, "done": False},
                                 context=harness.runtime)

    assert result["done"] is True
    # 第二轮后达到 max_rounds，模型不再收到 tools。
    assert provider.calls[0]["tools"] is not None
    assert provider.calls[1]["tools"] is not None
    assert provider.calls[2]["tools"] is None


async def test_tool_budget_returns_budget_result_without_executing():
    from app.agent.graph import tools_node

    executed = []

    async def execute(call, context):
        executed.append(call["id"])
        return {"status": "ok", "summary": {"tool": "x", "status": "ok"}}

    context = {
        "messages": [{"role": "user", "content": "x"}],
        "tool_results": [],
        "pending_calls": [{"id": "call-1", "type": "function",
                           "function": {"name": "search_problems", "arguments": "{}"}}],
    }

    async def load():
        return context

    async def save(value):
        nonlocal context
        context = value

    runtime = AgentRuntime(
        provider=ToolProvider([]), model="stub", load=load, save=save,
        emit=lambda name, data: _async_none(),
        allow_tools=True, tools=[], execute_tool=execute,
        max_tools=0, max_rounds=2,
    )
    result = await tools_node({"tool_calls": 0, "tool_rounds": 0}, SimpleNamespace(context=runtime))
    assert executed == []
    assert result["tool_calls"] == 0
    assert "TOOL_BUDGET_EXCEEDED" in context["messages"][-1]["content"]


async def test_tools_node_tolerates_legacy_counts_without_tool_keys():
    """旧的 current_counts 只返回 model_calls 时，工具节点不能 KeyError。"""
    from app.agent.graph import tools_node

    executed = []

    async def execute(call, context):
        executed.append(call["id"])
        return {"status": "ok", "summary": {"tool": call["function"]["name"], "status": "ok"}}

    async def counts():
        return {"model_calls": 1}

    context = {
        "messages": [{"role": "user", "content": "x"}],
        "tool_results": [],
        "pending_calls": [
            {"id": "c1", "type": "function", "function": {"name": "search_problems", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "get_problem_facets", "arguments": "{}"}},
        ],
    }

    async def load():
        return context

    async def save(value):
        nonlocal context
        context = value

    runtime = AgentRuntime(
        provider=ToolProvider([]), model="stub", load=load, save=save,
        emit=lambda name, data: _async_none(), execute_tool=execute,
        counts=counts, max_tools=8, max_rounds=2,
    )
    result = await tools_node({"tool_calls": 0, "tool_rounds": 0}, SimpleNamespace(context=runtime))
    assert executed == ["c1", "c2"]
    assert result["tool_calls"] == 2


async def test_execute_tool_rejects_unknown_tool_and_bad_arguments():
    runtime = SimpleNamespace(
        user_id=None, run_id=None, message_id=None, verify_timeout=10, tool_timeout=5,
        emit=lambda name, data: _async_none(),
    )
    unknown = await execute_tool(runtime, {"id": "c1", "type": "function",
                                           "function": {"name": "nope", "arguments": "{}"}}, {})
    assert unknown["status"] == "invalid_parameters"
    bad = await execute_tool(runtime, {"id": "c2", "type": "function",
                                       "function": {"name": "search_problems", "arguments": "{bad"}}, {})
    assert bad["status"] == "invalid_parameters"


async def _async_value(value):
    return value


async def _async_none():
    return None


def test_tool_markup_is_stripped_from_final_answer():
    from app.agent.sanitize import strip_tool_markup

    raw = "\n\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name=\"add_test_cases\">\n</｜｜DSML｜｜ calls>"
    assert strip_tool_markup(raw) == ""
    assert strip_tool_markup("已创建题目。\n<｜｜DSML｜｜ calls>raw") == "已创建题目。"
    assert strip_tool_markup("普通回答，包含 tool 这个词。") == "普通回答，包含 tool 这个词。"


def test_tool_fallback_answer_summarises_results():
    from app.chat_runtime.service import _tool_fallback_answer

    text = _tool_fallback_answer({"tool_results": [
        {"tool": "create_problem", "status": "ok", "problem_id": "x", "display_id": 6, "title": "成绩等级"},
        {"tool": "verify_problem", "status": "invalid", "error": "第 2 个测试点不一致"},
    ]})
    assert "已创建题目" in text
    assert "成绩等级" in text
    assert "未通过" in text


def test_verification_outcome_maps_accept_and_failure():
    from app.agent.tools import verification_outcome
    from app.judge import status

    accepted_cases = [SimpleNamespace(case_no=1, status=status.ACCEPTED, message=None)]
    assert verification_outcome(status.ACCEPTED, accepted_cases, None) == ("verified", None)
    assert verification_outcome(status.ACCEPTED, [], None)[0] == "invalid"
    cases = [SimpleNamespace(case_no=1, status=status.ACCEPTED, message=None),
             SimpleNamespace(case_no=2, status=status.WRONG_ANSWER, message=None)]
    outcome, reason = verification_outcome(status.WRONG_ANSWER, cases, "boom")
    assert outcome == "invalid"
    assert "第 2 个测试点" in reason
    assert "Wrong Answer" in reason
    assert "boom" in reason


def test_case_bases_always_uses_judge_numeric_names():
    from app.agent.tools import TestCase, _case_bases

    bases = _case_bases([TestCase(input="1", output="1", name="min")], {"1.in"})
    assert bases is not None
    assert [base for base, _case in bases] == ["2"]
    overwritten = _case_bases(
        [TestCase(input="1", output="1", name="1")], {"1.in"}, overwrite=True
    )
    assert overwritten is not None
    assert overwritten[0][0] == "1"
