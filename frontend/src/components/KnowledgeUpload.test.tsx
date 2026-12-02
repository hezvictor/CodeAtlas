/**
 * KnowledgeUpload.tsx：证明批量上传面板在收起状态下只暴露入口按钮，
 * 并区分「上传文档」与「上传新版本」两种入口文案。
 *
 * 展开后的表单依赖 useState，服务端渲染无法触发点击，因此展开态与冲突处理分支
 * 由 src/lib/knowledge*.test.ts 中的纯逻辑用例覆盖。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import KnowledgeUpload from "./KnowledgeUpload";
import type { UploadPolicy } from "../lib/knowledge";

Object.assign(globalThis, { React });

const policy: UploadPolicy = {
  extensions: [".md", ".txt"],
  max_size_bytes: 5 * 1024 * 1024,
  format_description: "支持 Markdown 与纯文本",
};

function render(versionDocumentId?: string, defaultGroup = ""): string {
  return renderToStaticMarkup(
    <KnowledgeUpload
      groups={[{ id: "g1", name: "算法", description: null }]}
      defaultGroup={defaultGroup}
      policy={policy}
      onStored={() => undefined}
      versionDocumentId={versionDocumentId}
    />,
  );
}

test("普通模式下只渲染「上传文档」入口，面板保持收起", () => {
  const html = render();

  assert.match(html, /<button class="pill fill upload-cta">＋ 上传文档<\/button>/);
  assert.doesNotMatch(html, /批量上传文档/);
  assert.doesNotMatch(html, /开始 \/ 继续上传/);
});

test("指定 versionDocumentId 时入口文案变为「上传新版本」", () => {
  const html = render("doc-1");
  assert.match(html, /<button class="pill fill upload-cta">上传新版本<\/button>/);
  assert.doesNotMatch(html, /批量上传文档/);
});

test("收起状态不显示文件格式与大小限制提示", () => {
  const html = render();
  assert.doesNotMatch(html, /单文件最多/);
  assert.doesNotMatch(html, /支持 Markdown 与纯文本/);
});

test("defaultGroup 为 ungrouped 时仍能正常渲染入口", () => {
  const html = render(undefined, "ungrouped");
  assert.match(html, /＋ 上传文档/);
});
