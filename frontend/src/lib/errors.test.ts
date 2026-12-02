/**
 * errors.ts：证明「友好错误」的降级规则、全局错误事件的派发，以及
 * apiFetch 在 HTTP 错误 / 网络错误上的消息提取路径。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { ERROR_EVENT, apiFetch, friendlyError, reportError } from "./errors";
import {
  installFetch,
  installSession,
  installWindow,
  jsonResponse,
  withGlobals,
} from "../__tests__/support";

test("friendlyError 保留 Error 的原始消息，其余值退回兜底文案", () => {
  assert.deepEqual(friendlyError(new Error("数据库连接失败")), { message: "数据库连接失败" });
  assert.deepEqual(friendlyError(new Error(""), "自定义兜底"), { message: "自定义兜底" });
  assert.deepEqual(friendlyError(new Error(""), undefined), { message: "操作失败，请稍后重试" });
  assert.deepEqual(friendlyError("字符串异常", "兜底"), { message: "兜底" });
  assert.deepEqual(friendlyError(null), { message: "操作失败，请稍后重试" });
  assert.deepEqual(friendlyError({ message: "对象不是 Error" }, "兜底"), { message: "兜底" });
});

test("reportError 派发 codeatlas:error 事件并返回同一份详情", () => {
  const windowStub = installWindow();
  try {
    const detail = reportError(new Error("操作超时"), "兜底");
    assert.deepEqual(detail, { message: "操作超时" });
    assert.deepEqual(windowStub.events, [{ type: ERROR_EVENT, detail: { message: "操作超时" } }]);

    const fallback = reportError(42, "兜底文案");
    assert.deepEqual(fallback, { message: "兜底文案" });
    assert.equal(windowStub.events.length, 2);
    assert.deepEqual(windowStub.events[1].detail, { message: "兜底文案" });
  } finally {
    windowStub.restore();
  }
});

test("没有 window 时 reportError 只返回详情，不会崩溃", () => {
  // Node 环境默认没有 window；这里断言的是降级分支本身。
  assert.equal(typeof window, "undefined");
  assert.deepEqual(reportError(new Error("headless")), { message: "headless" });
});

test("apiFetch 对 2xx 响应直接返回且不派发错误事件", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const fetchStub = installFetch(() => jsonResponse({ items: [] }));
  await withGlobals([fetchStub.restore, windowStub.restore, storage.restore], async () => {
    const response = await apiFetch("http://localhost:8000/api/v1/problems");
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { items: [] });
    assert.equal(windowStub.events.length, 0);
  });
});

test("HTTP 错误优先使用 detail 字符串作为提示", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const fetchStub = installFetch(() => jsonResponse({ detail: "当前密码不正确" }, 400));
  await withGlobals([fetchStub.restore, windowStub.restore, storage.restore], async () => {
    await assert.rejects(apiFetch("http://localhost:8000/api/v1/users/me/password"), /当前密码不正确/);
    assert.deepEqual(windowStub.events[0].detail, { message: "当前密码不正确" });
  });
});

test("HTTP 错误支持 message 字段和嵌套 detail.message", async () => {
  const storage = installSession();
  const fetchStub = installFetch((input) => {
    if (String(input).endsWith("/a")) return jsonResponse({ message: "服务暂不可用" }, 503);
    return jsonResponse({ detail: { message: "嵌套错误" } }, 422);
  });
  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(apiFetch("http://localhost:8000/api/v1/a"), /服务暂不可用/);
    await assert.rejects(apiFetch("http://localhost:8000/api/v1/b"), /嵌套错误/);
  });
});

test("无法解析的错误响应体退回通用请求失败文案", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => new Response("<html>gateway</html>", { status: 502 }));
  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(apiFetch("http://localhost:8000/api/v1/anything"), /请求失败，请稍后重试/);
  });
});

test("网络异常时冒泡的是底层 fetch 错误（兜底文案对 Error 不生效，见报告）", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const fetchStub = installFetch(() => {
    throw new TypeError("fetch failed");
  });
  await withGlobals([fetchStub.restore, windowStub.restore, storage.restore], async () => {
    await assert.rejects(apiFetch("http://localhost:8000/api/v1/anything"), /fetch failed/);
    // friendlyError 只对非 Error 使用兜底，因此 TypeError 的英文原文被直接暴露。
    assert.deepEqual(windowStub.events[0].detail, { message: "fetch failed" });
  });
});
