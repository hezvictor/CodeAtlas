import test from "node:test";
import assert from "node:assert/strict";

import {
  canEnable,
  configsOfKind,
  enabledConfig,
  enabledSummary,
  enableHint,
  formatContextWindow,
  formatTestedAt,
  formatUsabilityAt,
  MODEL_KINDS,
  statusLabel,
  statusTone,
  parseContextWindow,
  toolCapabilityLabel,
  toolCapabilityTone,
  usabilityLabel,
  usabilityTone,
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
    usability_status: "unverified",
    usability_error: null,
    usability_tested_at: null,
    tool_capability: "unknown",
    tool_probe_error: null,
    tool_tested_at: null,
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

test("连接和模型可用性都通过才允许启用", () => {
  assert.equal(canEnable("verified", "verified"), true);
  assert.equal(canEnable("unsupported", "verified"), true);
  assert.equal(canEnable("verified", "unverified"), false);
  assert.equal(canEnable("unsupported", "failed"), false);
  assert.equal(canEnable("unverified", "verified"), false);
  assert.equal(canEnable("failed", "verified"), false);

  assert.match(enableHint("unverified", "unverified"), /测试连接/);
  assert.match(enableHint("verified", "unverified"), /可用性测试/);
  assert.match(enableHint("verified", "verified"), /启用/);
});

test("模型可用性状态有独立文案和色调", () => {
  assert.equal(usabilityLabel("verified"), "模型可用");
  assert.equal(usabilityLabel("failed"), "模型不可用");
  assert.equal(usabilityLabel("unverified"), "模型未验证");
  assert.equal(usabilityLabel("mystery"), "模型未验证");
  assert.equal(usabilityTone("verified"), "ready");
  assert.equal(usabilityTone("failed"), "error");
  assert.equal(usabilityTone("unverified"), "idle");
});

test("工具能力有独立文案和色调", () => {
  assert.equal(toolCapabilityLabel("verified"), "支持工具");
  assert.equal(toolCapabilityLabel("unsupported"), "仅聊天");
  assert.equal(toolCapabilityLabel("failed"), "工具调用异常");
  assert.equal(toolCapabilityLabel("unknown"), "工具能力未验证");
  assert.equal(toolCapabilityTone("verified"), "ready");
  assert.equal(toolCapabilityTone("unsupported"), "warning");
  assert.equal(toolCapabilityTone("failed"), "error");
  assert.equal(toolCapabilityTone("unknown"), "idle");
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
  assert.equal(formatUsabilityAt(null), "");
  assert.match(formatUsabilityAt("2026-01-01T00:00:00Z"), /最近可用性测试/);
});
