"use client";

import Link from "next/link";
import { use, useCallback, useEffect, useState } from "react";
import Navbar from "../../../components/Navbar";
import CaseTable from "../../../components/oj/CaseTable";
import VerdictBadge from "../../../components/oj/VerdictBadge";
import { getSubmission, rejudgeSubmission, streamSubmission } from "../../../lib/oj/api";
import { formatDate, formatMemory, formatTime } from "../../../lib/oj/format";
import { isTerminal, languageLabel } from "../../../lib/oj/status";
import type { SubmissionDetail } from "../../../lib/oj/types";

export default function SubmissionDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [submission, setSubmission] = useState<SubmissionDetail | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const detail = await getSubmission(id);
      setSubmission(detail);
      return detail;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "提交加载失败");
      return null;
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!submission || isTerminal(submission.status)) return;
    const controller = new AbortController();
    const timer = window.setInterval(() => { void load(); }, 1500);
    streamSubmission(id, () => { void load(); }, controller.signal).catch(() => undefined);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [id, submission?.status, load]); // eslint-disable-line react-hooks/exhaustive-deps

  async function rejudge() {
    if (!window.confirm("确定重测这条提交吗？")) return;
    setBusy(true);
    try {
      await rejudgeSubmission(id);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重测失败");
    } finally {
      setBusy(false);
    }
  }

  if (!submission) return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">{error || "正在加载提交…"}</div></main></>;

  return (
    <>
      <Navbar />
      <main className="oj-page">
        <div className="oj-breadcrumb"><Link href="/submissions">评测记录</Link><span>/</span><span>{submission.id.slice(0, 8)}</span></div>
        <div className="oj-page-head">
          <div>
            <h1>提交 #{submission.id.slice(0, 8)}</h1>
            <div className="oj-meta-line">
              <VerdictBadge status={submission.status} />
              <span>题目：<Link href={`/problems/${submission.problem_display_id ?? submission.problem_id}`}>#{submission.problem_display_id} {submission.problem_title}</Link></span>
              <span>语言：{languageLabel(submission.language)}</span>
              <span>分数：{submission.score}</span>
              <span>时间：{formatTime(submission.time_ms)}</span>
              <span>内存：{formatMemory(submission.memory_kb)}</span>
              <span>提交于 {formatDate(submission.created_at)}</span>
            </div>
          </div>
          <div className="oj-head-actions">
            <button className="oj-button" type="button" onClick={() => void rejudge()} disabled={busy || !isTerminal(submission.status)}>重测</button>
            <Link className="oj-button" href={`/problems/${submission.problem_display_id ?? submission.problem_id}`}>返回题目</Link>
          </div>
        </div>
        {error && <div className="oj-error">{error}</div>}
        {submission.message && <div className="oj-warning">{submission.message}</div>}
        <section className="oj-card">
          <h2>测试点</h2>
          <CaseTable cases={submission.cases} />
        </section>
        <section className="oj-card">
          <h2>代码</h2>
          <pre className="oj-code-view">{submission.code}</pre>
        </section>
        {submission.compile_output && <section className="oj-card"><h2>编译信息</h2><pre className="oj-compile-output">{submission.compile_output}</pre></section>}
        {(submission.stdout || submission.stderr) && <section className="oj-card"><h2>运行输出</h2>{submission.stdout && <pre className="oj-compile-output">{submission.stdout}</pre>}{submission.stderr && <pre className="oj-compile-output">{submission.stderr}</pre>}</section>}
      </main>
    </>
  );
}
