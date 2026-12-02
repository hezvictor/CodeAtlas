/**
 * ChatRunProgress.tsx：证明运行步骤折叠面板在空列表、进行中、重试、全部结束
 * 四种情况下的摘要文案与步骤明细。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ChatRunProgress from "./ChatRunProgress";
import type { AgentStep } from "../lib/agent-events";

Object.assign(globalThis, { React });

function step(overrides: Partial<AgentStep> = {}): AgentStep {
  return { id: "s1", title: "检索长期知识库", state: "running", sequence: 1, ...overrides };
}

function render(steps: AgentStep[]): string {
  return renderToStaticMarkup(<ChatRunProgress steps={steps} />);
}

test("没有步骤时不渲染任何内容", () => {
  assert.equal(render([]), "");
});

test("进行中的步骤出现在摘要里，默认展开并显示资料条数", () => {
  const html = render([step({ count: 3 })]);

  assert.match(html, /<details class="agent-progress" open="">/);
  assert.match(html, /<summary aria-live="polite">检索长期知识库 · 进行中…<\/summary>/);
  assert.match(html, /<li><span>检索长期知识库<\/span><small>进行中… · 3 条资料<\/small><\/li>/);
});

test("重试中的步骤使用重试文案", () => {
  const html = render([step({ state: "retrying" })]);
  assert.match(html, /检索长期知识库 · 正在重试…/);
  assert.match(html, /<small>正在重试…<\/small>/);
});

test("没有活跃步骤时摘要退化为步骤总数", () => {
  const html = render([
    step({ id: "s1", title: "检索长期知识库", state: "ok" }),
    step({ id: "s2", title: "整理回答", state: "no_hit" }),
    step({ id: "s3", title: "补充检索知识库", state: "failed" }),
  ]);

  assert.match(html, /<summary aria-live="polite">处理步骤 · 3 项<\/summary>/);
  assert.equal(html.match(/<li>/g)?.length, 3);
  assert.match(html, /<small>已完成<\/small>/);
  assert.match(html, /<small>未找到相关资料<\/small>/);
  assert.match(html, /<small>未完成<\/small>/);
});

test("多个进行中步骤时取最后出现的一个作为摘要", () => {
  const html = render([
    step({ id: "s1", title: "检索长期知识库", state: "running" }),
    step({ id: "s2", title: "整理回答", state: "running" }),
  ]);
  assert.match(html, /<summary aria-live="polite">整理回答 · 进行中…<\/summary>/);
});

test("未定义条数的步骤不渲染资料后缀", () => {
  const html = render([step({ state: "ok" })]);
  assert.match(html, /<small>已完成<\/small>/);
  assert.doesNotMatch(html, /条资料/);
});
