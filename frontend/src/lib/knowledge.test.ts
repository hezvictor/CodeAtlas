/**
 * knowledge.ts：证明文档处理状态文案（进度百分比、失败/等待/删除分支）、
 * 批次离开判定、可检索性判断，以及「可见时才确认已完成任务」的网络行为。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  KNOWLEDGE_CHANGED,
  acknowledgeVisible,
  canLeaveBatch,
  documentProcessing,
  documentProgress,
  type DocumentJob,
  type KnowledgeDocument,
  type Version,
} from "./knowledge";
import {
  bodyOf,
  headerOf,
  installDocument,
  installFetch,
  installSession,
  installWindow,
  jsonResponse,
  withGlobals,
} from "../__tests__/support";
import { API } from "./auth";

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

test("空批次和全部已保存/已跳过的批次都允许离开", () => {
  assert.equal(canLeaveBatch([]), true, "空数组 every 为真，等价于没有未保存文件");
  assert.equal(canLeaveBatch(["stored", "skipped"]), true);
  assert.equal(canLeaveBatch(["stored"]), true);
});

test("任何未保存状态都会阻止离开", () => {
  for (const state of ["ready", "checking", "conflict", "uploading", "saving", "failed"]) {
    assert.equal(canLeaveBatch(["stored", state]), false, `${state} 不应被视为安全状态`);
  }
});

test("删除中的文档不展示索引进度，只展示清理状态", () => {
  const pending = documentProgress(document({ deleted_at: "2026-01-01T00:00:00Z" }));
  assert.equal(pending.label, "删除中");
  assert.equal(pending.failed, false);
  assert.match(pending.detail, /已停止参与检索/);

  const failed = documentProgress(
    document({
      deleted_at: "2026-01-01T00:00:00Z",
      cleanup_status: "failed",
      cleanup_error: "对象存储不可用",
    }),
  );
  assert.equal(failed.label, "清理失败，将自动重试");
  assert.equal(failed.failed, true);
  assert.equal(failed.detail, "对象存储不可用");
});

test("没有任务但已有可检索版本时显示 100% 可检索", () => {
  const progress = documentProgress(document({ active_version: version() }));
  assert.deepEqual(progress, { label: "可检索", detail: "索引已完成", percent: 100 });
});

test("没有任务也没有可检索版本时明确提示目前不可检索", () => {
  const progress = documentProgress(document({ latest_version: version({ status: "parsed" }) }));
  assert.equal(progress.label, "原文件已保存");
  assert.equal(progress.detail, "目前不可检索。");
  assert.equal(progress.percent, undefined);
});

test("已完成任务且存在活动版本时标记为可检索 100%", () => {
  const progress = documentProgress(
    document({ active_version: version(), operation: job({ status: "completed" }) }),
  );
  assert.deepEqual(progress, { label: "可检索", detail: "索引已完成", percent: 100 });
});

test("已完成任务但索引未启用时区分「索引未启用」与「处理失败」", () => {
  const notEnabled = documentProgress(
    document({
      latest_version: version({ status: "parsed" }),
      operation: job({ status: "completed" }),
    }),
  );
  assert.equal(notEnabled.label, "索引未启用");
  assert.equal(notEnabled.failed, false);
  assert.equal(notEnabled.percent, undefined, "未启用索引不能显示完成进度");

  const failed = documentProgress(
    document({
      latest_version: version({ status: "failed", error_message: "原索引未完整生成" }),
      operation: job({ status: "completed" }),
    }),
  );
  assert.equal(failed.label, "处理失败");
  assert.equal(failed.failed, true);
  assert.equal(failed.detail, "原索引未完整生成");
  assert.notEqual(failed.percent, 100);
});

test("任务失败时保留错误原因并说明旧版本仍可检索", () => {
  const progress = documentProgress(
    document({
      active_version: version(),
      operation: job({ status: "failed", error_message: "Embedding 维度不匹配" }),
    }),
  );
  assert.equal(progress.label, "处理失败");
  assert.equal(progress.failed, true);
  assert.match(progress.detail, /Embedding 维度不匹配/);
  assert.match(progress.detail, /当前版本仍可检索/);
});

test("等待 Embedding 配置时给出可操作的说明", () => {
  const progress = documentProgress(document({ operation: job({ status: "waiting_embedding" }) }));
  assert.equal(progress.label, "等待配置");
  assert.match(progress.detail, /等待配置并验证 Embedding/);
  assert.match(progress.detail, /目前不可检索/);
});

test("排队中且无错误时提示可以离开页面等待后台处理", () => {
  const progress = documentProgress(document({ operation: job({ status: "queued" }) }));
  assert.equal(progress.label, "等待处理");
  assert.match(progress.detail, /可离开页面/);
  assert.equal(progress.percent, undefined);
});

test("排队重试时展示上次错误与下次重试时间", () => {
  const progress = documentProgress(
    document({ operation: job({ status: "queued", error_message: "上次解析失败" }) }),
  );
  assert.equal(progress.label, "等待自动重试");
  assert.match(progress.detail, /上次解析失败/);
  assert.match(progress.detail, /下次重试：/);
});

test("解析与切块阶段只给出阶段名，不虚构百分比", () => {
  const parsing = documentProgress(document({ operation: job({ stage: "parsing" }) }));
  assert.equal(parsing.label, "解析文档");
  assert.equal(parsing.percent, undefined);

  const chunking = documentProgress(document({ operation: job({ stage: "chunking" }) }));
  assert.equal(chunking.label, "划分文本块");
  assert.equal(chunking.percent, undefined);
});

test("向量化阶段按块数计算进度，并在完成前封顶 95%", () => {
  const half = documentProgress(
    document({ operation: job({ stage: "embedding", completed_chunks: 5, total_chunks: 10 }) }),
  );
  assert.equal(half.label, "向量化 5 / 10");
  assert.equal(half.percent, 65);

  const done = documentProgress(
    document({ operation: job({ stage: "embedding", completed_chunks: 20, total_chunks: 20 }) }),
  );
  assert.equal(done.percent, 95, "索引提交前不能显示 100%");
});

test("向量化阶段块数未知时退化为普通处理中文案", () => {
  const progress = documentProgress(
    document({ operation: job({ stage: "embedding", completed_chunks: 0, total_chunks: 0 }) }),
  );
  assert.equal(progress.label, "向量化");
  assert.equal(progress.percent, undefined);
  assert.match(progress.detail, /后台继续处理/);
});

test("提交索引阶段给出 98% 的接近完成进度", () => {
  const progress = documentProgress(document({ operation: job({ stage: "committing" }) }));
  assert.equal(progress.label, "提交索引");
  assert.equal(progress.percent, 98);
});

test("未知阶段退化为「处理中」而不是暴露英文 stage", () => {
  const progress = documentProgress(document({ operation: job({ stage: "mystery" }) }));
  assert.equal(progress.label, "处理中");
  assert.match(progress.detail, /后台继续处理/);
});

test("documentProcessing 覆盖删除、清理与后台任务的活跃状态", () => {
  assert.equal(documentProcessing(document()), false);
  assert.equal(documentProcessing(document({ deleted_at: "2026-01-01T00:00:00Z" })), true);
  assert.equal(documentProcessing(document({ cleanup_status: "pending" })), true);
  assert.equal(documentProcessing(document({ cleanup_status: "running" })), true);
  assert.equal(documentProcessing(document({ cleanup_status: "failed" })), true);
  assert.equal(documentProcessing(document({ cleanup_status: "done" })), false);
  assert.equal(documentProcessing(document({ operation: job({ status: "queued" }) })), true);
  assert.equal(documentProcessing(document({ operation: job({ status: "running" }) })), true);
  assert.equal(documentProcessing(document({ operation: job({ status: "waiting_embedding" }) })), true);
  assert.equal(documentProcessing(document({ operation: job({ status: "completed" }) })), false);
  assert.equal(documentProcessing(document({ operation: job({ status: "failed" }) })), false);
});

test("可见时只确认「已完成且未确认」的文档任务，并广播知识库变更", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const documentStub = installDocument("visible");
  const fetchStub = installFetch(() => jsonResponse({ acknowledged: 2 }));

  const documents = [
    document({ id: "done", operation: job({ id: "job-done", status: "completed" }) }),
    document({ id: "acknowledged", operation: job({ id: "job-acked", status: "completed", acknowledged_at: "2026-01-01T00:00:00Z" }) }),
    document({ id: "running", operation: job({ id: "job-running", status: "running" }) }),
    document({ id: "deleted", deleted_at: "2026-01-01T00:00:00Z", operation: job({ id: "job-deleted", status: "completed" }) }),
  ];

  await withGlobals([fetchStub.restore, documentStub.restore, windowStub.restore, storage.restore], async () => {
    await acknowledgeVisible(documents);

    assert.equal(fetchStub.calls.length, 1);
    assert.equal(fetchStub.calls[0].url, `${API}/knowledge/documents/acknowledge`);
    assert.equal(fetchStub.calls[0].init?.method, "POST");
    assert.deepEqual(JSON.parse(bodyOf(fetchStub.calls[0].init)), { job_ids: ["job-done"] });
    assert.equal(headerOf(fetchStub.calls[0].init, "Authorization"), "Bearer access-1");
    assert.deepEqual(windowStub.events.map((event) => event.type), [KNOWLEDGE_CHANGED]);
  });
});

test("页面不可见时不做任何确认请求", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const documentStub = installDocument("hidden");
  const fetchStub = installFetch(() => jsonResponse({}));

  await withGlobals([fetchStub.restore, documentStub.restore, windowStub.restore, storage.restore], async () => {
    await acknowledgeVisible([
      document({ operation: job({ id: "job-done", status: "completed" }) }),
    ]);
    assert.equal(fetchStub.calls.length, 0);
    assert.equal(windowStub.events.length, 0);
  });
});

test("没有可确认任务时既不请求也不广播", async () => {
  const storage = installSession();
  const windowStub = installWindow();
  const documentStub = installDocument("visible");
  const fetchStub = installFetch(() => jsonResponse({}));

  await withGlobals([fetchStub.restore, documentStub.restore, windowStub.restore, storage.restore], async () => {
    await acknowledgeVisible([document({ operation: job({ status: "running" }) }), document()]);
    assert.equal(fetchStub.calls.length, 0);
    assert.equal(windowStub.events.length, 0);
  });
});
