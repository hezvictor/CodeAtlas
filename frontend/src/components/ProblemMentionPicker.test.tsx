/**
 * ProblemMentionPicker.tsx：证明题目提及候选组件在无候选时给出明确空态，
 * 并且组件身份（displayName）可用于调试。
 *
 * 有候选的分支依赖 useEffect 中的网络请求，服务端渲染不会触发，因此这里只覆盖
 * 空态渲染；候选列表的键盘导航属于客户端行为，由 E2E/人工验证覆盖。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ProblemMentionPicker from "./ProblemMentionPicker";

Object.assign(globalThis, { React });

test("初始没有候选时渲染空态提示而不是空容器", () => {
  const html = renderToStaticMarkup(
    <ProblemMentionPicker token="token" query="二分" onSelect={() => undefined} />,
  );
  assert.equal(html, '<div class="mention-menu empty">没有找到题目</div>');
});

test("组件保留 displayName，便于 React 调试工具识别", () => {
  assert.equal(ProblemMentionPicker.displayName, "ProblemMentionPicker");
});

test("没有 token 时同样安全渲染空态（不会发起未授权请求）", () => {
  const html = renderToStaticMarkup(
    <ProblemMentionPicker token="" query="" onSelect={() => undefined} />,
  );
  assert.match(html, /没有找到题目/);
});
