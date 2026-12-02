/**
 * model-list.ts：证明模型名称过滤的大小写不敏感、trim 与「空查询不复制数组」。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { filterModels } from "./model-list";

const models = [
  { id: "1", name: "gpt-4o" },
  { id: "2", name: "Qwen3-32B" },
  { id: "3", name: "gpt-4o-mini" },
  { id: "4", name: "本地-embedding" },
];

test("空查询与纯空白查询原样返回同一个数组，避免无意义的重渲染", () => {
  assert.equal(filterModels(models, ""), models);
  assert.equal(filterModels(models, "   "), models);
});

test("名称匹配不区分大小写并会 trim 查询串", () => {
  assert.deepEqual(filterModels(models, " GPT-4O ").map((model) => model.id), ["1", "3"]);
  assert.deepEqual(filterModels(models, "qwen").map((model) => model.id), ["2"]);
});

test("查询串做子串匹配而不是前缀匹配", () => {
  assert.deepEqual(filterModels(models, "4o-mini").map((model) => model.id), ["3"]);
});

test("中文名称同样可以匹配", () => {
  assert.deepEqual(filterModels(models, "embedding").map((model) => model.id), ["4"]);
});

test("没有匹配时返回空数组而不是 null", () => {
  assert.deepEqual(filterModels(models, "claude"), []);
});

test("过滤不修改原数组，且保留原始对象引用", () => {
  const result = filterModels(models, "gpt");
  assert.equal(models.length, 4);
  assert.equal(result.length, 2);
  assert.equal(result[0], models[0]);
});
