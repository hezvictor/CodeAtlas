/**
 * SessionSourcesPanel.tsx：用服务端渲染断言「资料 / 代码风格参考 / 临时文件 /
 * 本次回答引用」四个区块的空态、计数、引用锚点与删除提示。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import SessionSourcesPanel from "./SessionSourcesPanel";
import type { Citation, RetrievalSummary, SessionSources } from "../../lib/chat/types";

Object.assign(globalThis, { React });

const EMPTY: SessionSources = { documents: [], temporary_files: [] };

function render(props: Partial<React.ComponentProps<typeof SessionSourcesPanel>> = {}): string {
  return renderToStaticMarkup(<SessionSourcesPanel sources={EMPTY} citations={[]} retrieval={null} loading={false} open onClose={() => undefined} {...props} />);
}

const citation: Citation = {
  chunk_id: "chunk-1", quote: "二分查找的循环不变式", score: 0.91234,
  document_title: "算法模板", file_name: "binary-search.md", kind: "material",
  locator: { page: 3 }, source_deleted: false,
};

const sources: SessionSources = {
  documents: [
    { document_id: "d1", kind: "material", title: "算法模板", filename: "a.md", cited: true, hits: 3, last_used_at: "2026-01-01T00:00:00Z", deleted: false, quotes: [{ chunk_id: "chunk-1", message_id: "m1", quote: "循环不变式" }] },
    { document_id: "d2", kind: "code", title: "我的模板", filename: "t.cpp", cited: false, hits: 1, last_used_at: "2026-01-01T00:00:00Z", deleted: false, quotes: [] },
    { document_id: "d3", kind: "material", title: "旧资料", filename: "old.md", cited: false, hits: 1, last_used_at: "2026-01-01T00:00:00Z", deleted: true, quotes: [] },
  ],
  temporary_files: [{ id: "f1", original_filename: "题解.md", status: "ready" }],
};

test("没有文件时给出明确的空态", () => {
  const html = render();
  assert.match(html, /本会话文件/);
  assert.match(html, /本次会话还没有读取知识库文件/);
  assert.match(html, /本次回答没有引用知识库片段/);
});

test("资料与代码分区展示，并标注已引用与总数", () => {
  const html = render({ sources });
  assert.match(html, /资料 <span>2<\/span>/);
  assert.match(html, /代码风格参考 <span>1<\/span>/);
  assert.match(html, /仅在 ACM 解题时读取/);
  assert.match(html, /算法模板/);
  assert.match(html, /已引用/);
  assert.match(html, /我的模板/);
});

test("临时文件与源文件删除状态都有明确提示", () => {
  const html = render({ sources });
  assert.match(html, /临时文件 <span>1<\/span>/);
  assert.match(html, /题解\.md/);
  assert.match(html, /源文件已删除/);
});

test("检索摘要显示状态、段数与耗时", () => {
  const retrieval: RetrievalSummary = { status: "ok", materials: { candidates: 20, kept: 8, documents: 3 }, code: { candidates: 12, kept: 2, documents: 1 }, elapsed_ms: 420 };
  const html = render({ retrieval });
  assert.match(html, /已完成检索/);
  assert.match(html, /资料 8 段 \/ 3 篇/);
  assert.match(html, /代码 2 段/);
  assert.match(html, /420 ms/);
});

test("本次回答引用按编号渲染，锚点指向 chunk", () => {
  const html = render({ citations: [citation] });
  assert.match(html, /本次回答引用 <span>1<\/span>/);
  assert.match(html, /id="cite-chunk-1"/);
  assert.match(html, /\[1\]/);
  assert.match(html, /算法模板/);
  assert.match(html, /binary-search\.md/);
  assert.match(html, /第 3 页/);
  assert.match(html, /0\.9123/);
});

test("检索失败与未命中分别给出说明", () => {
  assert.match(render({ retrieval: { status: "failed" } }), /检索失败，回答基于其余输入/);
  assert.match(render({ retrieval: { status: "no_hit" } }), /没有命中资料/);
});

test("引用里的 HTML 被转义，不会注入面板", () => {
  const html = render({ citations: [{ chunk_id: "x", quote: "<img src=x onerror=alert(1)>", score: 0.3 }] });
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
});
