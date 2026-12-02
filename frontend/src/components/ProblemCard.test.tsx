/**
 * ProblemCard.tsx：证明题目卡片的标题链接、来源标签、难度、语言与标签展示，
 * 以及默认题 / 用户题在来源文案上的区分。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ProblemCard, { type ProblemSummary } from "./ProblemCard";

Object.assign(globalThis, { React });

function problem(overrides: Partial<ProblemSummary> = {}): ProblemSummary {
  return {
    id: "problem-1",
    owner_user_id: "user-1",
    source_type: "default",
    slug: "a-plus-b",
    title: "A + B",
    difficulty: "简单",
    tags: ["数组", "模拟"],
    supported_languages: ["cpp", "java", "python"],
    ...overrides,
  };
}

function render(overrides: Partial<ProblemSummary> = {}): string {
  return renderToStaticMarkup(
    <ProblemCard problem={problem(overrides)} onEdit={() => undefined} onDelete={() => undefined} />,
  );
}

test("标题与查看入口都指向题目详情页", () => {
  const html = render();
  assert.match(html, /<a class="problem-title" href="\/problems\/problem-1">A \+ B<\/a>/);
  assert.match(html, /<a class="icon-button" href="\/problems\/problem-1">查看<\/a>/);
});

test("展示题目 ID、难度与用 · 连接的支持语言", () => {
  const html = render();
  assert.match(html, /title="problem-1"><span>ID<\/span><code>problem-1<\/code>/);
  assert.match(html, /<span class="problem-difficulty">简单<\/span>/);
  assert.match(html, /<span class="muted">cpp · java · python<\/span>/);
});

test("默认题来源显示注册默认，用户题显示我创建的", () => {
  assert.match(render({ source_type: "default" }), /<span class="problem-source">注册默认<\/span>/);
  assert.match(render({ source_type: "user" }), /<span class="problem-source">我创建的<\/span>/);
  // 未知来源走 else 分支，同样视为我创建的。
  assert.match(render({ source_type: "imported" }), /<span class="problem-source">我创建的<\/span>/);
});

test("标签逐个渲染为独立节点", () => {
  const html = render();
  assert.match(html, /<div class="problem-tags"><span>数组<\/span><span>模拟<\/span><\/div>/);
});

test("空标签与空语言列表不会渲染出空节点", () => {
  const html = render({ tags: [], supported_languages: [] });
  assert.match(html, /<div class="problem-tags"><\/div>/);
  assert.match(html, /<span class="muted"><\/span>/);
});

test("编辑与删除按钮始终存在，供父组件接管交互", () => {
  const html = render();
  assert.match(html, /<button class="icon-button" type="button">编辑<\/button>/);
  assert.match(html, /<button class="icon-button danger" type="button">删除<\/button>/);
});

test("题目标题中的 HTML 被转义，不会注入卡片", () => {
  const html = render({ title: "<img src=x onerror=alert(1)>" });
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
});
