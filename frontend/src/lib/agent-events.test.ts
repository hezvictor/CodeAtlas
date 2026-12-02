/**
 * agent-events.ts：证明运行步骤归并（tool / model / retrieval 三类事件）、
 * 终态收尾、乱序去重、标题映射，以及模型能力文案与错误码文案的全部分支。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  capabilityLabel,
  modelIsChatReady,
  reduceAgentEvent,
  runErrorMessage,
  type AgentStep,
} from "./agent-events";

function stepIds(steps: AgentStep[]) {
  return steps.map((step) => step.id);
}

test("tool.started 新建步骤并标记为进行中", () => {
  const steps = reduceAgentEvent([], "tool.started", {
    step_id: "s1",
    tool: "search_knowledge",
    sequence: 1,
  });
  assert.deepEqual(steps, [
    {
      id: "s1",
      title: "补充检索知识库",
      state: "running",
      sequence: 1,
      count: undefined,
    },
  ]);
});

test("tool.completed 就地更新同一步骤而不是追加", () => {
  let steps = reduceAgentEvent([], "tool.started", { step_id: "s1", tool: "search_knowledge", sequence: 1 });
  steps = reduceAgentEvent(steps, "tool.completed", {
    step_id: "s1",
    status: "ok",
    sequence: 2,
    count: 4,
  });
  assert.equal(steps.length, 1);
  assert.equal(steps[0].state, "ok");
  assert.equal(steps[0].count, 4);
  assert.equal(steps[0].sequence, 2);
});

test("completed 的状态按 no_hit / ok / 其余失败三档映射", () => {
  const completed = (status?: string) =>
    reduceAgentEvent([], "tool.completed", { step_id: "s1", status, sequence: 1 })[0].state;
  assert.equal(completed("no_hit"), "no_hit");
  assert.equal(completed("ok"), "ok");
  assert.equal(completed("failed"), "failed");
  assert.equal(completed(undefined), "failed", "缺少 status 时不能假装成功");
});

test("retrying 事件把步骤标记为正在重试", () => {
  const steps = reduceAgentEvent([], "tool.retrying", { step_id: "s1", sequence: 1 });
  assert.equal(steps[0].state, "retrying");
});

test("乱序或重复的旧序号事件被丢弃", () => {
  let steps = reduceAgentEvent([], "tool.started", { step_id: "s1", sequence: 5 });
  steps = reduceAgentEvent(steps, "tool.completed", { step_id: "s1", status: "ok", sequence: 5 });
  assert.equal(steps[0].state, "running", "相同序号视为过期重放");
  steps = reduceAgentEvent(steps, "tool.completed", { step_id: "s1", status: "ok", sequence: 4 });
  assert.equal(steps[0].state, "running");
  steps = reduceAgentEvent(steps, "tool.completed", { step_id: "s1", status: "ok", sequence: 6 });
  assert.equal(steps[0].state, "ok");
});

test("缺少 step_id 或事件名不匹配时原样返回", () => {
  const existing = reduceAgentEvent([], "tool.started", { step_id: "s1", sequence: 1 });
  assert.equal(reduceAgentEvent(existing, "tool.started", { sequence: 2 }), existing);
  assert.equal(reduceAgentEvent(existing, "message.final", { step_id: "s2", sequence: 2 }), existing);
  assert.equal(reduceAgentEvent(existing, "tool.updated", { step_id: "s2", sequence: 2 }), existing);
  assert.equal(reduceAgentEvent(existing, "run.started", { step_id: "s2", sequence: 2 }), existing);
});

test("标题按 retrieval / model / tool 优先级映射，未知工具用通用文案", () => {
  const title = (name: string, data: { tool?: string } = {}) =>
    reduceAgentEvent([], name, { step_id: `s-${name}`, sequence: 1, ...data })[0].title;
  assert.equal(title("retrieval.started"), "检索长期知识库");
  assert.equal(title("model.started"), "整理回答");
  assert.equal(title("tool.started", { tool: "search_knowledge" }), "补充检索知识库");
  assert.equal(title("tool.started", { tool: "read_knowledge_context" }), "补充读取相关段落");
  assert.equal(title("tool.started", { tool: "unknown_tool" }), "调用知识库工具");
  assert.equal(title("tool.started"), "调用知识库工具");
});

test("run.completed / run.failed / run.interrupted / run.waiting 收尾所有进行中的步骤", () => {
  const active: AgentStep[] = [
    { id: "s1", title: "甲", state: "running", sequence: 1 },
    { id: "s2", title: "乙", state: "retrying", sequence: 2 },
    { id: "s3", title: "丙", state: "ok", sequence: 3 },
    { id: "s4", title: "丁", state: "no_hit", sequence: 4 },
  ];
  for (const terminal of ["run.completed", "run.failed", "run.interrupted", "run.waiting"]) {
    const settled = reduceAgentEvent(active, terminal, {});
    assert.deepEqual(
      settled.map((step) => step.state),
      ["failed", "failed", "ok", "no_hit"],
      `${terminal} 只应改动 running / retrying`,
    );
    assert.deepEqual(stepIds(settled), stepIds(active), "收尾不改变步骤顺序");
  }
});

test("新的 model.started 把上一轮还在跑的模型步骤标记失败，工具步骤不受影响", () => {
  const steps: AgentStep[] = [
    { id: "model-1", title: "整理回答", state: "running", sequence: 1 },
    { id: "tool-1", title: "补充检索知识库", state: "running", sequence: 2 },
  ];
  const next = reduceAgentEvent(steps, "model.started", { step_id: "model-2", sequence: 3 });
  assert.deepEqual(next.map((step) => [step.id, step.state]), [
    ["model-1", "failed"],
    ["tool-1", "running"],
    ["model-2", "running"],
  ]);
});

test("新步骤追加在尾部，已有步骤保持原有位置", () => {
  let steps = reduceAgentEvent([], "tool.started", { step_id: "s1", sequence: 1 });
  steps = reduceAgentEvent(steps, "tool.started", { step_id: "s2", sequence: 2 });
  steps = reduceAgentEvent(steps, "tool.completed", { step_id: "s1", status: "ok", sequence: 3 });
  assert.deepEqual(stepIds(steps), ["s1", "s2"]);
  assert.equal(steps[0].state, "ok");
});

test("事件里的原始参数（arguments / reasoning）不会进入步骤对象", () => {
  const steps = reduceAgentEvent([], "tool.completed", {
    step_id: "s1",
    status: "ok",
    sequence: 1,
    arguments: '{"secret":"token"}',
    reasoning: "内部推理",
  } as Record<string, unknown>);
  const serialized = JSON.stringify(steps);
  assert.doesNotMatch(serialized, /secret|token|内部推理/);
});

test("modelIsChatReady 要求 verified 状态且 chat 能力 verified", () => {
  assert.equal(modelIsChatReady({ status: "verified", capabilities: { chat: "verified" } }), true);
  assert.equal(modelIsChatReady({ status: "verified", capabilities: { chat: "failed" } }), false);
  assert.equal(modelIsChatReady({ status: "verified", capabilities: {} }), false);
  assert.equal(modelIsChatReady({ status: "verified" }), false);
  assert.equal(modelIsChatReady({ status: "failed", capabilities: { chat: "verified" } }), false);
});

test("capabilityLabel 覆盖工具能力四种状态", () => {
  const label = (capabilities: Record<string, string>) =>
    capabilityLabel({ status: "verified", capabilities: { chat: "verified", ...capabilities } });
  assert.equal(label({ tool_calling: "verified", tool_result: "verified" }), "连接成功 · 支持知识库补查");
  assert.equal(label({ tool_calling: "unsupported", tool_result: "unknown" }), "连接成功 · 服务商不支持工具");
  assert.equal(label({ tool_calling: "failed", tool_result: "unknown" }), "连接成功 · 仅普通聊天");
  assert.equal(label({ tool_calling: "verified", tool_result: "failed" }), "连接成功 · 仅普通聊天");
  assert.equal(label({ tool_calling: "verified", tool_result: "unknown" }), "连接成功 · 工具能力未验证");
  assert.equal(label({}), "连接成功 · 工具能力未验证");
});

test("capabilityLabel 对非就绪状态给出对应的连接文案", () => {
  assert.equal(capabilityLabel({ status: "incomplete" }), "检测未完成，请重试");
  assert.equal(capabilityLabel({ status: "failed" }), "连接验证失败");
  assert.equal(capabilityLabel({ status: "invalid" }), "连接不可用");
  assert.equal(capabilityLabel({ status: "unknown" }), "待检测连接");
});

test("runErrorMessage 覆盖全部已知错误码", () => {
  const codes: Record<string, string> = {
    CONTEXT_CAPACITY_UNKNOWN: "模型容量未知，请减少临时资料后重试。",
    CONTEXT_CAPACITY_EXCEEDED: "上下文超过模型容量，请选择更大容量模型或减少会话资料。全文未被截断。",
    TEMPORARY_CONTEXT_LOST: "临时资料缓存已失效，请重新上传所需文件，再恢复同一次运行。",
    TEMPORARY_QUOTE_LIMIT: "回答引用临时原文超过保存限制，请调整问题后重试。",
    TEMPORARY_CONTENT_PERSISTENCE: "回答包含临时原文，已拦截保存，请调整问题后重试。",
    TEMPORARY_METADATA_PERSISTENCE: "回答含临时文件元数据，已拦截保存。",
    RUN_BUDGET_EXCEEDED: "本次运行达到次数或时间预算，请调整问题后重试。",
    CONTEXT_WAIT_EXPIRED: "等待补充临时资料已超过7天，本次运行结束。",
  };
  for (const [code, message] of Object.entries(codes)) {
    assert.equal(runErrorMessage(code), message);
  }
});

test("未知错误码与空错误码回落到通用失败文案", () => {
  assert.equal(runErrorMessage("SOMETHING_NEW"), "生成失败，请检查模型连接后重试。");
  assert.equal(runErrorMessage(undefined), "生成失败，请检查模型连接后重试。");
  assert.equal(runErrorMessage(""), "生成失败，请检查模型连接后重试。");
});
