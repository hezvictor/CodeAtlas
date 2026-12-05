/**
 * chat-run-state.ts：证明运行视图归约器的快照恢复、事件闸门、终态映射，
 * 以及把运行快照回填到消息列表时不会覆盖用户消息。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  RunStreamGate,
  emptyRunView,
  reduceRunFrame,
  updateAssistantMessage,
  type RunView,
  type StreamPayload,
} from "./chat-run-state";

function snapshot(overrides: StreamPayload = {}, base: RunView = emptyRunView()): RunView {
  return reduceRunFrame(base, "run.snapshot", {
    run_id: "run-1",
    message_id: "answer-1",
    sequence: 1,
    status: "queued",
    content: "",
    ...overrides,
  });
}

test("空运行视图的初值明确：未开始、无答案、无步骤、未断线", () => {
  assert.deepEqual(emptyRunView(), {
    runId: "",
    status: "",
    answer: "",
    snapshotSequence: 0,
    steps: [],
    retrievalStatus: "not_requested",
    retrieval: null,
    citations: [],
    toolSummary: null,
    disconnected: false,
  });
});

test("run.snapshot 恢复运行 ID、消息 ID、状态、答案与序号", () => {
  const view = snapshot({ status: "completed", content: "已校验的答案", sequence: 9 });
  assert.equal(view.runId, "run-1");
  assert.equal(view.messageId, "answer-1");
  assert.equal(view.status, "completed");
  assert.equal(view.answer, "已校验的答案");
  assert.equal(view.snapshotSequence, 9);
});

test("等待补充资料的快照用错误码文案替换答案", () => {
  const view = snapshot({ status: "waiting_context", code: "TEMPORARY_CONTEXT_LOST", sequence: 3 });
  assert.equal(view.status, "waiting_context");
  assert.match(view.answer, /重新上传所需文件/);
});

test("快照缺少字段时保留旧值而不是清空", () => {
  const base: RunView = {
    ...emptyRunView(),
    runId: "run-old",
    status: "running",
    answer: "已有答案",
    messageId: "answer-old",
  };
  const view = reduceRunFrame(base, "run.snapshot", { sequence: 2 });
  assert.equal(view.runId, "run-old");
  assert.equal(view.status, "running");
  assert.equal(view.answer, "已有答案");
  assert.equal(view.messageId, "answer-old");
  assert.equal(view.snapshotSequence, 2);
});

test("快照缺少数值时序号归零，后续更小序号事件仍可参与比较", () => {
  const view = reduceRunFrame(emptyRunView(), "run.snapshot", { status: "running" });
  assert.equal(view.snapshotSequence, 0);
});

test("run.* 的过期序号事件被忽略，非 run 事件不受序号限制", () => {
  const base = snapshot({ sequence: 9, content: "旧答案" });
  const staleWaiting = reduceRunFrame(base, "run.waiting", { sequence: 8, code: "RUN_BUDGET_EXCEEDED" });
  assert.equal(staleWaiting, base, "过期事件必须原样返回同一个对象");

  const lateFinal = reduceRunFrame(base, "message.final", { sequence: 3, content: "迟到的最终答案" });
  assert.equal(lateFinal.answer, "迟到的最终答案", "message.final 不参与 run.* 闸门");
});

test("run.snapshot 自身永远不被闸门丢弃", () => {
  const base = snapshot({ sequence: 9 });
  const older = snapshot({ sequence: 2, content: "更早的快照" }, base);
  assert.equal(older.answer, "更早的快照");
  assert.equal(older.snapshotSequence, 2);
});

test("序号为 0 的 run.* 事件在空白视图上会被丢弃（见实现问题报告）", () => {
  const base = emptyRunView();
  assert.equal(reduceRunFrame(base, "run.interrupted", { sequence: 0 }), base);
  assert.equal(reduceRunFrame(emptyRunView(), "run.completed", { sequence: 0 }).status, "");
});

test("run.started 只把状态改为 running，不动答案", () => {
  const view = reduceRunFrame(snapshot({ content: "草稿" }), "run.started", {});
  assert.equal(view.status, "running");
  assert.equal(view.answer, "草稿");
});

test("message.final 写入答案但保留当前状态", () => {
  let view = snapshot({ status: "running" });
  view = reduceRunFrame(view, "message.final", { content: "最终答案", message_id: "answer-2" });
  assert.equal(view.answer, "最终答案");
  assert.equal(view.status, "running");
  assert.equal(view.messageId, "answer-2");
});

test("retrieval.completed 默认 ok，也可显式写入 no_hit / failed", () => {
  const ok = reduceRunFrame(emptyRunView(), "retrieval.completed", { status: undefined });
  assert.equal(ok.retrievalStatus, "ok");
  const noHit = reduceRunFrame(emptyRunView(), "retrieval.completed", { status: "no_hit" });
  assert.equal(noHit.retrievalStatus, "no_hit");
  const failed = reduceRunFrame(emptyRunView(), "retrieval.completed", { status: "failed" });
  assert.equal(failed.retrievalStatus, "failed");
});

test("retrieval.completed 记录两个池的摘要与降级信息", () => {
  const view = reduceRunFrame(emptyRunView(), "retrieval.completed", {
    status: "ok",
    materials: { candidates: 20, kept: 8, documents: 3 },
    code_pool: { candidates: 12, kept: 2, documents: 1 },
    reranked: true,
    fallback: "problem_query",
    elapsed_ms: 420,
  });
  assert.deepEqual(view.retrieval, {
    status: "ok",
    materials: { candidates: 20, kept: 8, documents: 3 },
    code: { candidates: 12, kept: 2, documents: 1 },
    reranked: true,
    fallback: "problem_query",
    elapsed_ms: 420,
  });
});

test("message.final 携带工具结果摘要，并写回助手消息", () => {
  const summary = { items: [{ tool: "create_problem", status: "ok", display_id: 12 }] };
  const view = reduceRunFrame(emptyRunView(), "message.final", {
    message_id: "answer-1", content: "已创建", tool_summary: summary, sequence: 1,
  });
  assert.deepEqual(view.toolSummary, summary);
  const messages = [{ id: "answer-1", role: "assistant" as const, content: "" }];
  const updated = updateAssistantMessage(messages, view);
  assert.deepEqual((updated[0] as { tool_summary?: unknown }).tool_summary, summary);
});

test("citations.validated 整体替换引用列表，空列表会清空", () => {
  const withItems = reduceRunFrame(emptyRunView(), "citations.validated", {
    items: [{ chunk_id: "c1", quote: "证据", score: 0.5 }],
  });
  assert.equal(withItems.citations.length, 1);
  assert.equal(withItems.citations[0].chunk_id, "c1");
  const cleared = reduceRunFrame(withItems, "citations.validated", {});
  assert.deepEqual(cleared.citations, []);
});

test("run.interrupted 归约为 cancelled", () => {
  assert.equal(reduceRunFrame(emptyRunView(), "run.interrupted", {}).status, "cancelled");
});

test("run.waiting 归约为 waiting_context 并写入错误码文案", () => {
  const view = reduceRunFrame(emptyRunView(), "run.waiting", { code: "RUN_BUDGET_EXCEEDED" });
  assert.equal(view.status, "waiting_context");
  assert.match(view.answer, /预算/);
  const unknown = reduceRunFrame(emptyRunView(), "run.waiting", {});
  assert.match(unknown.answer, /生成失败/);
});

test("run.failed 优先使用服务端 message，没有时回落到错误码文案", () => {
  const explicit = reduceRunFrame(emptyRunView(), "run.failed", { message: "模型返回 500", code: "RUN_BUDGET_EXCEEDED" });
  assert.equal(explicit.status, "failed");
  assert.equal(explicit.answer, "模型返回 500");

  const coded = reduceRunFrame(emptyRunView(), "run.failed", { code: "CONTEXT_CAPACITY_EXCEEDED" });
  assert.match(coded.answer, /上下文超过模型容量/);
});

test("run.completed 只改变状态，保留最终答案", () => {
  const view = reduceRunFrame(snapshot({ status: "running", content: "答案" }), "run.completed", {});
  assert.equal(view.status, "completed");
  assert.equal(view.answer, "答案");
});

test("运行事件会驱动 agent 步骤面板（检索 + 模型）", () => {
  let view = snapshot({ status: "running" });
  view = reduceRunFrame(view, "retrieval.started", { step_id: "r1", sequence: 2 });
  assert.equal(view.steps.length, 1);
  assert.equal(view.steps[0].title, "检索知识库");
  assert.equal(view.steps[0].state, "running");

  view = reduceRunFrame(view, "retrieval.completed", { step_id: "r1", status: "ok", count: 3, sequence: 3 });
  assert.equal(view.steps[0].state, "ok");
  assert.equal(view.steps[0].count, 3);

  view = reduceRunFrame(view, "model.started", { step_id: "m1", sequence: 4 });
  assert.equal(view.steps[1].title, "整理回答");
  assert.equal(view.steps[1].state, "running");

  const settled = reduceRunFrame(view, "run.completed", {});
  assert.equal(settled.steps[0].state, "ok", "已完成的步骤不会被终态改成失败");
  assert.equal(settled.steps[1].state, "failed", "未完成的模型步骤会被终态收尾");
});

test("updateAssistantMessage 只改写助手消息，用户消息原样保留", () => {
  const messages = [
    { id: undefined, role: "user" as const, content: "我的问题" },
    { id: undefined, role: "assistant" as const, content: "", status: "generating" },
  ];
  const view: RunView = { ...emptyRunView(), answer: "最终答案", status: "completed", messageId: "answer-1" };
  assert.deepEqual(updateAssistantMessage(messages, view), [
    { id: undefined, role: "user", content: "我的问题" },
    { id: "answer-1", role: "assistant", content: "最终答案", status: "completed" },
  ]);
});

test("已有 ID 的助手消息只在 ID 匹配时被更新，历史消息不被污染", () => {
  const messages = [
    { id: "answer-old", role: "assistant" as const, content: "旧回答", status: "completed" },
    { id: "answer-new", role: "assistant" as const, content: "", status: "generating" },
  ];
  const view: RunView = { ...emptyRunView(), answer: "新回答", status: "completed", messageId: "answer-new" };
  assert.deepEqual(updateAssistantMessage(messages, view), [
    messages[0],
    { id: "answer-new", role: "assistant", content: "新回答", status: "completed" },
  ]);
});

test("运行视图没有 messageId 时不会认领任何带 ID 的助手消息", () => {
  const messages = [{ id: "answer-old", role: "assistant" as const, content: "旧回答" }];
  const view: RunView = { ...emptyRunView(), answer: "新回答", status: "completed" };
  assert.deepEqual(updateAssistantMessage(messages, view), messages);
});

test("RunStreamGate 按会话独立递增 epoch，失效后旧 epoch 不再有效", () => {
  const gate = new RunStreamGate();
  const first = gate.begin("c1");
  const other = gate.begin("c2");
  assert.equal(gate.isCurrent("c1", first), true);
  assert.equal(gate.isCurrent("c2", other), true);

  gate.invalidate("c1");
  assert.equal(gate.isCurrent("c1", first), false);
  assert.equal(gate.isCurrent("c2", other), true, "其他会话不受影响");

  const resumed = gate.begin("c1");
  assert.equal(resumed, first + 2, "begin 在失效计数上继续递增");
  assert.equal(gate.isCurrent("c1", resumed), true);
});

test("RunStreamGate 对未知会话的 epoch 一律判定为不当前", () => {
  const gate = new RunStreamGate();
  assert.equal(gate.isCurrent("missing", 0), false);
  assert.equal(gate.isCurrent("missing", 1), false);
});
