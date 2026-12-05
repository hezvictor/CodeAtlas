"use client";

import Link from "next/link";
import { use, useEffect, useState } from "react";
import Navbar from "../../../../components/Navbar";
import SubmissionTable from "../../../../components/oj/SubmissionTable";
import { getProblem, getStatistics } from "../../../../lib/oj/api";
import { formatMemory, formatPercent, formatTime } from "../../../../lib/oj/format";
import { statusInfo } from "../../../../lib/oj/status";
import type { ProblemDetail, ProblemStatistics } from "../../../../lib/oj/types";

export default function ProblemStatisticsPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [problem, setProblem] = useState<ProblemDetail | null>(null);
  const [stats, setStats] = useState<ProblemStatistics | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([getProblem(id), getStatistics(id)])
      .then(([problemData, statsData]) => { setProblem(problemData); setStats(statsData); })
      .catch((reason) => setError(reason instanceof Error ? reason.message : "统计加载失败"));
  }, [id]);

  if (!problem || !stats) {
    return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">{error || "正在加载统计…"}</div></main></>;
  }

  const maxStatus = Math.max(1, ...Object.values(stats.status_counts));
  return (
    <>
      <Navbar />
      <main className="oj-page">
        <div className="oj-breadcrumb"><Link href="/problems">我的题库</Link><span>/</span><Link href={`/problems/${problem.display_id ?? problem.id}`}>{problem.title}</Link><span>/</span><span>统计</span></div>
        <div className="oj-page-head">
          <div><div className="oj-eyebrow">STATISTICS</div><h1>{problem.title} · 统计</h1><p className="oj-muted">只统计正式提交，自测运行不参与。</p></div>
          <Link className="oj-button" href={`/problems/${problem.display_id ?? problem.id}`}>返回题目</Link>
        </div>
        {error && <div className="oj-error">{error}</div>}
        <div className="oj-stat-grid">
          <div className="oj-card oj-stat"><span>总提交</span><strong>{stats.total_submissions}</strong></div>
          <div className="oj-card oj-stat"><span>通过提交</span><strong>{stats.accepted_submissions}</strong></div>
          <div className="oj-card oj-stat"><span>通过率</span><strong>{formatPercent(stats.acceptance_rate)}</strong></div>
          <div className="oj-card oj-stat"><span>平均 / 最大耗时</span><strong>{formatTime(stats.avg_time_ms)} <small>/ {formatTime(stats.max_time_ms)}</small></strong></div>
          <div className="oj-card oj-stat"><span>平均 / 最大内存</span><strong>{formatMemory(stats.avg_memory_kb)} <small>/ {formatMemory(stats.max_memory_kb)}</small></strong></div>
        </div>

        <div className="oj-stat-columns">
          <section className="oj-card">
            <h2>状态分布</h2>
            <div className="oj-bar-list">
              {Object.entries(stats.status_counts).sort((a, b) => Number(a[0]) - Number(b[0])).map(([code, count]) => {
                const info = statusInfo(Number(code));
                return <div className="oj-bar-row" key={code}><span>{info.short}</span><div className="oj-bar"><i className={`oj-bar-fill oj-bar-fill--${info.tone}`} style={{ width: `${(count / maxStatus) * 100}%` }} /></div><b>{count}</b></div>;
              })}
              {!Object.keys(stats.status_counts).length && <div className="oj-empty-inline">还没有正式提交。</div>}
            </div>
          </section>
          <section className="oj-card">
            <h2>语言分布</h2>
            <div className="oj-bar-list">
              {Object.entries(stats.language_counts).map(([language, count]) => (
                <div className="oj-bar-row" key={language}><span>{language}</span><div className="oj-bar"><i className="oj-bar-fill" style={{ width: `${(count / Math.max(1, ...Object.values(stats.language_counts))) * 100}%` }} /></div><b>{count}</b></div>
              ))}
              {!Object.keys(stats.language_counts).length && <div className="oj-empty-inline">还没有提交。</div>}
            </div>
          </section>
        </div>

        <section className="oj-card">
          <h2>测试点通过率</h2>
          <div className="oj-bar-list">
            {stats.case_stats.map((item) => (
              <div className="oj-bar-row" key={item.case_no}>
                <span>#{item.case_no}</span>
                <div className="oj-bar"><i className="oj-bar-fill oj-bar-fill--ac" style={{ width: `${item.total ? (item.passed / item.total) * 100 : 0}%` }} /></div>
                <b>{item.passed} / {item.total}</b>
              </div>
            ))}
            {!stats.case_stats.length && <div className="oj-empty-inline">还没有测试点结果。</div>}
          </div>
        </section>

        <section className="oj-card">
          <h2>最近提交</h2>
          <SubmissionTable items={stats.recent} />
        </section>
      </main>
    </>
  );
}
