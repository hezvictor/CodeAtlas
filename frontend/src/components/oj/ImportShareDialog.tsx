"use client";

import { useState } from "react";
import { importProblemShare, previewProblemShare } from "../../lib/oj/api";
import { testdataStatusLabel } from "../../lib/oj/testdata";
import type { ProblemDetail, ProblemSharePreview } from "../../lib/oj/types";

export default function ImportShareDialog({ onClose, onImported }: { onClose: () => void; onImported: (problem: ProblemDetail) => void }) {
  const [code, setCode] = useState("");
  const [preview, setPreview] = useState<ProblemSharePreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");

  async function lookup() {
    if (!code.trim()) { setError("请输入分享码"); return; }
    setLoading(true); setError(""); setPreview(null);
    try {
      setPreview(await previewProblemShare(code));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "分享码无效或已过期");
    } finally { setLoading(false); }
  }

  async function importNow() {
    if (!preview) return;
    setImporting(true); setError("");
    try {
      const problem = await importProblemShare(code);
      onImported(problem);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "导入失败");
    } finally { setImporting(false); }
  }

  return <div className="oj-modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="oj-modal" role="dialog" aria-modal="true" aria-labelledby="import-dialog-title">
      <header className="oj-modal-head">
        <div><div className="oj-eyebrow">IMPORT SHARE CODE</div><h2 id="import-dialog-title">导入分享码</h2></div>
        <button className="oj-button" type="button" onClick={onClose}>关闭</button>
      </header>
      <p className="oj-muted">粘贴朋友发来的分享码，例如 CA-ABCD-EFGH-JKMN。导入会创建一份独立副本。</p>
      <div className="share-import-row">
        <input value={code} onChange={event => { setCode(event.target.value); setPreview(null); }} placeholder="CA-XXXX-XXXX-XXXX" aria-label="题目分享码" autoFocus />
        <button className="oj-button" type="button" disabled={loading} onClick={() => void lookup()}>{loading ? "查询中…" : "查询"}</button>
      </div>
      {error && <div className="oj-error">{error}</div>}
      {preview && <div className="share-preview">
        <h3>{preview.title}</h3>
        <div className="oj-meta-line">
          <span>{preview.difficulty}</span>
          <span>{preview.include_testdata ? `${preview.testdata_count} 个测试点` : "仅题面"}</span>
          <span>{preview.testdata_status === "verified" ? "测试数据已校验" : testdataStatusLabel(preview.testdata_status) || "测试数据未标记"}</span>
        </div>
        <div className="oj-tag-list">{preview.tags.map(tag => <span key={tag} className="oj-tag">{tag}</span>)}</div>
        <p className="share-excerpt">{preview.statement_excerpt}</p>
        <div className="oj-modal-actions"><button className="oj-button oj-button--primary" type="button" disabled={importing} onClick={() => void importNow()}>{importing ? "导入中…" : "导入到我的题库"}</button></div>
      </div>}
    </section>
  </div>;
}
