/**
 * problem-facets.ts：证明难度与标签候选的合并策略——内置难度永远存在、
 * 自定义值追加在后、空白与重复被清理，且不修改传入的 facets。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { defaultDifficulties, difficultyOptions, tagSuggestions } from "./problem-facets";

test("内置难度就是题库模板使用的四档", () => {
  assert.deepEqual(defaultDifficulties, ["入门", "简单", "中等", "困难"]);
});

test("facets 为空时只返回内置难度", () => {
  assert.deepEqual(difficultyOptions(null), defaultDifficulties);
  assert.deepEqual(difficultyOptions({ difficulties: [], tags: [] }), defaultDifficulties);
});

test("自定义难度追加在内置难度之后并去重", () => {
  assert.deepEqual(difficultyOptions({ difficulties: ["提高", "简单"], tags: [] }), [
    ...defaultDifficulties,
    "提高",
  ]);
});

test("自定义难度会 trim 并过滤空串", () => {
  assert.deepEqual(difficultyOptions({ difficulties: ["  基础  ", "", "   "], tags: [] }), [
    ...defaultDifficulties,
    "基础",
  ]);
});

test("自定义难度内部重复只保留第一次出现", () => {
  assert.deepEqual(difficultyOptions({ difficulties: ["提高", " 提高 ", "提高"], tags: [] }), [
    ...defaultDifficulties,
    "提高",
  ]);
});

test("标签候选为空或缺失时返回空数组", () => {
  assert.deepEqual(tagSuggestions(null), []);
  assert.deepEqual(tagSuggestions({ difficulties: [], tags: [] }), []);
});

test("标签候选会 trim、去重并过滤空串，且保持首次出现顺序", () => {
  assert.deepEqual(
    tagSuggestions({ difficulties: [], tags: ["数学", " 数学 ", "贪心", "", "  ", "贪心"] }),
    ["数学", "贪心"],
  );
});

test("两个函数都不修改传入的 facets 对象", () => {
  const facets = { difficulties: ["  提高  ", "提高"], tags: [" 数学 ", "数学"] };
  const snapshot = JSON.parse(JSON.stringify(facets));
  difficultyOptions(facets);
  tagSuggestions(facets);
  assert.deepEqual(facets, snapshot);
});
