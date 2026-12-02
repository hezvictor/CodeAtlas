/**
 * ProblemFilters.tsx：证明筛选项的受控值、无障碍标签、难度下拉与标签候选项
 * 都由 props 驱动，空候选也不会渲染多余节点。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ProblemFilters from "./ProblemFilters";

Object.assign(globalThis, { React });

type Props = React.ComponentProps<typeof ProblemFilters>;

function render(overrides: Partial<Props> = {}): string {
  const props: Props = {
    query: "",
    difficulty: "",
    tag: "",
    difficulties: ["入门", "简单"],
    tags: ["数组", "贪心"],
    onQueryChange: () => undefined,
    onDifficultyChange: () => undefined,
    onTagChange: () => undefined,
    ...overrides,
  };
  return renderToStaticMarkup(<ProblemFilters {...props} />);
}

test("三个筛选项都有可访问的标签与占位提示", () => {
  const html = render();
  assert.match(html, /placeholder="搜索题目、题面或标签" aria-label="搜索题目"/);
  assert.match(html, /aria-label="按难度筛选"/);
  assert.match(html, /placeholder="标签，例如 循环" aria-label="按标签筛选" list="problem-tag-options"/);
});

test("难度下拉始终先给出全部难度选项，再追加传入值", () => {
  const html = render();
  assert.match(html, /<option value="" selected="">全部难度<\/option><option value="入门">入门<\/option><option value="简单">简单<\/option>/);
});

test("当前选中的难度带 selected 属性", () => {
  const html = render({ difficulty: "简单" });
  assert.match(html, /<option value="简单" selected="">简单<\/option>/);
  assert.doesNotMatch(html, /<option value="入门" selected=""/);
});

test("标签候选项进入 datalist，供输入框自动补全", () => {
  const html = render();
  assert.match(html, /<datalist id="problem-tag-options"><option value="数组"><\/option><option value="贪心"><\/option><\/datalist>/);
});

test("没有可选难度或标签时只渲染兜底选项", () => {
  const html = render({ difficulties: [], tags: [] });
  assert.match(html, /<select aria-label="按难度筛选"><option value="" selected="">全部难度<\/option><\/select>/);
  assert.match(html, /<datalist id="problem-tag-options"><\/datalist>/);
});

test("输入框回显父组件传入的查询与标签", () => {
  const html = render({ query: "二分", tag: "数学" });
  assert.match(html, /aria-label="搜索题目" value="二分"/);
  assert.match(html, /aria-label="按标签筛选"[^>]*value="数学"/);
});
