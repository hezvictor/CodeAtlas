"use client";

import { useCallback, useEffect, useState } from "react";
import Navbar from "../../components/Navbar";
import SubmissionTable from "../../components/oj/SubmissionTable";
import { getSubmissions } from "../../lib/oj/api";
import { getToken } from "../../lib/auth";
import type { SubmissionPage } from "../../lib/oj/types";

export default function SubmissionsPage() {
  const [token, setToken] = useState("");
  const [result, setResult] = useState<SubmissionPage | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => setToken(getToken()), []);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    try {
      setResult(await getSubmissions({ status: statusFilter ? Number(statusFilter) : undefined, page, page_size: 20 }));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "提交记录加载失败");
    } finally {
      setLoading(false);
    }
  }, [token, statusFilter, page]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!token) return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">请先登录。</div></main></>;

  return (
    <>
      <Navbar />
      <main className="oj-page">
        <div className="oj-page-head">
          <div><div className="oj-eyebrow">SUBMISSIONS</div><h1>评测记录</h1><p className="oj-muted">查看你的提交、测试点结果与代码。</p></div>
          <div className="oj-head-actions">
            <select value={statusFilter} onChange={(event) => { setPage(1); setStatusFilter(event.target.value); }} aria-label="按状态筛选">
              <option value="">全部状态</option>
              <option value="1">Accepted</option>
              <option value="2">Wrong Answer</option>
              <option value="3">Time Limit Exceeded</option>
              <option value="4">Memory Limit Exceeded</option>
              <option value="6">Runtime Error</option>
              <option value="7">Compile Error</option>
            </select>
            <span className="oj-counter">{result ? `${result.total} 条记录` : "加载中…"}</span>
          </div>
        </div>
        {error && <div className="oj-error">{error}</div>}
        {loading && !result && <div className="oj-card oj-empty">正在加载提交记录…</div>}
        {result && <SubmissionTable items={result.items} />}
        {result && result.total > result.page_size && (
          <div className="oj-pagination">
            <button className="oj-button" type="button" disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>上一页</button>
            <span className="oj-muted">第 {result.page} 页</span>
            <button className="oj-button" type="button" disabled={page * result.page_size >= result.total} onClick={() => setPage((value) => value + 1)}>下一页</button>
          </div>
        )}
      </main>
    </>
  );
}
