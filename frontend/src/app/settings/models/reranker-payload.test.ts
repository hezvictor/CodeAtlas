/**
 * reranker-payload.ts：证明重排序器配置在「保留旧密钥」与「写入新密钥」
 * 两种编辑场景下构造的请求体，避免把空字符串当作新密钥提交。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { rerankerPayload } from "./reranker-payload";

test("未输入新密钥时请求体完全不包含 api_key 字段", () => {
  const payload = rerankerPayload("https://provider.example/v1", "ranker", "");
  assert.deepEqual(payload, {
    base_url: "https://provider.example/v1",
    model_name: "ranker",
  });
  assert.equal("api_key" in payload, false, "省略而不是提交空字符串，否则会覆盖已保存的密钥");
});

test("输入新密钥时一并提交", () => {
  assert.deepEqual(rerankerPayload("https://provider.example/v1", "ranker", "sk-new"), {
    base_url: "https://provider.example/v1",
    model_name: "ranker",
    api_key: "sk-new",
  });
});

test("不含空白的纯空白密钥仍被视为「已输入」，现状会原样提交", () => {
  // 记录当前行为：实现用真值判断，空白字符串会作为密钥提交。
  const payload = rerankerPayload("https://base", "model", " ");
  assert.deepEqual(payload, { base_url: "https://base", model_name: "model", api_key: " " });
});

test("base_url 与 model_name 原样透传（不在前端做规范化）", () => {
  const payload = rerankerPayload("  https://Base/ ", "Ranker ", "k");
  assert.equal(payload.base_url, "  https://Base/ ");
  assert.equal(payload.model_name, "Ranker ");
});

test("每次调用返回新的普通对象，互不影响", () => {
  const first = rerankerPayload("b", "m", "k");
  const second = rerankerPayload("b", "m", "k");
  assert.notEqual(first, second);
  assert.deepEqual(first, second);
});
