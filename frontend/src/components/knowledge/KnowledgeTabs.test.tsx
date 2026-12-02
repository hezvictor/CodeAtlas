/**
 * KnowledgeTabs.tsx：证明两个固定用途桶的文案、计数与选中态。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import KnowledgeTabs from "./KnowledgeTabs";

Object.assign(globalThis, { React });

test("资料与代码两个桶都渲染说明和计数", () => {
  const html = renderToStaticMarkup(<KnowledgeTabs kind="material" counts={{ material: 3, code: 1 }} onChange={() => undefined} />);
  assert.match(html, /资料<b>3<\/b>/);
  assert.match(html, /代码<b>1<\/b>/);
  assert.match(html, /所有聊天模式都会读取/);
  assert.match(html, /只在 ACM 解题生成代码时作为风格参照/);
  assert.match(html, /role="tab" aria-selected="true"/);
});

test("切换桶后代码页为选中态", () => {
  const html = renderToStaticMarkup(<KnowledgeTabs kind="code" counts={{ material: 0, code: 2 }} onChange={() => undefined} />);
  assert.match(html, /role="tab" aria-selected="false"[^>]*>[\s\S]*资料/);
  assert.match(html, /role="tab" aria-selected="true"[^>]*>[\s\S]*代码/);
});
