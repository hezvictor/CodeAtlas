/**
 * ProblemEditor.tsx：证明题目编辑器在「新建」「编辑完整题目」「编辑只有摘要的题目」
 * 三种入参下的标题、默认值、回填值与语言勾选状态。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ProblemEditor, { type ProblemDetail } from "./ProblemEditor";
import type { ProblemSummary } from "./ProblemCard";

Object.assign(globalThis, { React });

const summary: ProblemSummary = {
  id: "problem-1",
  owner_user_id: "user-1",
  source_type: "user",
  slug: "a-plus-b",
  title: "A + B",
  difficulty: "中等",
  tags: ["数组", "模拟"],
  supported_languages: ["cpp", "java"],
};

const detail: ProblemDetail = {
  ...summary,
  statement: "给定两个整数，输出它们的和。",
  input_description: "一行两个整数。",
  output_description: "一个整数。",
  examples: [{ input: "1 2", output: "3" }],
  constraints: "1 ≤ a, b ≤ 100",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
};

function render(problem: ProblemDetail | ProblemSummary | null): string {
  return renderToStaticMarkup(<ProblemEditor problem={problem} onSaved={() => undefined} onClose={() => undefined} />);
}

test("新建题目时使用 NEW PROBLEM 标题与空表单", () => {
  const html = render(null);

  assert.match(html, /<span class="eyebrow">NEW PROBLEM<\/span>/);
  assert.match(html, /<h2>新建题目<\/h2>/);
  assert.match(html, /aria-label="新建题目"/);
  assert.doesNotMatch(html, /editor-id/, "新建时不应显示题目 ID");
  assert.match(html, /<input required="" value=""/);
  assert.doesNotMatch(html, /form-error/);
});

test("新建题目默认难度为入门，并默认勾选三门语言", () => {
  const html = render(null);

  assert.match(html, /<option selected="">入门<\/option>/);
  assert.equal(html.match(/type="checkbox" checked=""/g)?.length, 3);
});

test("编辑完整题目时回填所有字段与题目 ID", () => {
  const html = render(detail);

  assert.match(html, /<span class="eyebrow">EDIT PROBLEM<\/span>/);
  assert.match(html, /<h2>编辑题目<\/h2>/);
  assert.match(html, /aria-label="编辑题目"/);
  assert.match(html, /题目 ID <code>problem-1<\/code>/);
  assert.match(html, /<input[^>]*value="A \+ B"/);
  assert.match(html, /<input[^>]*value="数组, 模拟"/);
  assert.match(html, /<textarea required="">给定两个整数，输出它们的和。<\/textarea>/);
  assert.match(html, /<textarea required="">一行两个整数。<\/textarea>/);
  assert.match(html, /<textarea required="">一个整数。<\/textarea>/);
  assert.match(html, /<textarea required="">1 ≤ a, b ≤ 100<\/textarea>/);
  assert.match(html, /<textarea>1 2<\/textarea>/);
  assert.match(html, /<textarea>3<\/textarea>/);
});

test("编辑题目按 supported_languages 精确勾选语言", () => {
  const html = render(detail);
  assert.equal(html.match(/type="checkbox" checked=""/g)?.length, 2);
  assert.match(html, /type="checkbox" checked=""\/>cpp/);
  assert.match(html, /type="checkbox" checked=""\/>java/);
  assert.match(html, /type="checkbox"\/>python/);
});

test("只有摘要没有题面时仍按编辑态渲染，但表单为空值", () => {
  const html = render(summary);

  assert.match(html, /<h2>编辑题目<\/h2>/);
  assert.match(html, /题目 ID <code>problem-1<\/code>/);
  assert.match(html, /<input required="" value=""\/>/);
  assert.match(html, /<textarea required=""><\/textarea>/);
});

test("编辑态难度下拉选中题目自身的难度", () => {
  const html = render(detail);
  assert.match(html, /<option selected="">中等<\/option>/);
  assert.doesNotMatch(html, /<option selected="">入门<\/option>/);
});

test("保存按钮带 submit 语义，取消按钮不会误提交表单", () => {
  const html = render(detail);
  assert.match(html, /<button class="pill" type="button">取消<\/button>/);
  assert.match(html, /<button class="pill fill" type="submit">保存题目<\/button>/);
});

test("初始渲染不显示错误提示（错误只在提交失败后出现）", () => {
  assert.doesNotMatch(render(detail), /form-error/);
});
