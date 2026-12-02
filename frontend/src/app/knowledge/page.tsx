"use client";

import Link from "next/link";
import "./knowledge-overrides.css";
import { useCallback, useEffect, useMemo, useState } from "react";
import Navbar from "../../components/Navbar";
import DocumentRow from "../../components/knowledge/DocumentRow";
import KnowledgeTabs from "../../components/knowledge/KnowledgeTabs";
import PreviewDrawer from "../../components/knowledge/PreviewDrawer";
import UploadDialog from "../../components/knowledge/UploadDialog";
import { API, getToken } from "../../lib/auth";
import { apiFetch, reportError } from "../../lib/errors";
import {
  acknowledgeVisible,
  documentProcessing,
  knowledgeChanged,
  loadPreview,
  KIND_LABELS,
  type KnowledgeDocument,
  type KnowledgeKind,
  type UploadPolicy,
} from "../../lib/knowledge";

export default function KnowledgePage() {
  const [token, setToken] = useState("");
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]);
  const [policy, setPolicy] = useState<UploadPolicy | null>(null);
  const [kind, setKind] = useState<KnowledgeKind>("material");
  const [query, setQuery] = useState("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [embeddingEnabled, setEmbeddingEnabled] = useState<boolean | null>(null);
  const [reindexing, setReindexing] = useState(false);
  const [preview, setPreview] = useState<{ title: string; text: string; loading: boolean } | null>(null);

  const load = useCallback(async () => {
    const access = getToken();
    if (!access) return;
    const response = await apiFetch(`${API}/knowledge/documents`, { headers: { Authorization: `Bearer ${access}` } });
    const items = await response.json();
    setDocuments(Array.isArray(items) ? items : []);
  }, []);

  useEffect(() => {
    const access = getToken();
    setToken(access);
    if (!access) return;
    const headers = { Authorization: `Bearer ${access}` };
    Promise.all([
      load(),
      apiFetch(`${API}/knowledge/documents/policy`).then(response => response.json()).then(setPolicy),
    ]).catch(error => reportError(error, "知识库加载失败"));
    const refreshEmbedding = () => apiFetch(`${API}/model-configs?kind=embedding`, { headers, cache: "no-store" })
      .then(response => response.json())
      .then(rows => setEmbeddingEnabled(Array.isArray(rows) && rows.some(item => item.enabled)))
      .catch(() => undefined);
    void refreshEmbedding();
    window.addEventListener("focus", refreshEmbedding);
    return () => window.removeEventListener("focus", refreshEmbedding);
  }, [load]);

  useEffect(() => {
    const timer = window.setInterval(() => load().catch(() => undefined), documents.some(documentProcessing) ? 3000 : 15000);
    const refresh = () => load().catch(() => undefined);
    window.addEventListener("focus", refresh);
    return () => { window.clearInterval(timer); window.removeEventListener("focus", refresh); };
  }, [documents, load]);

  const filtered = useMemo(() => documents.filter(item => {
    if (item.kind !== kind) return false;
    const haystack = `${item.title} ${item.latest_version?.original_filename || ""}`.toLowerCase();
    return haystack.includes(query.trim().toLowerCase());
  }), [documents, kind, query]);
  const counts = useMemo(() => ({
    material: documents.filter(item => item.kind === "material" && !item.deleted_at).length,
    code: documents.filter(item => item.kind === "code" && !item.deleted_at).length,
  }), [documents]);

  useEffect(() => {
    if (!filtered.length) return;
    acknowledgeVisible(filtered).catch(() => undefined);
  }, [filtered]);

  async function openPreview(document: KnowledgeDocument) {
    setPreview({ title: document.title, text: "", loading: true });
    try {
      const data = await loadPreview(document.id);
      setPreview(current => current && current.title === document.title ? { title: document.title, text: data.text || "", loading: false } : current);
    } catch (error) {
      reportError(error, "预览加载失败");
      setPreview(null);
    }
  }

  async function moveDocument(document: KnowledgeDocument) {
    const nextKind: KnowledgeKind = document.kind === "material" ? "code" : "material";
    if (!window.confirm(`把「${document.title}」移到「${KIND_LABELS[nextKind]}」？`)) return;
    try {
      await apiFetch(`${API}/knowledge/documents/${document.id}`, { method: "PATCH", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }, body: JSON.stringify({ kind: nextKind }) });
      knowledgeChanged();
      await load();
      setKind(nextKind);
    } catch (error) {
      reportError(error, "移动文档失败");
    }
  }

  async function removeDocument(document: KnowledgeDocument) {
    if (!window.confirm(`删除「${document.title}」？原文件、文本与向量索引都会清理，历史引用只保留摘要。`)) return;
    try {
      await apiFetch(`${API}/knowledge/documents/${document.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } });
      knowledgeChanged();
      await load();
    } catch (error) {
      reportError(error, "删除文档失败");
    }
  }

  async function reindexAll() {
    if (!window.confirm("对全部文档重跑解析与向量化？会调用一次 Embedding 服务，已有引用不受影响。")) return;
    setReindexing(true);
    try {
      const response = await apiFetch(`${API}/knowledge/documents/reindex-all`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
      const result = await response.json() as { queued?: number };
      window.alert(`已排队 ${result.queued ?? 0} 个文档，后台会依次处理。`);
      knowledgeChanged();
      await load();
    } catch (error) {
      reportError(error, "重建索引失败");
    } finally {
      setReindexing(false);
    }
  }

  if (!token) return <><Navbar /><main className="workspace"><h1 className="page-title">请先登录</h1><p className="sub">登录后才能管理私人知识库。</p></main></>;
  const activeKind: KnowledgeKind = kind;

  return <>
    <Navbar />
    <main className="workspace kb-page">
      <header className="kb-hero">
        <div>
          <h1 className="page-title">知识库</h1>
          <p className="sub">两个固定用途：资料在每种模式都会读取，代码只在解题时作为风格参照。</p>
          {policy && <p className="muted kb-policy">{policy.format_description} · 单文件最多 {Math.round(policy.max_size_bytes / 1024 / 1024)} MB</p>}
        </div>
        <div className="kb-hero-actions">
          <button type="button" className="pill fill" onClick={() => setUploadOpen(true)}>＋ 上传到{KIND_LABELS[activeKind]}</button>
          <button type="button" className="kb-action" onClick={() => void reindexAll()} disabled={reindexing}>{reindexing ? "排队中…" : "重建全部索引"}</button>
        </div>
      </header>

      {embeddingEnabled === false && <div className="kb-warning" role="status">知识库检索和索引需要先启用 Embedding 模型。<Link href="/settings/models">去模型配置</Link></div>}

      <KnowledgeTabs kind={kind} counts={counts} onChange={setKind} />

      <section className="kb-toolbar">
        <input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索标题或文件名" aria-label="搜索知识库文件" />
        <span className="muted">共 {counts[activeKind]} 个{KIND_LABELS[activeKind]}文件</span>
      </section>

      <section className="kb-list" aria-label={`${KIND_LABELS[activeKind]}文件列表`}>
        {filtered.length === 0
          ? <div className="kb-empty panel">
              <strong>{query ? "没有匹配的文件" : `还没有${KIND_LABELS[activeKind]}文件`}</strong>
              <p>{query ? "换个关键词试试。" : activeKind === "material" ? "上传笔记、题解或文档，之后每次提问都会读取。" : "上传你写过的代码（.cpp/.java/.py 等），解题时会参照你的注释与写法风格。"}</p>
            </div>
          : filtered.map(document => <DocumentRow key={document.id} document={document} onPreview={openPreview} onMove={moveDocument} onDelete={removeDocument} />)}
      </section>
    </main>
    {uploadOpen && policy && <UploadDialog kind={activeKind} policy={policy} onClose={() => setUploadOpen(false)} onStored={() => { knowledgeChanged(); void load(); }} />}
    {preview && <PreviewDrawer title={preview.title} text={preview.text} loading={preview.loading} onClose={() => setPreview(null)} />}
  </>;
}
