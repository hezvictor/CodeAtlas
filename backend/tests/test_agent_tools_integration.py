"""Integration coverage for the agent's problem-bank tools.

These tests use the real test PostgreSQL/MinIO stack from
``infra/compose.agent-test.yml``. The pure tool loop is covered separately.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.agent.tools import (
    AddTestCasesArguments,
    GetProblemArguments,
    SearchArguments,
    UpdateProblemArguments,
    VerifyProblemArguments,
    _add_cases,
    _create,
    _facets,
    _get,
    _prepare_delete,
    _search,
    _update,
    _validate,
    _verify,
    execute_tool,
)
from app.agent.tools import TestCase as CaseInput
from app.models import ChatRun, Conversation, Message, Problem, Submission, ToolInvocation
from app.schemas import ProblemCreate
from app.services import problem_files, tool_actions

pytestmark = pytest.mark.integration


def _payload() -> ProblemCreate:
    return ProblemCreate(
        title="最小生成树模板题",
        difficulty="普及/提高-",
        tags=["图论", "最小生成树"],
        statement="给定一个连通无向图，求最小生成树的边权和。",
        input_description="第一行 n m，接下来 m 行 u v w。",
        output_description="输出最小生成树的边权和。",
        examples=[{"input": "3 2\n1 2 1\n2 3 2\n", "output": "3\n"}],
        constraints="1 <= n <= 1000，1 <= m <= 10000。",
    )


async def _runtime(session, user):
    conversation = Conversation(user_id=user.id, title="tool test")
    session.add(conversation)
    await session.flush()
    message = Message(conversation_id=conversation.id, role="assistant", content="", status="generating")
    session.add(message)
    await session.flush()
    run = ChatRun(user_id=user.id, conversation_id=conversation.id,
                  message_id=message.id, user_message_id=message.id, status="running")
    session.add(run)
    await session.commit()
    async def emit(_name, _data):
        return None

    return SimpleNamespace(user_id=user.id, run_id=run.id, message_id=message.id,
                           verify_timeout=2, tool_timeout=5, emit=emit)


async def test_create_add_cases_validate_and_mark_verified(session, user, client):
    await problem_files.ensure_judge_bucket()
    created = await _create(session, user.id, _payload())
    problem_id = created["problem"]["id"]
    problem = await session.get(Problem, uuid.UUID(problem_id))
    assert problem is not None
    assert problem.testdata_status == "missing"

    added = await _add_cases(
        session, user.id,
        AddTestCasesArguments(problem_id=problem_id, cases=[
            CaseInput(input="3 2\n1 2 1\n2 3 2\n", output="3\n"),
            CaseInput(input="1 0\n", output="0\n"),
        ]),
    )
    assert added["status"] == "ok"
    assert added["testdata_status"] == "unverified"
    checked = await _validate(
        session, user.id, SimpleNamespace(problem_id=problem_id),
    )
    assert checked["status"] == "ok", checked
    assert checked["cases"] == 2

    response = await client.post(f"/api/v1/problems/{problem_id}/testdata/verify", headers=user.headers)
    assert response.status_code == 200, response.text
    assert response.json()["testdata_status"] == "verified"


async def test_search_get_facets_and_update(session, user):
    created = await _create(session, user.id, _payload())
    problem_id = created["problem"]["id"]

    searched = await _search(session, user.id, SearchArguments(query="最小生成树", page_size=5))
    assert searched["status"] == "ok"
    mst = next(item for item in searched["items"] if item["title"] == "最小生成树模板题")
    assert mst["testdata_status"] == "missing"

    detail = await _get(session, user.id, GetProblemArguments(problem_id=problem_id))
    assert detail["problem"]["title"] == "最小生成树模板题"

    facets = await _facets(session, user.id, SimpleNamespace())
    assert "图论" in facets["tags"]

    updated = await _update(
        session, user.id,
        UpdateProblemArguments(problem_id=problem_id, title="MST 模板题", difficulty="提高"),
    )
    assert updated["status"] == "ok"
    assert set(updated["changed"]) >= {"title", "difficulty"}
    assert updated["diff"]["title"]["new"] == "MST 模板题"


async def test_verify_times_out_to_unverified_without_judge_worker(session, user):
    await problem_files.ensure_judge_bucket()
    created = await _create(session, user.id, _payload())
    problem_id = created["problem"]["id"]
    await _add_cases(session, user.id, AddTestCasesArguments(
        problem_id=problem_id,
        cases=[CaseInput(input="3 2\n1 2 1\n2 3 2\n", output="3\n")],
    ))
    runtime = await _runtime(session, user)
    runtime.verify_timeout = 1
    result = await _verify(
        session, runtime,
        VerifyProblemArguments(problem_id=problem_id, language="cpp17", code="int main(){}"),
    )
    assert result["status"] == "unverified"
    problem = await session.get(Problem, uuid.UUID(problem_id))
    assert problem is not None
    assert problem.testdata_status == "unverified"
    assert "超时" in (problem.testdata_error or "")
    verify_row = await session.scalar(select(Submission).where(
        Submission.problem_id == problem.id, Submission.submission_type == "verify"
    ))
    assert verify_row is not None


async def test_execute_tool_is_idempotent_for_create_problem(session, user):
    runtime = await _runtime(session, user)
    payload = _payload().model_dump()
    call = {
        "id": "call-create-1",
        "type": "function",
        "function": {"name": "create_problem", "arguments": json.dumps(payload, ensure_ascii=False)},
    }

    first = await execute_tool(runtime, call, {})
    second = await execute_tool(runtime, call, {})

    assert first["status"] == "ok"
    assert second.get("cached") is True
    count = int(await session.scalar(select(func.count()).select_from(Problem).where(
        Problem.owner_user_id == user.id,
        Problem.title == "最小生成树模板题",
    )) or 0)
    assert count == 1
    invocations = int(await session.scalar(select(func.count()).select_from(ToolInvocation).where(
        ToolInvocation.run_id == runtime.run_id,
    )) or 0)
    assert invocations == 1


async def test_delete_tool_creates_confirmation_and_only_confirm_deletes(session, user):
    await problem_files.ensure_judge_bucket()
    created = await _create(session, user.id, _payload())
    problem_id = created["problem"]["id"]
    runtime = await _runtime(session, user)

    prepared = await _prepare_delete(
        session, runtime, SimpleNamespace(problem_id=problem_id, reason="test"),
    )
    assert prepared["status"] == "confirmation_required"
    assert await session.get(Problem, uuid.UUID(problem_id)) is not None
    message = await session.get(Message, runtime.message_id)
    message.tool_summary = {"items": [{
        "tool": "delete_problem", "status": "confirmation_required",
        "action_id": prepared["action_id"], "problem_id": problem_id,
    }]}
    await session.commit()

    resolved = await tool_actions.resolve(
        session, uuid.UUID(prepared["action_id"]), user.id, confirm=True,
    )
    assert resolved["status"] == "confirmed"
    assert await session.get(Problem, uuid.UUID(problem_id)) is None
    await session.refresh(message)
    assert message.tool_summary["items"][0]["status"] == "confirmed"
