/**
 * knowledge.ts 的 loadDocumentDetails：证明详情页并发拉取 preview + versions 时
 * 对「文档已被删除」与「服务端错误」的区分，避免把 404 变成全局错误弹窗。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { loadDocumentDetails } from "./knowledge";
import { API } from "./auth";
import {
  headerOf,
  installFetch,
  installSession,
  installWindow,
  jsonResponse,
  withGlobals,
} from "../__tests__/support";

const preview = {
  document: { id: "doc-1", title: "算法笔记" },
  version: { id: "v1", status: "indexed" },
  text: "# 标题",
};
const versions = [{ id: "v1", version_no: 1 }];

function route(handler: (url: string) => Response) {
  return installFetch((input) => handler(String(input)));
}

test("详情加载成功时返回 preview 与 versions 两个响应体", async () => {
  const storage = installSession();
  const fetchStub = route((url) =>
    url.endsWith("/preview") ? jsonResponse(preview) : jsonResponse(versions),
  );

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const details = await loadDocumentDetails("doc-1");
    assert.deepEqual(details, { preview, versions });
    assert.equal(fetchStub.calls.length, 2, "preview 与 versions 应并发请求");
    assert.equal(fetchStub.calls[0].url, `${API}/knowledge/documents/doc-1/preview`);
    assert.equal(fetchStub.calls[1].url, `${API}/knowledge/documents/doc-1/versions`);
    for (const call of fetchStub.calls) {
      assert.equal(headerOf(call.init, "Authorization"), "Bearer access-1");
    }
  });
});

test("任一请求 404 都视为文档已删除，返回 null 而不是抛错", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const fetchStub = route((url) =>
    url.endsWith("/preview")
      ? jsonResponse({ detail: "Document not found" }, 404)
      : jsonResponse(versions),
  );

  await withGlobals([fetchStub.restore, windowStub.restore, storage.restore], async () => {
    assert.equal(await loadDocumentDetails("doc-1"), null);
    assert.equal(windowStub.events.length, 0, "删除不应弹出全局错误提示");
  });
});

test("两个请求都 404 时同样安静地返回 null", async () => {
  const storage = installSession();
  const fetchStub = route(() => jsonResponse({ detail: "not found" }, 404));
  await withGlobals([fetchStub.restore, storage.restore], async () => {
    assert.equal(await loadDocumentDetails("gone"), null);
  });
});

test("服务端错误把 detail 字符串原样抛给行内错误态", async () => {
  const storage = installSession();
  const fetchStub = route((url) =>
    url.endsWith("/preview")
      ? jsonResponse({ detail: "Storage unavailable" }, 503)
      : jsonResponse(versions),
  );

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(loadDocumentDetails("doc-1"), /Storage unavailable/);
  });
});

test("detail 不是字符串时退回通用加载失败文案", async () => {
  const storage = installSession();
  const fetchStub = route((url) =>
    url.endsWith("/preview")
      ? jsonResponse({ detail: { code: "INTERNAL" } }, 500)
      : jsonResponse(versions),
  );

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(loadDocumentDetails("doc-1"), /文档加载失败，请重试/);
  });
});

test("错误响应体不是 JSON 时也不泄漏解析异常", async () => {
  const storage = installSession();
  const fetchStub = route((url) =>
    url.endsWith("/preview")
      ? new Response("<html>bad gateway</html>", { status: 502 })
      : jsonResponse(versions),
  );

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(loadDocumentDetails("doc-1"), /文档加载失败，请重试/);
  });
});
