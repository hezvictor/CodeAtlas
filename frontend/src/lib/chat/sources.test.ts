/**
 * sources.ts：证明会话文件按「资料 / 代码」分组、检索摘要文案，
 * 以及文档副标题对引用/命中/已删除状态的表达。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { documentSubtitle, groupDocuments, retrievalHeadline, sourceCounts } from "./sources";
import type { SessionSourceDocument, SessionSources } from "./types";

function document(overrides: Partial<SessionSourceDocument> = {}): SessionSourceDocument {
  return {
    document_id: "doc-1",
    kind: "material",
    title: "算法笔记",
    filename: "notes.md",
    cited: true,
    hits: 2,
    last_used_at: "2026-01-01T00:00:00Z",
    deleted: false,
    quotes: [],
    ...overrides,
  };
}

const sources: SessionSources = {
  documents: [document(), document({ document_id: "doc-2", kind: "code", title: "我的模板", filename: "t.cpp", cited: false })],
  temporary_files: [{ id: "f1", original_filename: "题解.md", status: "ready" }],
};

test("文档按用途拆成资料与代码两组", () => {
  const groups = groupDocuments(sources.documents);
  assert.deepEqual(groups.material.map(item => item.document_id), ["doc-1"]);
  assert.deepEqual(groups.code.map(item => item.document_id), ["doc-2"]);
});

test("未知 kind 视为资料，避免旧数据掉出面板", () => {
  const groups = groupDocuments([document({ kind: "legacy" })]);
  assert.equal(groups.material.length, 1);
  assert.equal(groups.code.length, 0);
});

test("检索摘要包含状态、资料段数、代码段数与耗时", () => {
  const headline = retrievalHeadline({
    status: "ok",
    materials: { candidates: 20, kept: 8, documents: 3 },
    code: { candidates: 12, kept: 2, documents: 1 },
    elapsed_ms: 420,
  });
  assert.match(headline, /已完成检索/);
  assert.match(headline, /资料 8 段 \/ 3 篇/);
  assert.match(headline, /代码 2 段/);
  assert.match(headline, /420 ms/);
});

test("没有检索摘要时提示尚未检索", () => {
  assert.equal(retrievalHeadline(null), "尚未检索知识库");
});

test("文档副标题区分已引用、仅命中与源文件删除", () => {
  assert.match(documentSubtitle(document()), /notes\.md/);
  assert.match(documentSubtitle(document()), /引用 2 次/);
  assert.match(documentSubtitle(document({ cited: false })), /命中 2 次/);
  assert.match(documentSubtitle(document({ deleted: true })), /源文件已删除/);
});

test("面板计数同时覆盖两个桶与临时文件", () => {
  assert.deepEqual(sourceCounts(sources), { material: 1, code: 1, files: 1 });
});
