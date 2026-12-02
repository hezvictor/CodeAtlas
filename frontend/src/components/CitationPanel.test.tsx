/**
 * CitationPanel.tsx：用服务端渲染断言「本会话文件」「检索状态」「引用列表」
 * 三大区块的空态、降级态与元数据拼接，并验证关闭按钮与面板开合。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import CitationPanel, { citationViewModel, type Citation, type RetrievalStatus } from "./CitationPanel";

Object.assign(globalThis, { React });

function render(props: React.ComponentProps<typeof CitationPanel>): string {
  return renderToStaticMarkup(<CitationPanel {...props} />);
}

const citation: Citation = {
  chunk_id: "chunk-1",
  quote: "二分查找的循环不变式",
  score: 0.91234,
  document_title: "算法模板",
  file_name: "binary-search.md",
  group_name: "我的文档",
  locator: { page: 3 },
  explicitly_cited: true,
  source_scope: "session",
};

test("没有临时文件与引用时给出两个明确的空态", () => {
  const html = render({ citations: [] });

  assert.match(html, /<h3>本会话文件<\/h3>/);
  assert.match(html, /尚未上传临时文件。/);
  assert.match(html, /本次回答未引用已索引资料。/);
  assert.doesNotMatch(html, /正在加载回答依据/);
});

test("未开始检索时不渲染检索状态条", () => {
  const html = render({ citations: [] });
  assert.doesNotMatch(html, /citation-state/);
});

test("五种检索状态各自渲染对应文案", () => {
  const labels: Record<RetrievalStatus, string> = {
    pending: "正在检索知识库…",
    no_hit: "未找到相关资料，回答基于其余输入",
    ok: "已完成知识库检索",
    failed: "知识库检索失败，继续使用其余输入",
    not_requested: "",
  };

  for (const [status, label] of Object.entries(labels) as [RetrievalStatus, string][]) {
    const html = render({ citations: [], retrievalStatus: status });
    if (status === "not_requested") {
      assert.doesNotMatch(html, /citation-state/, "not_requested 不应出现状态条");
    } else {
      assert.match(html, new RegExp(label));
    }
  }
});

test("检索成功时状态条带 used 样式", () => {
  const html = render({ citations: [], retrievalStatus: "ok" });
  assert.match(html, /<div class="citation-state used">已完成知识库检索<\/div>/);
});

test("加载中显示占位，且不显示空引用结论", () => {
  const html = render({ citations: [], loading: true });

  assert.match(html, /正在加载回答依据…/);
  assert.doesNotMatch(html, /本次回答未引用已索引资料/);
});

test("会话文件优先展示原始文件名，状态映射为可读文案", () => {
  const html = render({
    citations: [],
    sessionFiles: [
      { id: "f1", original_filename: "题解.md", status: "ready" },
      { id: "f2", title: "只有标题", status: "uploading" },
      { id: "f3", status: "parsing" },
      { id: "f4" },
    ],
  });

  assert.match(html, /<b>题解.md<\/b><small>全文已就绪 · 仅缓存于本会话<\/small>/);
  assert.match(html, /<b>只有标题<\/b><small>uploading<\/small>/, "未知状态原样展示");
  assert.match(html, /<b>临时文件<\/b><small>parsing<\/small>/);
  assert.match(html, /<b>临时文件<\/b><small>等待处理<\/small>/, "缺少状态时回落为等待处理");
});

test("引用条目拼接标题、范围、文件名、页码与四位小数分值", () => {
  const html = render({ citations: [citation] });

  assert.match(html, /<div class="source" id="citation-1">/);
  assert.match(html, /<b>算法模板<\/b>/);
  assert.match(
    html,
    /<small>本会话文件 · binary-search\.md · 第 3 页 · 排序分值 0\.9123<\/small>/,
  );
  assert.match(html, /<p>二分查找的循环不变式<\/p>/);
  assert.match(html, /<span class="citation-state used">已引用<\/span>/);
});

test("引用缺省字段时回落到「知识库文档 / 长期资料」且不渲染页码", () => {
  const html = render({
    citations: [{ chunk_id: "c2", quote: "普通片段", score: 1 }],
  });

  assert.match(html, /<b>知识库文档<\/b>/);
  assert.match(html, /<small>长期资料 · 排序分值 1\.0000<\/small>/);
  assert.doesNotMatch(html, /第 \d+ 页/);
});

test("未显式引用的检索片段标记为参考资料而不是已引用", () => {
  const html = render({
    citations: [{ chunk_id: "c3", quote: "背景资料", score: 0.5, explicitly_cited: false }],
  });
  assert.match(html, /检索到的参考资料/);
  assert.doesNotMatch(html, /class="citation-state used"/);
});

test("来源已被清理时明确提示只保留摘要", () => {
  const html = render({
    citations: [{ ...citation, source_deleted: true }],
  });
  assert.match(html, /源内容已清理，仅保留引用摘要/);
});

test("关闭按钮只在传入 onClose 时出现，open 反映到 data-open", () => {
  const closable = render({ citations: [], open: false, onClose: () => undefined });
  assert.match(closable, /关闭来源 ×/);
  assert.match(closable, /data-open="false"/);

  const fixed = render({ citations: [] });
  assert.doesNotMatch(fixed, /关闭来源/);
  assert.match(fixed, /data-open="true"/);
});

test("多条引用按顺序生成 citation-N 锚点，供正文跳转", () => {
  const html = render({
    citations: [
      { chunk_id: "a", quote: "甲", score: 0.1 },
      { chunk_id: "b", quote: "乙", score: 0.2 },
    ],
  });
  assert.match(html, /id="citation-1"/);
  assert.match(html, /id="citation-2"/);
});

test("引用内容里的 HTML 被转义，不会注入面板", () => {
  const html = render({
    citations: [{ chunk_id: "x", quote: "<img src=x onerror=alert(1)>", score: 0.3 }],
  });
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
});

test("citationViewModel 汇总标题、元数据、分值与引用状态", () => {
  assert.deepEqual(citationViewModel(citation), {
    title: "算法模板",
    metadata: "我的文档 · binary-search.md · 第 3 页",
    score: 0.91234,
    state: "已引用",
    quote: "二分查找的循环不变式",
  });
});

test("citationViewModel 对缺省字段回落到默认标题与未分组", () => {
  assert.deepEqual(
    citationViewModel({ chunk_id: "c", quote: "q", score: 0 }),
    {
      title: "知识库文档",
      metadata: "未分组",
      score: 0,
      state: "检索到的参考资料",
      quote: "q",
    },
  );
});

test("citationViewModel 优先展示来源已清理状态", () => {
  assert.equal(
    citationViewModel({ ...citation, source_deleted: true, explicitly_cited: false }).state,
    "源内容已清理，仅保留引用摘要",
  );
});
