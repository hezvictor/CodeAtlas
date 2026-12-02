/**
 * LanguageDialog.tsx：证明 ACM 解题的语言选择弹窗包含三种语言、可访问性属性
 * 与关闭入口，且每种语言都有说明文案。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import LanguageDialog from "./LanguageDialog";

Object.assign(globalThis, { React });

function render(): string {
  return renderToStaticMarkup(<LanguageDialog onSelect={() => undefined} onClose={() => undefined} />);
}

test("弹窗声明 dialog 语义并通过 aria-labelledby 关联标题", () => {
  const html = render();
  assert.match(html, /role="dialog"/);
  assert.match(html, /aria-modal="true"/);
  assert.match(html, /aria-labelledby="language-title"/);
  assert.match(html, /<h2 id="language-title">选择编程语言<\/h2>/);
});

test("提供 C++ / Java / Python 三个选项及说明", () => {
  const html = render();
  assert.equal(html.match(/<button>/g)?.length, 3);
  assert.match(html, /<strong>C\+\+<\/strong><small>适合大多数竞赛题<\/small>/);
  assert.match(html, /<strong>Java<\/strong><small>标准 Main 类入口<\/small>/);
  assert.match(html, /<strong>Python<\/strong><small>简洁的竞赛输入输出<\/small>/);
});

test("弹窗有关闭按钮和背景遮罩语义", () => {
  const html = render();
  assert.match(html, /aria-label="关闭语言选择"/);
  assert.match(html, /<div class="dialog-backdrop" role="presentation">/);
});

test("说明文字提示选择后会用对应语言生成代码", () => {
  assert.match(render(), /选择后将使用对应语言生成竞赛代码。/);
});
