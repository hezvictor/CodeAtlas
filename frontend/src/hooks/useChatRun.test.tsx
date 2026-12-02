/**
 * useChatRun.ts：证明该 hook 在服务端渲染阶段暴露空的运行视图表与完整的操作 API，
 * 且不会提前访问网络。具体归约逻辑由 chat-run-state.test.ts 覆盖。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { useChatRun } from "./useChatRun";
import { installFetch, jsonResponse, withGlobals } from "../__tests__/support";

Object.assign(globalThis, { React });

const handlers = {
  auth: () => ({ Authorization: "Bearer test" }),
  isCurrent: () => true,
  onFrame: () => undefined,
  onFinished: () => undefined,
};

function Harness() {
  const run = useChatRun(handlers);
  const api = [
    typeof run.cancelReader,
    typeof run.resetView,
    typeof run.startPending,
    typeof run.failPending,
    typeof run.consumeReader,
    typeof run.reconnect,
    typeof run.stop,
    typeof run.resume,
  ].join(",");
  return <output data-views={Object.keys(run.views).length} data-api={api} />;
}

test("初始运行视图为空表，不会凭空造出一个会话", () => {
  const html = renderToStaticMarkup(<Harness />);
  assert.match(html, /data-views="0"/);
});

test("hook 暴露重连、停止、恢复、消费流等完整操作", () => {
  const html = renderToStaticMarkup(<Harness />);
  assert.match(html, /data-api="function,function,function,function,function,function,function,function"/);
});

test("服务端渲染阶段不会发起任何运行请求", async () => {
  const fetchStub = installFetch(() => jsonResponse({}));
  await withGlobals([fetchStub.restore], async () => {
    renderToStaticMarkup(<Harness />);
    assert.equal(fetchStub.calls.length, 0);
  });
});
