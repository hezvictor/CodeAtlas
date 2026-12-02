/**
 * composer.ts：证明 @ 题目的触发规则、触发词清理与工具栏插入，
 * 以及输入框摘要不会泄露无关状态。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { applyMention, composerSummary, detectMention, insertMentionTrigger } from "./composer";

test("行首或空白后的 @ 会打开候选，并取到查询词", () => {
  assert.deepEqual(detectMention("@二分", 3), { start: 0, query: "二分" });
  assert.deepEqual(detectMention("帮我看看 @二分查找", 11), { start: 5, query: "二分查找" });
});

test("邮箱里的 @ 不会触发候选", () => {
  assert.equal(detectMention("me@example.com", 14), null);
});

test("查询词包含空白或超长时视为没有候选", () => {
  assert.equal(detectMention("@二分 查找", 6), null);
  assert.equal(detectMention(`@${"a".repeat(25)}`, 26), null);
});

test("光标在 @ 之前时不触发", () => {
  assert.equal(detectMention("@二分", 0), null);
});

test("选中题目后只移除触发词，正文其余内容保留", () => {
  assert.equal(applyMention("帮我看看 @二分", { start: 5, query: "二分" }), "帮我看看");
  assert.equal(applyMention("@二分 这题怎么做", { start: 0, query: "二分" }), " 这题怎么做".trim());
});

test("触发词夹在中间时，前后文本都会保留", () => {
  assert.equal(applyMention("先看 @二分 再说", { start: 3, query: "二分" }), "先看  再说".replace(/\s{2,}/g, " "));
});

test("工具栏插入 @ 后光标落在 @ 之后", () => {
  assert.deepEqual(insertMentionTrigger("你好", 2), { value: "你好@", caret: 3 });
  assert.deepEqual(insertMentionTrigger("", 0), { value: "@", caret: 1 });
});

test("输入框摘要只列出已选题目、语言与临时文件数", () => {
  assert.equal(composerSummary({ fileCount: 0 }), "");
  assert.equal(composerSummary({ problemTitle: "两数之和", fileCount: 0 }), "@两数之和");
  assert.equal(composerSummary({ problemTitle: "两数之和", languageLabel: "C++", fileCount: 2 }), "@两数之和 · C++ · 2 个临时文件");
});
