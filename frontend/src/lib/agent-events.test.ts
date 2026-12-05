/**
 * agent-events.ts：证明运行步骤归并（retrieval / model 两类事件）、终态收尾、
 * 乱序去重、标题映射，以及错误码文案的回落。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { reduceAgentEvent, runErrorMessage, type AgentStep } from "./agent-events";

function stepIds(steps: AgentStep[]) {
  return steps.map((step) => step.id);
}

test("retrieval.started 新建步骤并标记为进行中", () => {
  const steps = reduceAgentEvent([], "retrieval.started", { step_id: "r1", sequence: 1 });
  assert.deepEqual(steps, [{ id: "r1", title: "检索知识库", state: "running", sequence: 1, count: undefined }]);
});

test("retrieval.completed 按 ok / no_hit / 其余失败三档映射", () => {
  const ok = reduceAgentEvent([], "retrieval.completed", { step_id: "r1", status: "ok", count: 4, sequence: 2 });
  assert.equal(ok[0].state, "ok");
  assert.equal(ok[0].count, 4);
  assert.equal(reduceAgentEvent([], "retrieval.completed", { step_id: "r2", status: "no_hit", sequence: 2 })[0].state, "no_hit");
  assert.equal(reduceAgentEvent([], "retrieval.completed", { step_id: "r3", status: "failed", sequence: 2 })[0].state, "failed");
});

test("model.started 把上一条未完成的模型步骤收尾为失败", () => {
  let steps = reduceAgentEvent([], "model.started", { step_id: "model-1", sequence: 1 });
  steps = reduceAgentEvent(steps, "model.retrying", { step_id: "model-1", sequence: 2 });
  assert.equal(steps[0].state, "retrying");
  steps = reduceAgentEvent(steps, "model.started", { step_id: "model-2", sequence: 3 });
  assert.deepEqual(stepIds(steps), ["model-1", "model-2"]);
  assert.equal(steps[0].state, "failed");
  assert.equal(steps[1].title, "整理回答");
});

test("model.completed 写入 ok 状态", () => {
  const steps = reduceAgentEvent([], "model.completed", { step_id: "model-1", status: "ok", sequence: 1 });
  assert.equal(steps[0].state, "ok");
  assert.equal(steps[0].title, "整理回答");
});

test("tool.started/completed 使用工具标题并记录计数", () => {
  const started = reduceAgentEvent([], "tool.started", { step_id: "t1", title: "创建题目", sequence: 1 });
  assert.equal(started[0].title, "创建题目");
  assert.equal(started[0].state, "running");
  const done = reduceAgentEvent(started, "tool.completed", {
    step_id: "t1", title: "创建题目", status: "verified", count: 3, sequence: 2,
  });
  assert.equal(done[0].state, "ok");
  assert.equal(done[0].count, 3);
  const failed = reduceAgentEvent(done, "tool.failed", { step_id: "t1", title: "创建题目", sequence: 3 });
  assert.equal(failed[0].state, "failed");
});

test("终态事件把仍在运行的步骤标记为失败", () => {
  const running = reduceAgentEvent([], "retrieval.started", { step_id: "r1", sequence: 1 });
  for (const name of ["run.completed", "run.failed", "run.interrupted", "run.waiting"]) {
    const steps = reduceAgentEvent(running, name, { sequence: 2 });
    assert.equal(steps[0].state, "failed", name);
  }
});

test("相同或更旧的 sequence 不会覆盖已有步骤", () => {
  const first = reduceAgentEvent([], "retrieval.completed", { step_id: "r1", status: "ok", sequence: 5 });
  const stale = reduceAgentEvent(first, "retrieval.completed", { step_id: "r1", status: "failed", sequence: 5 });
  assert.equal(stale[0].state, "ok");
  const older = reduceAgentEvent(first, "retrieval.started", { step_id: "r1", sequence: 4 });
  assert.equal(older[0].state, "ok");
});

test("缺少 step_id 或非步骤事件被忽略", () => {
  assert.deepEqual(reduceAgentEvent([], "retrieval.started", { sequence: 1 }), []);
  assert.deepEqual(reduceAgentEvent([], "citations.validated", { step_id: "r1", sequence: 1 }), []);
  assert.deepEqual(reduceAgentEvent([], "run.unknown", { step_id: "r1", sequence: 1 }), []);
});

test("错误码文案覆盖容量、临时资料与预算，未知码回落到通用提示", () => {
  assert.match(runErrorMessage("CONTEXT_CAPACITY_EXCEEDED"), /上下文超过模型容量/);
  assert.match(runErrorMessage("TEMPORARY_CONTEXT_LOST"), /重新上传/);
  assert.match(runErrorMessage("TEMPORARY_CONTENT_PERSISTENCE"), /拦截保存/);
  assert.match(runErrorMessage("RUN_BUDGET_EXCEEDED"), /预算/);
  assert.match(runErrorMessage("CHAT_MODEL_NOT_CONFIGURED"), /模型配置/);
  assert.match(runErrorMessage("MODEL_REQUEST_FAILED"), /模型请求失败/);
  assert.match(runErrorMessage("MODEL_TOOL_PROTOCOL_ERROR"), /工具调用/);
  assert.match(runErrorMessage("SOMETHING_ELSE"), /生成失败/);
  assert.match(runErrorMessage(), /生成失败/);
});
