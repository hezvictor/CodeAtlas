/**
 * ModeSelector.tsx：证明模式选择器的三种模式文案、展开/收起、选中态，
 * 以及 disabled 时即使 open 也不渲染菜单。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ModeSelector, { chatModeLabels, type ChatMode } from "./ModeSelector";

Object.assign(globalThis, { React });

function render(mode: ChatMode, open: boolean, disabled = false): string {
  return renderToStaticMarkup(
    <ModeSelector mode={mode} open={open} disabled={disabled} onToggle={() => undefined} onChange={() => undefined} />,
  );
}

test("导出的模式标签覆盖普通 / ACM 分析 / ACM 解题", () => {
  assert.deepEqual(chatModeLabels, {
    normal: "普通模式",
    acm_analysis: "ACM 分析",
    acm_solution: "ACM 解题",
  });
});

test("收起状态只渲染当前模式的触发按钮", () => {
  const html = render("acm_analysis", false);
  assert.match(html, /<button class="mode" type="button" aria-expanded="false">⌘ ACM 分析<\/button>/);
  assert.doesNotMatch(html, /mode-menu/);
});

test("展开后渲染三种模式，当前模式带 selected 样式与说明", () => {
  const html = render("acm_solution", true);

  assert.match(html, /aria-expanded="true"/);
  assert.match(html, /<div class="mode-menu">/);
  assert.equal(html.match(/<button type="button"/g)?.length, 3);
  assert.match(html, /普通模式<small>通用问答，可选题目和知识库<\/small>/);
  assert.match(html, /ACM 分析<small>拆解题目，不输出完整代码<\/small>/);
  assert.match(html, /<button type="button" class="selected">ACM 解题<small>选择语言后生成竞赛代码<\/small>/);
  assert.match(html, /<button type="button" class="">普通模式/);
});

test("每个模式都能作为当前模式显示在触发按钮上", () => {
  assert.match(render("normal", false), /⌘ 普通模式/);
  assert.match(render("acm_analysis", false), /⌘ ACM 分析/);
  assert.match(render("acm_solution", false), /⌘ ACM 解题/);
});

test("disabled 时触发按钮禁用，即使 open 也不渲染菜单", () => {
  const html = render("normal", true, true);

  assert.match(html, /<button class="mode" type="button" disabled="" aria-expanded="true">⌘ 普通模式<\/button>/);
  assert.doesNotMatch(html, /mode-menu/);
});
