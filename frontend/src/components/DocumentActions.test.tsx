/**
 * DocumentActions.tsx：证明文档操作 URL 构造，以及「按状态与格式暴露哪些按钮」
 * 的渲染分支，确保不支持的格式不会出现重试 / 重新索引入口。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import DocumentActions, {
  deleteRequest,
  downloadRequest,
  reindexRequest,
  retryRequest,
  uploadVersionRequest,
} from "./DocumentActions";
import { API } from "../lib/auth";

Object.assign(globalThis, { React });

type Props = {
  documentId: string;
  status: string;
  token: string;
  onChanged: () => void;
  onDeleted?: () => void;
  processing?: boolean;
  extension?: string;
  supportedExtensions: string[];
};

function render(overrides: Partial<Props> = {}): string {
  const props: Props = {
    documentId: "doc-1",
    status: "indexed",
    token: "token",
    onChanged: () => undefined,
    supportedExtensions: [".md", ".txt"],
    ...overrides,
  };
  return renderToStaticMarkup(<DocumentActions {...props} />);
}

test("操作构造器指向目标文档并带上正确的 HTTP 方法", () => {
  assert.deepEqual(retryRequest("doc-1"), {
    url: `${API}/knowledge/documents/doc-1/retry`,
    init: { method: "POST" },
  });
  assert.deepEqual(reindexRequest("doc-1"), {
    url: `${API}/knowledge/documents/doc-1/reindex`,
    init: { method: "POST" },
  });
  assert.deepEqual(deleteRequest("doc-1"), {
    url: `${API}/knowledge/documents/doc-1`,
    init: { method: "DELETE" },
  });
  assert.deepEqual(uploadVersionRequest("doc-1"), {
    url: `${API}/knowledge/documents/doc-1/versions`,
    init: { method: "POST" },
  });
  assert.deepEqual(downloadRequest("doc-1"), {
    url: `${API}/knowledge/documents/doc-1/download`,
    init: { method: "GET" },
  });
});

test("支持格式 + 失败状态同时提供重试与删除，不提供重新索引", () => {
  const html = render({ status: "failed", extension: ".md" });
  assert.match(html, /重试<\/button>/);
  assert.match(html, /删除<\/button>/);
  assert.doesNotMatch(html, /重新索引/);
});

test("支持格式 + 已索引状态提供重新索引，不提供重试", () => {
  const html = render({ status: "indexed", extension: ".txt" });
  assert.match(html, /重新索引/);
  assert.doesNotMatch(html, /重试/);
});

test("其它处理中状态只保留删除入口", () => {
  const html = render({ status: "processing", extension: ".md" });
  assert.match(html, /删除/);
  assert.doesNotMatch(html, /重试|重新索引/);
  assert.equal(html.match(/<button/g)?.length, 1);
});

test("不支持的扩展名永远只暴露删除，即使状态是 failed 或 indexed", () => {
  for (const extension of [".pdf", ".exe", undefined]) {
    for (const status of ["failed", "indexed"]) {
      const html = render({ status, extension });
      assert.match(html, /删除/);
      assert.doesNotMatch(html, /重试|重新索引/, `${extension}/${status}`);
      assert.equal(html.match(/<button/g)?.length, 1);
    }
  }
});

test("后台处理中会禁用重试与重新索引，但删除保持可点", () => {
  const failed = render({ status: "failed", extension: ".md", processing: true });
  assert.match(failed, /<button class="icon-button" disabled=""[^>]*>重试/);

  const indexed = render({ status: "indexed", extension: ".md", processing: true });
  assert.match(indexed, /<button class="icon-button" disabled=""[^>]*>重新索引/);

  // 删除按钮只受本组件 busy 状态影响，因此默认渲染时没有 disabled 属性。
  assert.match(indexed, /<button class="icon-button"[^>]*>删除/);
  assert.doesNotMatch(indexed, /<button class="icon-button" disabled=""[^>]*>删除/);
});

test("扩展名匹配区分大小写（实现现状，见报告）", () => {
  // supportedExtensions.includes 未做小写归一化，".MD" 不会匹配 ".md"。
  const html = render({ status: "failed", extension: ".MD" });
  assert.doesNotMatch(html, /重试/);
  assert.match(html, /删除/);
});
