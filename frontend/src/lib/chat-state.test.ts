/**
 * chat-state.ts：证明会话选择状态机、提交互斥门、标题裁剪、启动参数解析，
 * 以及消息/会话排序与分页合并的稳定性规则。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  ChatSubmitGate,
  ConversationSelection,
  createDraftConversation,
  deriveConversationTitle,
  mergeMessagePage,
  parseChatLaunch,
  sortConversations,
  sortMessages,
} from "./chat-state";

test("新建对话先落地为没有服务端 ID 的本地草稿", () => {
  const first = createDraftConversation();
  assert.equal(first.id, null);
  assert.equal(first.title, "新对话");
  assert.equal(first.pinned, false);
  assert.equal(Number.isNaN(Date.parse(first.updated_at)), false, "updated_at 必须是可解析的 ISO 时间");

  const second = createDraftConversation();
  assert.notEqual(first, second, "每次都应返回新的草稿对象");
});

test("会话选择只在 ID 真正变化时返回 true", () => {
  const selection = new ConversationSelection();
  assert.equal(selection.currentId, null);
  assert.equal(selection.select("a"), true);
  assert.equal(selection.currentId, "a");
  assert.equal(selection.select("a"), false);
  assert.equal(selection.select("b"), true);
  assert.equal(selection.select(null), true, "回到草稿也算一次切换");
  assert.equal(selection.select(null), false);
});

test("新建会话会直接把当前会话指向新 ID", () => {
  const selection = new ConversationSelection();
  selection.created("new-id");
  assert.equal(selection.currentId, "new-id");
  assert.equal(selection.select("new-id"), false, "刚创建的会话不应触发历史重载");
});

test("提交门按 start → ensure → send 的顺序执行，并把会话与文本交给发送器", async () => {
  const gate = new ChatSubmitGate();
  const steps: string[] = [];
  const seen: { text: string; conversation: { id: string } | null } = { text: "", conversation: null };

  await gate.submit(
    "如何证明贪心正确？",
    async (text) => {
      steps.push("ensure");
      assert.equal(text, "如何证明贪心正确？");
      return { id: "conv-1" };
    },
    async (conversation, text) => {
      steps.push("send");
      seen.conversation = conversation;
      seen.text = text;
    },
    { onStart: () => steps.push("start"), onCreateFailure: () => steps.push("failure") },
  );

  assert.deepEqual(steps, ["start", "ensure", "send"]);
  assert.deepEqual(seen, { conversation: { id: "conv-1" }, text: "如何证明贪心正确？" });
});

test("创建会话失败时回调带回原始文本与错误，且不发送消息", async () => {
  const gate = new ChatSubmitGate();
  const error = new Error("offline");
  let failure: { text?: string; error?: unknown } = {};
  let sends = 0;

  await gate.submit(
    "原问题",
    async () => {
      throw error;
    },
    async () => {
      sends += 1;
    },
    {
      onStart: () => undefined,
      onCreateFailure: (text, reason) => {
        failure = { text, error: reason };
      },
    },
  );

  assert.deepEqual(failure, { text: "原问题", error });
  assert.equal(sends, 0);
});

test("一次失败后提交门恢复空闲，可以直接重试", async () => {
  const gate = new ChatSubmitGate();
  let attempts = 0;
  let sent = 0;
  const callbacks = { onStart: () => undefined, onCreateFailure: () => undefined };

  await gate.submit("q", async () => {
    attempts += 1;
    throw new Error("boom");
  }, async () => {
    sent += 1;
  }, callbacks);

  await gate.submit("q", async () => ({ id: "ok" }), async () => {
    sent += 1;
  }, callbacks);

  assert.equal(attempts, 1);
  assert.equal(sent, 1);
});

test("首次发送还在创建会话时，第二次提交被直接忽略", async () => {
  const gate = new ChatSubmitGate();
  let release!: (conversation: { id: string }) => void;
  let creations = 0;
  const sent: string[] = [];
  const callbacks = { onStart: () => undefined, onCreateFailure: () => undefined };

  const ensure = () => {
    creations += 1;
    return new Promise<{ id: string }>((resolve) => {
      release = resolve;
    });
  };

  const first = gate.submit("q", ensure, async (conversation) => {
    sent.push(conversation.id);
  }, callbacks);
  await gate.submit("q", ensure, async (conversation) => {
    sent.push(conversation.id);
  }, callbacks);

  assert.equal(creations, 1);
  release({ id: "conv-1" });
  await first;
  assert.deepEqual(sent, ["conv-1"]);
});

test("发送器抛错时提交门仍会释放，后续提交不被永久锁死", async () => {
  const gate = new ChatSubmitGate();
  const callbacks = { onStart: () => undefined, onCreateFailure: () => undefined };

  await assert.rejects(
    gate.submit("q", async () => ({ id: "c1" }), async () => {
      throw new Error("send failed");
    }, callbacks),
    /send failed/,
  );

  let sent = false;
  await gate.submit("q", async () => ({ id: "c2" }), async () => {
    sent = true;
  }, callbacks);
  assert.equal(sent, true);
});

test("标题裁剪会折叠空白并只截断超长问题", () => {
  assert.equal(deriveConversationTitle("  如何   证明贪心  "), "如何 证明贪心");
  assert.equal(deriveConversationTitle("短问题"), "短问题");
  assert.equal(deriveConversationTitle(""), "");
  assert.equal(deriveConversationTitle("字".repeat(24)), "字".repeat(24), "恰好 24 字不截断");
  assert.equal(deriveConversationTitle("字".repeat(25)), `${"字".repeat(24)}…`);
});

test("启动参数解析识别题目模式、忽略非法模式", () => {
  assert.deepEqual(parseChatLaunch("?problem_id=abc&mode=acm_solution"), {
    conversationId: null,
    problemId: "abc",
    mode: "acm_solution",
  });
  assert.deepEqual(parseChatLaunch("?problem_id=abc&mode=acm_analysis"), {
    conversationId: null,
    problemId: "abc",
    mode: "acm_analysis",
  });
  assert.deepEqual(parseChatLaunch("?problem_id=abc&mode=invalid"), {
    conversationId: null,
    problemId: "abc",
    mode: "normal",
  });
  assert.deepEqual(parseChatLaunch("?mode=acm_analysis"), {
    conversationId: null,
    problemId: null,
    mode: "normal",
  });
  assert.deepEqual(parseChatLaunch(""), { conversationId: null, problemId: null, mode: "normal" });
});

test("带 conversation_id 时忽略题目与模式，避免串会话", () => {
  assert.deepEqual(parseChatLaunch("?conversation_id=saved-1&problem_id=abc&mode=acm_solution"), {
    conversationId: "saved-1",
    problemId: null,
    mode: "normal",
  });
});

test("空 conversation_id 视为没有会话", () => {
  assert.deepEqual(parseChatLaunch("?conversation_id=&problem_id=abc"), {
    conversationId: null,
    problemId: "abc",
    mode: "normal",
  });
});

test("消息按 position 排序，优先于时间戳", () => {
  const sorted = sortMessages([
    { id: "b", role: "assistant" as const, position: 2, created_at: "2026-01-01T00:00:00Z" },
    { id: "a", role: "user" as const, position: 1, created_at: "2026-12-31T00:00:00Z" },
  ]);
  assert.deepEqual(sorted.map((item) => item.id), ["a", "b"]);
});

test("没有 position 时按时间排序，时间相同则用户消息在前", () => {
  const sorted = sortMessages([
    { id: "assistant", role: "assistant" as const, created_at: "2024-01-01T00:00:00.000Z" },
    { id: "user", role: "user" as const, created_at: "2024-01-01T00:00:00.000Z" },
    { id: "older", role: "user" as const, created_at: "2023-12-31T23:59:59.000Z" },
  ]);
  assert.deepEqual(sorted.map((item) => item.id), ["older", "user", "assistant"]);
});

test("时间戳缺失或非法时保持原有顺序（比较结果为 0）", () => {
  const sorted = sortMessages([
    { id: "1", role: "user" as const, created_at: "not-a-date" },
    { id: "2", role: "assistant" as const },
    { id: "3", role: "user" as const, created_at: "2026-01-01T00:00:00Z" },
  ]);
  // 第一个比较已返回 0，稳定排序不应把可比较的项挤乱。
  assert.deepEqual(sorted.map((item) => item.id), ["1", "2", "3"]);
});

test("排序不修改入参数组", () => {
  const messages = [
    { id: "2", role: "user" as const, created_at: "2026-01-02T00:00:00Z" },
    { id: "1", role: "user" as const, created_at: "2026-01-01T00:00:00Z" },
  ];
  const snapshot = messages.map((item) => item.id);
  sortMessages(messages);
  assert.deepEqual(messages.map((item) => item.id), snapshot);
});

test("历史分页合并按 ID 去重，旧页在前、新页在后", () => {
  const older = [
    { id: "1", role: "user" as const, created_at: "2026-01-01T00:00:00Z" },
    { id: "2", role: "assistant" as const, created_at: "2026-01-01T00:00:01Z" },
  ];
  const current = [
    { id: "2", role: "assistant" as const, created_at: "2026-01-01T00:00:01Z" },
    { id: "3", role: "user" as const, created_at: "2026-01-01T00:00:02Z" },
  ];
  assert.deepEqual(mergeMessagePage(current, older).map((item) => item.id), ["1", "2", "3"]);
});

test("没有 ID 的消息不会被去重丢弃", () => {
  const current: Array<{ role: "user" | "assistant"; content: string }> = [
    { role: "assistant", content: "临时回答" },
  ];
  const older: Array<{ role: "user" | "assistant"; content: string }> = [
    { role: "user", content: "历史问题" },
  ];
  const merged = mergeMessagePage(current, older);
  assert.equal(merged.length, 2);
  assert.deepEqual(merged.map((item) => item.role), ["user", "assistant"]);
});

test("合并时按服务端 position 保持同时间戳消息的顺序", () => {
  const sameTime = "2026-09-30T00:00:00Z";
  const older = [
    { id: "first-user", role: "user" as const, position: 10, created_at: sameTime },
    { id: "first-answer", role: "assistant" as const, position: 11, created_at: sameTime },
  ];
  const current = [
    { id: "second-user", role: "user" as const, position: 12, created_at: sameTime },
    { id: "second-answer", role: "assistant" as const, position: 13, created_at: sameTime },
  ];
  assert.deepEqual(mergeMessagePage(current, older).map((item) => item.id), [
    "first-user",
    "first-answer",
    "second-user",
    "second-answer",
  ]);
});

test("会话列表置顶优先，其余按更新时间倒序", () => {
  const sorted = sortConversations([
    { id: "old", title: "old", updated_at: "2024-01-03", pinned: false },
    { id: "pinned-old", title: "pinned-old", updated_at: "2024-01-01", pinned: true },
    { id: "pinned-new", title: "pinned-new", updated_at: "2024-01-05", pinned: true },
    { id: "new", title: "new", updated_at: "2024-01-04", pinned: false },
  ]);
  assert.deepEqual(sorted.map((item) => item.id), ["pinned-new", "pinned-old", "new", "old"]);
});

test("会话排序不修改原数组，且缺失 pinned 视为未置顶", () => {
  const conversations = [
    { id: "a", title: "a", updated_at: "2024-01-01" },
    { id: "b", title: "b", updated_at: "2024-01-02", pinned: true },
  ];
  const sorted = sortConversations(conversations);
  assert.deepEqual(sorted.map((item) => item.id), ["b", "a"]);
  assert.deepEqual(conversations.map((item) => item.id), ["a", "b"]);
});
