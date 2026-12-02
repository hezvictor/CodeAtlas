/**
 * KnowledgeProgress.tsx：证明文档处理进度组件把 documentProgress 的文案、百分比、
 * 六段式阶段条与清理告警正确映射为可访问的渲染结果。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import KnowledgeProgress from "./KnowledgeProgress";
import type { DocumentJob, KnowledgeDocument, Version } from "../lib/knowledge";

Object.assign(globalThis, { React });

function version(overrides: Partial<Version> = {}): Version {
  return {
    id: "v1",
    original_filename: "algorithm.md",
    extension: ".md",
    version_no: 1,
    size_bytes: 1024,
    status: "indexed",
    ...overrides,
  };
}

function job(overrides: Partial<DocumentJob> = {}): DocumentJob {
  return {
    id: "job-1",
    status: "running",
    stage: "parsing",
    total_chunks: 0,
    completed_chunks: 0,
    available_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function document(overrides: Partial<KnowledgeDocument> = {}): KnowledgeDocument {
  return {
    id: "doc-1",
    title: "算法笔记",
    group_id: null,
    latest_version: null,
    active_version: null,
    operation: null,
    ...overrides,
  };
}

function render(doc: KnowledgeDocument): string {
  return renderToStaticMarkup(<KnowledgeProgress document={doc} />);
}

test("解析阶段把「解析」标为当前步骤，并渲染不确定进度条", () => {
  const html = render(document({ operation: job({ stage: "parsing" }) }));

  assert.match(html, /role="status"/);
  assert.match(html, /aria-label="文档处理阶段"/);
  assert.equal(html.match(/<li/g)?.length, 6);
  assert.match(html, /<li class="done">原文件保存<\/li><li class="current" aria-current="step">解析<\/li>/);
  assert.match(html, /<strong>解析文档<\/strong>/);
  assert.match(html, /<progress aria-label="解析文档"><\/progress>/);
});

test("向量化阶段展示已处理块数与真实百分比进度", () => {
  const html = render(
    document({ operation: job({ stage: "embedding", completed_chunks: 5, total_chunks: 10 }) }),
  );

  assert.match(html, /<strong>向量化 5 \/ 10<\/strong>/);
  assert.match(html, /<progress aria-label="向量化 5 \/ 10" max="100" value="65"><\/progress>/);
  assert.match(html, /<li class="done">切块<\/li><li class="current" aria-current="step">向量化<\/li>/);
});

test("提交索引阶段使用 98% 的接近完成进度", () => {
  const html = render(document({ operation: job({ stage: "committing" }) }));
  assert.match(html, /<strong>提交索引<\/strong>/);
  assert.match(html, /value="98"/);
});

test("已完成且可检索时六段全部标记完成，进度 100%", () => {
  const html = render(
    document({ active_version: version(), operation: job({ status: "completed" }) }),
  );

  // 全部阶段都带 done 样式；最后一段同时被视为当前阶段（带 aria-current）。
  assert.equal(html.match(/class="done"/g)?.length, 6);
  assert.match(html, /<li class="done" aria-current="step">可检索<\/li>/);
  assert.doesNotMatch(html, /class="current"/);
  assert.match(html, /<strong>可检索<\/strong>/);
  assert.match(html, /<progress aria-label="可检索" max="100" value="100"><\/progress>/);
});

test("没有后台任务时只显示状态文案，不渲染进度条", () => {
  const html = render(document());
  assert.match(html, /<strong>原文件已保存<\/strong>/);
  assert.doesNotMatch(html, /<progress/);
  assert.match(html, /目前不可检索。/);
});

test("删除中的文档隐藏阶段条，只保留清理状态", () => {
  const html = render(document({ deleted_at: "2026-01-01T00:00:00Z" }));
  assert.doesNotMatch(html, /文档处理阶段/);
  assert.equal(html.match(/<li/g), null);
  assert.match(html, /<strong>删除中<\/strong>/);
});

test("处理失败时容器加 failed 样式且不再展示进度条", () => {
  const html = render(
    document({ operation: job({ status: "failed", error_message: "解析失败" }) }),
  );
  assert.match(html, /<div class="knowledge-progress failed" role="status">/);
  assert.match(html, /<strong>处理失败<\/strong>/);
  assert.doesNotMatch(html, /<progress/);
});

test("清理失败时给出错误详情并说明当前版本仍可检索", () => {
  const html = render(
    document({
      cleanup_status: "failed",
      cleanup_error: "对象存储不可用",
    }),
  );
  assert.match(html, /<small class="upload-error">对象存储不可用 · 当前版本可检索<\/small>/);
});

test("清理进行中时提示旧版本内容无法恢复", () => {
  for (const cleanup of ["pending", "running"]) {
    const html = render(document({ cleanup_status: cleanup }));
    assert.match(html, /旧版本内容正在清理，无法恢复/, cleanup);
  }
});

test("最新版本仍有待清理内容时同样提示不可恢复", () => {
  const html = render(document({ latest_version: version({ cleanup_pending: true }) }));
  assert.match(html, /旧版本内容正在清理，无法恢复/);
});

test("等待配置时展示等待原因且没有百分比", () => {
  const html = render(document({ operation: job({ status: "waiting_embedding" }) }));
  assert.match(html, /<strong>等待配置<\/strong>/);
  assert.doesNotMatch(html, /<progress/);
  assert.match(html, /等待配置并验证 Embedding/);
});
