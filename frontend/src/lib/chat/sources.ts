import type { KnowledgeKind, RetrievalSummary, SessionSourceDocument, SessionSources } from "./types";

export const RETRIEVAL_STATUS_LABELS: Record<string, string> = {
  not_requested: "尚未检索",
  pending: "正在检索知识库…",
  no_hit: "未找到相关资料",
  ok: "已完成检索",
  failed: "检索失败，回答基于其余输入",
};

export function groupDocuments(documents: SessionSourceDocument[]): { material: SessionSourceDocument[]; code: SessionSourceDocument[] } {
  const material: SessionSourceDocument[] = [];
  const code: SessionSourceDocument[] = [];
  for (const document of documents) {
    if (document.kind === "code") code.push(document);
    else material.push(document);
  }
  return { material, code };
}

export function retrievalHeadline(summary: RetrievalSummary | null): string {
  if (!summary) return "尚未检索知识库";
  const status = RETRIEVAL_STATUS_LABELS[summary.status || "not_requested"] || "已完成检索";
  const parts = [status];
  if (summary.materials) parts.push(`资料 ${summary.materials.kept} 段 / ${summary.materials.documents} 篇`);
  if (summary.code && summary.code.kept > 0) parts.push(`代码 ${summary.code.kept} 段`);
  if (summary.elapsed_ms !== undefined) parts.push(`${summary.elapsed_ms} ms`);
  return parts.join(" · ");
}

export function documentSubtitle(document: SessionSourceDocument): string {
  const parts: string[] = [];
  if (document.filename) parts.push(document.filename);
  parts.push(document.cited ? `引用 ${document.hits} 次` : `命中 ${document.hits} 次`);
  if (document.deleted) parts.push("源文件已删除");
  return parts.join(" · ");
}

export function sourceCounts(sources: SessionSources): { material: number; code: number; files: number } {
  const groups = groupDocuments(sources.documents);
  return { material: groups.material.length, code: groups.code.length, files: sources.temporary_files.length };
}

export function kindLabel(kind: KnowledgeKind | string): string {
  return kind === "code" ? "代码" : "资料";
}
