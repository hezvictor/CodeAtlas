"use client";

import Link from "next/link";
import { use, useCallback, useEffect, useState } from "react";
import Navbar from "../../../components/Navbar";
import MarkdownContent from "../../../components/oj/MarkdownContent";
import ProblemEditor from "../../../components/oj/ProblemEditor";
import ProblemSidebar from "../../../components/oj/ProblemSidebar";
import SampleBlock from "../../../components/oj/SampleBlock";
import ShareProblemDialog from "../../../components/oj/ShareProblemDialog";
import TestdataStatusBadge from "../../../components/oj/TestdataStatusBadge";
import { copyProblem, deleteProblem, downloadTestdataZip, getProblem, markTestdataVerified, rejudgeProblem } from "../../../lib/oj/api";
import { formatMemory, formatTime } from "../../../lib/oj/format";
import { testdataBlocksSubmit, testdataNeedsWarning, testdataStatusLabel } from "../../../lib/oj/testdata";
import type { ProblemDetail } from "../../../lib/oj/types";

export default function ProblemDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [problem, setProblem] = useState<ProblemDetail | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setProblem(await getProblem(id));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "题目加载失败");
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!problem) return;
    const identifier = problem.display_id ?? problem.id;
    function onKeyDown(event: KeyboardEvent) {
      if (event.altKey && event.key.toLowerCase() === "e") {
        event.preventDefault();
        window.location.href = `/problems/${identifier}/ide`;
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [problem]);

  async function remove() {
    if (!problem || !window.confirm(`确定删除「${problem.title}」吗？题目和测试数据都会被删除。`)) return;
    setBusy(true);
    try {
      await deleteProblem(problem.id);
      window.location.href = "/problems";
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    if (!problem) return;
    setBusy(true);
    try {
      const copied = await copyProblem(problem.id);
      window.location.href = `/problems/${copied.display_id ?? copied.id}`;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "复制失败");
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    if (!problem) return;
    try {
      await downloadTestdataZip(problem.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "下载失败");
    }
  }

  async function verifyTestdata() {
    if (!problem) return;
    if (!window.confirm("确认这份测试数据已经人工检查可用吗？标记后详情页不再显示未校验提示。")) return;
    setBusy(true);
    try {
      setProblem(await markTestdataVerified(problem.id));
      setNotice("测试数据已标记为已校验。");
      window.setTimeout(() => setNotice(""), 3000);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "标记失败");
    } finally {
      setBusy(false);
    }
  }

  async function rejudgeAll() {
    if (!problem || !window.confirm("确定重测这道题的全部提交记录吗？")) return;
    setBusy(true);
    try {
      const result = await rejudgeProblem(problem.id);
      setNotice(`已重新入队 ${result.queued} 条提交。`);
      window.setTimeout(() => setNotice(""), 3000);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重测失败");
    } finally {
      setBusy(false);
    }
  }

  if (error && !problem) {
    return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">{error}<div><Link className="oj-link-button" href="/problems">返回题库</Link></div></div></main></>;
  }
  if (!problem) {
    return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">正在加载题目…</div></main></>;
  }

  const identifier = problem.display_id ?? problem.id;
  const submitBlocked = testdataBlocksSubmit(problem.testdata_status);
  return (
    <>
      <Navbar />
      <main className="oj-page oj-problem-detail">
        <div className="oj-breadcrumb"><Link href="/problems">我的题库</Link><span>/</span><span>#{problem.display_id} {problem.title}</span></div>
        {notice && <div className="oj-notice">{notice}</div>}
        {error && <div className="oj-error">{error}</div>}
        <header className="oj-problem-header">
          <div>
            <h1>{problem.title}</h1>
            <div className="oj-meta-line">
              <span>ID: <b>{problem.display_id}</b></span>
              <span>传统题</span>
              <span>{formatTime(problem.time_limit_ms)}</span>
              <span>{formatMemory(problem.memory_limit_kb)}</span>
              <span>尝试: {problem.n_submit}</span>
              <span>已通过: {problem.n_accept}</span>
              <span>难度: {problem.difficulty}</span>
              <span>{problem.source_type === "default" ? "注册默认题" : problem.source_type === "shared" ? "分享导入" : "我的题目"}</span>
              <TestdataStatusBadge status={problem.testdata_status} error={problem.testdata_error} />
            </div>
            <div className="oj-tag-list">{problem.tags.map((tag) => <span key={tag} className="oj-tag">{tag}</span>)}</div>
          </div>
          <div className="oj-header-actions">
            <Link className="oj-button oj-button--primary" href={`/problems/${identifier}/ide`}>进入在线编程模式</Link>
            {submitBlocked
              ? <span className="oj-button" aria-disabled="true" title={testdataStatusLabel(problem.testdata_status)}>提交不可用</span>
              : <Link className="oj-button" href={`/problems/${identifier}/ide?submit=1`}>提交</Link>}
          </div>
        </header>
        {problem.testdata_status === "missing" && <div className="oj-submit-warning">
          该题还没有测试数据，提交评测不可用；可以先用自定义输入运行自测，或到
          <Link href={`/problems/${identifier}/files`}>文件页</Link>添加测试数据。
        </div>}
        {problem.testdata_status === "invalid" && <div className="oj-submit-warning">
          测试数据校验未通过，提交评测已禁用。{problem.testdata_error || ""}
          <Link href={`/problems/${identifier}/files`}>查看测试数据</Link>
        </div>}
        {testdataNeedsWarning(problem.testdata_status) && <div className="oj-submit-warning">
          测试数据由 AI 生成且尚未校验，评测结果可能不准确；提交前会再次确认。
        </div>}

        <div className="oj-detail-layout">
          <article className="oj-card oj-statement">
            <section>
              <h2>题目描述</h2>
              <MarkdownContent content={problem.statement} />
            </section>
            <section>
              <h2>输入格式</h2>
              <MarkdownContent content={problem.input_description} />
            </section>
            <section>
              <h2>输出格式</h2>
              <MarkdownContent content={problem.output_description} />
            </section>
            <section>
              <h2>样例</h2>
              {problem.examples.length ? problem.examples.map((example, index) => <SampleBlock key={index} example={example} index={index} />) : <p className="oj-muted">暂无样例。</p>}
            </section>
            <section>
              <h2>数据范围</h2>
              <MarkdownContent content={problem.constraints} />
            </section>
          </article>
          <ProblemSidebar
            problem={problem}
            busy={busy}
            onEdit={() => setEditing(true)}
            onCopy={() => void copy()}
            onShare={() => setSharing(true)}
            onDelete={() => void remove()}
            onDownload={() => void download()}
            onRejudge={() => void rejudgeAll()}
            onVerifyTestdata={() => void verifyTestdata()}
          />
        </div>
      </main>
      {editing && <ProblemEditor problem={problem} onClose={() => setEditing(false)} onSaved={(saved) => { setEditing(false); setProblem(saved); }} />}
      {sharing && <ShareProblemDialog problem={problem} onClose={() => setSharing(false)} />}
    </>
  );
}
