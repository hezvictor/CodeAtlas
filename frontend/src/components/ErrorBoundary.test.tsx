/**
 * GlobalErrorBoundary.tsx / AppErrorProvider.tsx：证明错误边界在正常态透传子树、
 * 在失败态渲染恢复页面，并证明全局提示条在无事件时保持隐藏。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { GlobalErrorBoundary, GlobalErrorNotice } from "./GlobalErrorBoundary";
import AppErrorProvider from "./AppErrorProvider";
import { ERROR_EVENT } from "../lib/errors";
import { installWindow } from "../__tests__/support";

Object.assign(globalThis, { React });

test("正常状态下错误边界原样渲染子树", () => {
  const html = renderToStaticMarkup(
    <GlobalErrorBoundary>
      <span>正常内容</span>
    </GlobalErrorBoundary>,
  );
  assert.equal(html, "<span>正常内容</span>");
});

test("getDerivedStateFromError 把边界切换到失败态", () => {
  assert.deepEqual(GlobalErrorBoundary.getDerivedStateFromError(), { failed: true });
});

test("失败状态下渲染恢复页面，而不是空白页", () => {
  const instance = new GlobalErrorBoundary({ children: <span>正常内容</span> });
  instance.state = { failed: true };

  const html = renderToStaticMarkup(instance.render());
  assert.match(html, /<main class="fatal-error">/);
  assert.match(html, /页面暂时无法显示/);
  assert.match(html, /刷新页面/);
  assert.doesNotMatch(html, /正常内容/);
});

test("componentDidCatch 把渲染错误上报到全局错误事件", () => {
  const instance = new GlobalErrorBoundary({ children: null });
  const windowStub = installWindow();
  const originalError = console.error;
  console.error = () => undefined;
  try {
    instance.componentDidCatch(new Error("render blew up"), { componentStack: "at <Tree>" });
    assert.deepEqual(windowStub.events.map((event) => event.type), [ERROR_EVENT]);
    assert.deepEqual(windowStub.events[0].detail, { message: "render blew up" });
  } finally {
    console.error = originalError;
    windowStub.restore();
  }
});

test("全局提示条初始为 null，不占用页面空间", () => {
  assert.equal(renderToStaticMarkup(<GlobalErrorNotice />), "");
});

test("AppErrorProvider 把子内容包在错误边界内且不额外渲染提示", () => {
  const html = renderToStaticMarkup(
    <AppErrorProvider>
      <main>应用内容</main>
    </AppErrorProvider>,
  );
  assert.equal(html, "<main>应用内容</main>");
});
