/**
 * useKnowledgeSummary.ts：证明该 hook 在服务端渲染阶段返回 null（不发起请求），
 * 由客户端 effect 负责轮询与事件刷新。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import useKnowledgeSummary from "./useKnowledgeSummary";
import { installFetch, installLocalStorage, jsonResponse, withGlobals } from "../__tests__/support";

Object.assign(globalThis, { React });

function Harness() {
  const summary = useKnowledgeSummary();
  return <output data-summary={summary === null ? "null" : JSON.stringify(summary)} />;
}

test("首次渲染没有摘要时输出 null，而不是伪造计数", () => {
  const html = renderToStaticMarkup(<Harness />);
  assert.equal(html, '<output data-summary="null"></output>');
});

test("服务端渲染不会触发摘要请求（请求由客户端 effect 负责）", async () => {
  // 即便本地有 token，渲染阶段也不应访问网络。
  const storage = installLocalStorage({ codeatlas_access_token: "access-1" });
  const fetchStub = installFetch(() => jsonResponse({ processing: 1 }));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    renderToStaticMarkup(<Harness />);
    assert.equal(fetchStub.calls.length, 0);
  });
});
