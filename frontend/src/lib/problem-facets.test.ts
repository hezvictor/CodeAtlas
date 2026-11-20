import assert from "node:assert/strict";
import test from "node:test";
import { defaultDifficulties, difficultyOptions, tagSuggestions } from "./problem-facets";

test("difficulty options keep the seeded levels and add library values", () => {
  assert.deepEqual(difficultyOptions(null), defaultDifficulties);
  assert.deepEqual(difficultyOptions({ difficulties: ["提高", "简单"], tags: [] }), [...defaultDifficulties, "提高"]);
  assert.deepEqual(difficultyOptions({ difficulties: ["基础", " 基础 ", ""], tags: [] }), [...defaultDifficulties, "基础"]);
});

test("tag suggestions are trimmed and deduplicated", () => {
  assert.deepEqual(tagSuggestions(null), []);
  assert.deepEqual(tagSuggestions({ difficulties: [], tags: ["数学", " 数学 ", "贪心", ""] }), ["数学", "贪心"]);
});
