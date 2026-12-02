/**
 * chat-context.ts：证明会话上下文恢复只取「最新一条」消息的模式/语言，
 * 而题目沿用最近一条带 problem_id 的消息；空历史必须回到安全默认值。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  emptyConversationContext,
  restoreConversationContext,
  type ChatMode,
  type SolutionLanguage,
} from "./chat-context";

type Message = { problem_id?: string | null; mode?: ChatMode; solution_language?: SolutionLanguage | null };

test("空上下文的默认值是普通模式且不带题目与语言", () => {
  assert.deepEqual(emptyConversationContext(), {
    mode: "normal",
    problemId: null,
    solutionLanguage: null,
    citations: [],
    before: null,
    hasMore: false,
  });
});

test("每次调用都返回独立对象，避免调用方改坏共享状态", () => {
  const first = emptyConversationContext();
  first.citations.push("x");
  first.mode = "acm_solution";
  const second = emptyConversationContext();
  assert.deepEqual(second.citations, []);
  assert.equal(second.mode, "normal");
});

test("没有历史消息时等价于空上下文", () => {
  assert.deepEqual(restoreConversationContext([]), emptyConversationContext());
});

test("最新消息决定模式与解题语言", () => {
  const context = restoreConversationContext([
    { problem_id: "p-1", mode: "acm_analysis", solution_language: "java" },
    { problem_id: "p-1", mode: "acm_solution", solution_language: "python" },
  ]);
  assert.equal(context.mode, "acm_solution");
  assert.equal(context.solutionLanguage, "python");
  assert.equal(context.problemId, "p-1");
});

test("最新消息没有 problem_id 时沿用更早消息里的题目", () => {
  const context = restoreConversationContext([
    { problem_id: "p-1", mode: "acm_analysis", solution_language: null },
    { problem_id: null, mode: "normal", solution_language: null },
  ]);
  assert.equal(context.problemId, "p-1");
  assert.equal(context.mode, "normal");
  assert.equal(context.solutionLanguage, null);
});

test("最新消息缺少 mode 时回落到 normal，缺少语言时回落到 null", () => {
  const context = restoreConversationContext([
    { problem_id: "p-1", mode: "acm_solution", solution_language: "cpp" },
    { problem_id: "p-1" },
  ]);
  assert.equal(context.mode, "normal");
  assert.equal(context.solutionLanguage, null);
});

test("problem_id 为空串视为没有题目", () => {
  const context = restoreConversationContext([{ problem_id: "" }]);
  assert.equal(context.problemId, null);
});

test("恢复过程不修改入参数组", () => {
  const messages: Message[] = [
    { problem_id: "p-1", mode: "acm_analysis" },
    { problem_id: "p-2", mode: "normal" },
  ];
  const snapshot = JSON.parse(JSON.stringify(messages));
  restoreConversationContext(messages);
  assert.deepEqual(messages, snapshot);
});

test("恢复结果不携带分页与引用字段，需要由后续请求补齐", () => {
  const context = restoreConversationContext([{ problem_id: "p-1", mode: "acm_analysis" }]);
  assert.deepEqual(context.citations, []);
  assert.equal(context.before, null);
  assert.equal(context.hasMore, false);
});
