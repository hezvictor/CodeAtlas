"use client";

import { useCallback, useEffect, useState } from "react";
import Navbar from "../../components/Navbar";
import ImportShareDialog from "../../components/oj/ImportShareDialog";
import ProblemEditor from "../../components/oj/ProblemEditor";
import ProblemTable from "../../components/oj/ProblemTable";
import { copyProblem, deleteProblem, getProblemFacets, getProblems } from "../../lib/oj/api";
import { getToken } from "../../lib/auth";
import type { ProblemDetail, ProblemFacets, ProblemPage, ProblemSummary } from "../../lib/oj/types";

export default function ProblemsPage() {
  const [token, setToken] = useState("");
  const [query, setQuery] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [tag, setTag] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<ProblemPage | null>(null);
  const [facets, setFacets] = useState<ProblemFacets | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [editorProblem, setEditorProblem] = useState<ProblemDetail | null | undefined>(undefined);
  const [importOpen, setImportOpen] = useState(false);

  useEffect(() => setToken(getToken()), []);

  useEffect(() => {
    if (!token) return;
    getProblemFacets().then(setFacets).catch(() => undefined);
  }, [token]);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    try {
      const data = await getProblems({ query, difficulty, tag, status: statusFilter, page, page_size: 20 });
      setResult(data);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "题库加载失败");
    } finally {
      setLoading(false);
    }
  }, [token, query, difficulty, tag, statusFilter, page]);

  useEffect(() => {
    if (!token) return;
    const timer = window.setTimeout(() => void load(), 180);
    return () => window.clearTimeout(timer);
  }, [token, load]);

  function changeFilter(setter: (value: string) => void, value: string) {
    setPage(1);
    setter(value);
  }

  async function handleDelete(problem: ProblemSummary) {
    if (!window.confirm(`确定删除「${problem.title}」吗？题目和测试数据都会被删除。`)) return;
    try {
      await deleteProblem(problem.id);
      if (result?.items.length === 1 && page > 1) setPage((value) => value - 1);
      else await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
    }
  }

  async function handleCopy(problem: ProblemSummary) {
    try {
      const copied = await copyProblem(problem.id);
      window.location.href = `/problems/${copied.display_id ?? copied.id}`;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "复制失败");
    }
  }

  if (!token) {
    return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">请先登录后再浏览题库。</div></main></>;
  }

  return (
    <>
      <Navbar />
      <main className="oj-page">
        <div className="oj-page-head">
          <div>
            <div className="oj-eyebrow">PROBLEM LIBRARY</div>
            <h1>我的题库</h1>
            <p className="oj-muted">每个用户拥有独立的题目与测试数据；注册时收到的默认题也可以自由修改。</p>
          </div>
          <div className="oj-head-actions">
            <span className="oj-counter">{result ? `${result.total} 道题目` : "加载中…"}</span>
            <button className="oj-button" type="button" onClick={() => setImportOpen(true)}>导入分享码</button>
            <button className="oj-button oj-button--primary" type="button" onClick={() => setEditorProblem(null)}>＋ 新建题目</button>
          </div>
        </div>

        <div className="oj-filters">
          <input value={query} onChange={(event) => changeFilter(setQuery, event.target.value)} placeholder="搜索题目标题或题面" aria-label="搜索题目" />
          <select value={difficulty} onChange={(event) => changeFilter(setDifficulty, event.target.value)} aria-label="按难度筛选">
            <option value="">全部难度</option>
            {(facets?.difficulties || []).map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
          <select value={tag} onChange={(event) => changeFilter(setTag, event.target.value)} aria-label="按标签筛选">
            <option value="">全部标签</option>
            {(facets?.tags || []).map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
          <select value={statusFilter} onChange={(event) => changeFilter(setStatusFilter, event.target.value)} aria-label="按状态筛选">
            <option value="">全部状态</option>
            <option value="solved">已通过</option>
            <option value="attempted">尝试过</option>
            <option value="unsolved">未提交</option>
          </select>
        </div>

        {error && <div className="oj-error">{error}</div>}
        {loading && !result && <div className="oj-card oj-empty">正在加载题库…</div>}
        {result && !result.items.length && <div className="oj-card oj-empty">没有找到匹配题目，换个筛选条件或新建一道题。</div>}
        {result && result.items.length > 0 && (
          <>
            <ProblemTable items={result.items} onCopy={(problem) => void handleCopy(problem)} onDelete={(problem) => void handleDelete(problem)} />
            <div className="oj-pagination">
              <button className="oj-button" type="button" disabled={loading || page <= 1} onClick={() => setPage((value) => value - 1)}>上一页</button>
              <span className="oj-muted">第 {result.page} 页 / 共 {Math.max(1, Math.ceil(result.total / result.page_size))} 页</span>
              <button className="oj-button" type="button" disabled={loading || page * result.page_size >= result.total} onClick={() => setPage((value) => value + 1)}>下一页</button>
            </div>
          </>
        )}

        {importOpen && <ImportShareDialog
          onClose={() => setImportOpen(false)}
          onImported={problem => { setImportOpen(false); window.location.href = `/problems/${problem.display_id ?? problem.id}`; }}
        />}

        {editorProblem !== undefined && (
          <ProblemEditor
            problem={editorProblem}
            onClose={() => setEditorProblem(undefined)}
            onSaved={(saved) => {
              setEditorProblem(undefined);
              if (!editorProblem) window.location.href = `/problems/${saved.display_id ?? saved.id}`;
              else void load();
            }}
          />
        )}
      </main>
    </>
  );
}
