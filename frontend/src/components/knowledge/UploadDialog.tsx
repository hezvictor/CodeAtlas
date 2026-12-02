"use client";

import { useRef, useState } from "react";
import { API, getToken } from "../../lib/auth";
import { apiFetch } from "../../lib/errors";
import { fileExtension, knowledgeChanged, sha256, uploadWithProgress, type KnowledgeDocument, type KnowledgeKind, type UploadPolicy } from "../../lib/knowledge";

type Conflict = { document_id: string; title: string; filename: string; same_content: boolean };
type Entry = { id: string; file: File; state: "ready" | "uploading" | "saving" | "stored" | "skipped" | "failed"; percent: number; error?: string; documentId?: string };
const LABELS: Record<Entry["state"], string> = {
  ready: "等待上传", uploading: "传输中", saving: "等待服务器确认", stored: "已保存，后台开始解析", skipped: "已跳过：同内容文件已存在", failed: "未保存",
};

export default function UploadDialog({ kind, policy, onClose, onStored }: { kind: KnowledgeKind; policy: UploadPolicy; onClose: () => void; onStored: () => void }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const controllers = useRef(new Set<AbortController>());
  const unsafe = entries.some(entry => !["stored", "skipped"].includes(entry.state));
  const patch = (id: string, data: Partial<Entry>) => setEntries(current => current.map(entry => entry.id === id ? { ...entry, ...data } : entry));

  function choose(files: FileList | null) {
    const list = Array.from(files || []);
    setEntries(current => [...current, ...list.map(file => {
      const error = !policy.extensions.includes(fileExtension(file.name)) ? "文件类型不受支持" : file.size > policy.max_size_bytes ? "文件超出大小限制" : undefined;
      return { id: crypto.randomUUID(), file, state: error ? "failed" as const : "ready" as const, percent: 0, error };
    })]);
  }

  async function start() {
    if (busy) return;
    setBusy(true);
    try {
      for (const entry of entries) {
        if (["stored", "skipped"].includes(entry.state)) continue;
        const controller = new AbortController();
        controllers.current.add(controller);
        const headers = { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" };
        try {
          patch(entry.id, { state: "uploading", error: undefined, percent: 0 });
          const digest = await sha256(entry.file);
          const preflight = await apiFetch(`${API}/knowledge/documents/preflight`, { method: "POST", signal: controller.signal, headers, body: JSON.stringify({ filename: entry.file.name, sha256: digest, kind }) });
          const { conflicts } = await preflight.json() as { conflicts: Conflict[] };
          if (conflicts.some(item => item.same_content)) { patch(entry.id, { state: "skipped" }); continue; }
          if (controller.signal.aborted) break;
          const body = new FormData();
          body.append("file", entry.file);
          body.append("kind", kind);
          body.append("upload_token", entry.id);
          const result = await uploadWithProgress(`${API}/knowledge/documents`, body, controller.signal, percent => patch(entry.id, { percent, state: percent === 100 ? "saving" : "uploading" }));
          patch(entry.id, { state: "stored", percent: 100, documentId: (result as KnowledgeDocument).id });
          knowledgeChanged();
          onStored();
        } catch (error) {
          patch(entry.id, { state: "failed", error: error instanceof Error ? error.message : "上传失败，请重试" });
        } finally {
          controllers.current.delete(controller);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  function requestClose() {
    if (busy) return;
    if (unsafe && !window.confirm("仍有文件未保存，关闭会中断这些文件。已保存的文件会继续后台处理。")) return;
    controllers.current.forEach(controller => controller.abort());
    onClose();
  }

  return <div className="dialog-backdrop" role="presentation" onMouseDown={requestClose}>
    <section className="kb-dialog" role="dialog" aria-modal="true" aria-labelledby="kb-upload-title" onMouseDown={event => event.stopPropagation()}>
      <header className="kb-dialog-head">
        <div><span className="eyebrow">KNOWLEDGE / {kind === "code" ? "CODE" : "MATERIAL"}</span><h2 id="kb-upload-title">上传到「{kind === "code" ? "代码" : "资料"}」</h2></div>
        <button type="button" className="dialog-close" onClick={requestClose} aria-label="关闭上传">×</button>
      </header>
      <p className="muted">{policy.format_description} · 单文件最多 {Math.round(policy.max_size_bytes / 1024 / 1024)} MB。同名同内容会自动跳过，同名不同内容会加时间戳另存。</p>
      <div className="kb-upload-picker">
        <input ref={inputRef} hidden type="file" multiple accept={policy.extensions.join(",")} onChange={event => { choose(event.target.files); event.target.value = ""; }} />
        <button type="button" className="pill fill" onClick={() => inputRef.current?.click()} disabled={busy}>选择文件</button>
        <span className="muted">已选 {entries.length} 个</span>
      </div>
      <ul className="kb-upload-list">{entries.map(entry => <li key={entry.id}>
        <div><strong>{entry.file.name}</strong><small>{LABELS[entry.state]}{entry.state === "uploading" ? ` ${entry.percent}%` : ""}{entry.error ? ` · ${entry.error}` : ""}</small></div>
        {["uploading", "saving", "stored"].includes(entry.state) && <progress max={100} value={entry.percent} aria-label={`${entry.file.name} 上传进度`} />}
      </li>)}</ul>
      <div className="kb-dialog-actions">
        <button type="button" className="pill fill" onClick={() => void start()} disabled={busy || !entries.some(entry => entry.state === "ready" || entry.state === "failed")}>{busy ? "上传中…" : "开始上传"}</button>
        <button type="button" className="kb-action" onClick={() => setEntries([])} disabled={busy}>清空</button>
      </div>
    </section>
  </div>;
}
