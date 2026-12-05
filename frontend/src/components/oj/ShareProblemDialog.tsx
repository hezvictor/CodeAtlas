"use client";

import { useEffect, useState } from "react";
import { createProblemShare, listProblemShares, revokeProblemShare } from "../../lib/oj/api";
import type { ProblemDetail, ProblemShare } from "../../lib/oj/types";

async function copyText(text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    return true;
  } catch {
    window.prompt("复制分享码", text);
    return false;
  }
}

export default function ShareProblemDialog({ problem, onClose }: { problem: ProblemDetail; onClose: () => void }) {
  const [includeTestdata, setIncludeTestdata] = useState(true);
  const [expiresInDays, setExpiresInDays] = useState<number | null>(30);
  const [share, setShare] = useState<ProblemShare | null>(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    listProblemShares(problem.id).then(rows => { if (!cancelled) setShare(rows[0] || null); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [problem.id]);

  async function generate() {
    setLoading(true); setError(""); setCopied(false);
    try {
      setShare(await createProblemShare(problem.id, {
        include_testdata: includeTestdata, expires_in_days: expiresInDays,
      }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "生成分享码失败");
    } finally { setLoading(false); }
  }

  async function copy() {
    if (!share) return;
    setCopied(await copyText(share.display_code));
    window.setTimeout(() => setCopied(false), 1800);
  }

  async function revoke() {
    if (!share) return;
    if (!window.confirm("撤销后，已经拿到这个分享码的人将无法再导入。确定撤销吗？")) return;
    setLoading(true); setError("");
    try {
      await revokeProblemShare(share.id);
      setShare(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "撤销失败");
    } finally { setLoading(false); }
  }

  return <div className="oj-modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="oj-modal" role="dialog" aria-modal="true" aria-labelledby="share-dialog-title">
      <header className="oj-modal-head">
        <div><div className="oj-eyebrow">SHARE PROBLEM</div><h2 id="share-dialog-title">分享题目</h2></div>
        <button className="oj-button" type="button" onClick={onClose}>关闭</button>
      </header>
      <p className="oj-muted">分享码会冻结当前题目内容。朋友导入后会得到一份独立副本，不会影响你的题目。</p>
      {error && <div className="oj-error">{error}</div>}
      {!share ? <div className="share-options">
        <label className="share-check"><input type="checkbox" checked={includeTestdata} onChange={event => setIncludeTestdata(event.target.checked)} /> 包含测试数据（朋友导入后可直接评测）</label>
        <label className="share-expire">有效期
          <select value={expiresInDays === null ? "never" : String(expiresInDays)} onChange={event => setExpiresInDays(event.target.value === "never" ? null : Number(event.target.value))}>
            <option value="30">30 天</option>
            <option value="7">7 天</option>
            <option value="1">1 天</option>
            <option value="never">永久（可手动撤销）</option>
          </select>
        </label>
        <div className="oj-modal-actions"><button className="oj-button oj-button--primary" type="button" disabled={loading} onClick={() => void generate()}>{loading ? "生成中…" : "生成分享码"}</button></div>
      </div> : <div className="share-result">
        <div className="share-code">{share.display_code}</div>
        <div className="oj-meta-line">
          <span>{share.include_testdata ? "含测试数据" : "仅题面"}</span>
          <span>已被导入 {share.import_count} 次</span>
          <span>{share.expires_at ? `有效期至 ${new Date(share.expires_at).toLocaleString("zh-CN", { hour12: false })}` : "永久有效"}</span>
        </div>
        <div className="oj-modal-actions">
          <button className="oj-button oj-button--primary" type="button" onClick={() => void copy()}>{copied ? "已复制" : "复制分享码"}</button>
          <button className="oj-button" type="button" disabled={loading} onClick={() => void revoke()}>撤销</button>
        </div>
      </div>}
    </section>
  </div>;
}
