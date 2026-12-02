import test from "node:test";
import assert from "node:assert/strict";

import {
  canEnable,
  configsOfKind,
  enabledConfig,
  enabledSummary,
  formatContextWindow,
  formatTestedAt,
  MODEL_KINDS,
  statusLabel,
  statusTone,
  parseContextWindow,
  type ModelConfig,
} from "./model-config";

function config(overrides: Partial<ModelConfig> = {}): ModelConfig {
  return {
    id: "c1",
    kind: "chat",
    name: "DeepSeek",
    base_url: "https://api.deepseek.com/v1",
    model_name: "deepseek-chat",
    context_window_tokens: null,
    enabled: false,
    status: "unverified",
    verification_error: null,
    last_tested_at: null,
    has_api_key: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

test("三类模型都有标签和说明", () => {
  assert.deepEqual(MODEL_KINDS.map(item => item.id), ["chat", "embedding", "reranker"]);
  for (const item of MODEL_KINDS) {
    assert.ok(item.label);
    assert.ok(item.description);
  }
});

test("状态文案和色调覆盖四种状态", () => {
  assert.equal(statusLabel("verified"), "连接成功");
  assert.equal(statusLabel("unsupported"), "不支持自动测试");
  assert.equal(statusLabel("failed"), "连接失败");
  assert.equal(statusLabel("unverified"), "待测试");
  assert.equal(statusLabel("mystery"), "待测试");
  assert.equal(statusTone("verified"), "ready");
  assert.equal(statusTone("unsupported"), "warning");
  assert.equal(statusTone("failed"), "error");
  assert.equal(statusTone("unverified"), "idle");
});

test("只有 verified / unsupported 可以启用", () => {
  assert.equal(canEnable("verified"), true);
  assert.equal(canEnable("unsupported"), true);
  assert.equal(canEnable("unverified"), false);
  assert.equal(canEnable("failed"), false);
});

test("按类型过滤并找到唯一启用卡片", () => {
  const rows = [
    config({ id: "c1", kind: "chat", enabled: true, name: "聊天 A" }),
    config({ id: "c2", kind: "embedding", name: "向量 A" }),
    config({ id: "c3", kind: "chat", name: "聊天 B" }),
  ];
  assert.deepEqual(configsOfKind(rows, "chat").map(item => item.id), ["c1", "c3"]);
  assert.equal(enabledConfig(rows, "chat")?.name, "聊天 A");
  assert.equal(enabledConfig(rows, "embedding"), undefined);
  assert.equal(enabledSummary(rows, "chat"), "当前启用：聊天 A");
  assert.equal(enabledSummary(rows, "embedding"), "当前没有启用卡片");
});

test("上下文窗口格式化与解析", () => {
  assert.equal(formatContextWindow(null), "");
  assert.equal(formatContextWindow(128000), "128k 上下文");
  assert.equal(formatContextWindow(512), "512 tokens");
  assert.equal(parseContextWindow(""), null);
  assert.equal(parseContextWindow("64000"), 64000);
  assert.equal(parseContextWindow("255"), undefined);
  assert.equal(parseContextWindow("2000001"), undefined);
  assert.equal(parseContextWindow("abc"), undefined);
});

test("测试时间格式化对空值和非法值安全", () => {
  assert.equal(formatTestedAt(null), "");
  assert.equal(formatTestedAt("not-a-date"), "");
  assert.match(formatTestedAt("2026-01-01T00:00:00Z"), /最近测试/);
});
