"use client";

import Link from "next/link";
import { use, useCallback, useEffect, useRef, useState } from "react";
import Navbar from "../../../../components/Navbar";
import CaseTable from "../../../../components/oj/CaseTable";
import CodeEditor from "../../../../components/oj/CodeEditor";
import MarkdownContent from "../../../../components/oj/MarkdownContent";
import TestdataStatusBadge from "../../../../components/oj/TestdataStatusBadge";
import VerdictBadge from "../../../../components/oj/VerdictBadge";
import { getProblem, getSubmission, runSolution, streamSubmission, submitSolution } from "../../../../lib/oj/api";
import { formatMemory, formatTime } from "../../../../lib/oj/format";
import { isTerminal, languageLabel } from "../../../../lib/oj/status";
import { testdataBlocksSubmit, testdataNeedsWarning, testdataSubmitHint } from "../../../../lib/oj/testdata";
import type { ProblemDetail, SubmissionDetail } from "../../../../lib/oj/types";

const CPP_TEMPLATE = `#include <bits/stdc++.h>
using namespace std;

int main() {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);

    return 0;
}
`;

const PYTHON_TEMPLATE = `import sys


def solve() -> None:
    pass


if __name__ == "__main__":
    solve()
`;

type Tab = "result" | "output" | "compile";

export default function ProblemIdePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [problem, setProblem] = useState<ProblemDetail | null>(null);
  const [language, setLanguage] = useState("cpp17");
  const [code, setCode] = useState("");
  const [runInput, setRunInput] = useState("");
  const [activeTab, setActiveTab] = useState<Tab>("result");
  const [submission, setSubmission] = useState<SubmissionDetail | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const pollTimer = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    getProblem(id)
      .then((data) => {
        setProblem(data);
        const initial = data.supported_languages[0] || "cpp17";
        setLanguage(initial);
        const key = `oj:draft:${data.id}:${initial}`;
        setCode(localStorage.getItem(key) || (initial === "python3" ? PYTHON_TEMPLATE : CPP_TEMPLATE));
      })
      .catch((reason) => setError(reason instanceof Error ? reason.message : "题目加载失败"));
  }, [id]);

  function switchLanguage(next: string) {
    if (!problem) return;
    localStorage.setItem(`oj:draft:${problem.id}:${language}`, code);
    setLanguage(next);
    setCode(localStorage.getItem(`oj:draft:${problem.id}:${next}`) || (next === "python3" ? PYTHON_TEMPLATE : CPP_TEMPLATE));
  }

  function updateCode(next: string) {
    setCode(next);
    if (problem) localStorage.setItem(`oj:draft:${problem.id}:${language}`, next);
  }

  const refresh = useCallback(async (submissionId: string) => {
    const detail = await getSubmission(submissionId);
    setSubmission(detail);
    if (isTerminal(detail.status)) {
      setStreaming(false);
      if (detail.type === "run") setActiveTab("output");
      else setActiveTab("result");
    }
    return detail;
  }, []);

  const watch = useCallback((submissionId: string) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setStreaming(true);
    streamSubmission(
      submissionId,
      (frame) => {
        if (frame.event === "snapshot" || frame.event === "case" || frame.event === "status" || frame.event === "done") {
          void refresh(submissionId);
        }
      },
      controller.signal,
    ).catch(() => {
      if (controller.signal.aborted) return;
      const tick = async () => {
        try {
          const detail = await refresh(submissionId);
          if (isTerminal(detail.status)) {
            if (pollTimer.current) window.clearInterval(pollTimer.current);
            pollTimer.current = null;
          }
        } catch {
          // keep polling until the page is left
        }
      };
      void tick();
      pollTimer.current = window.setInterval(() => void tick(), 1000);
    });
  }, [refresh]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      if (pollTimer.current) window.clearInterval(pollTimer.current);
    };
  }, []);

  async function submit() {
    if (!problem || busy) return;
    const hint = testdataSubmitHint(problem.testdata_status);
    if (testdataBlocksSubmit(problem.testdata_status)) {
      setError(hint);
      return;
    }
    if (testdataNeedsWarning(problem.testdata_status) && !window.confirm(hint)) return;
    setBusy(true);
    setError("");
    try {
      const created = await submitSolution({ problem_id: problem.id, language, code });
      setActiveTab("result");
      setSubmission(null);
      watch(created.id);
      void refresh(created.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "提交失败");
    } finally {
      setBusy(false);
    }
  }

  async function run() {
    if (!problem || busy) return;
    setBusy(true);
    setError("");
    try {
      const created = await runSolution({ problem_id: problem.id, language, code, input: runInput });
      setActiveTab("output");
      setSubmission(null);
      watch(created.id);
      void refresh(created.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "运行失败");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (!problem) return;
      if (event.key === "F9") {
        event.preventDefault();
        void run();
      } else if (event.key === "F10") {
        event.preventDefault();
        void submit();
      } else if (event.altKey && event.key.toLowerCase() === "q") {
        event.preventDefault();
        window.location.href = `/problems/${problem.display_id ?? problem.id}`;
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  if (!problem) {
    return <><Navbar /><main className="oj-page"><div className="oj-card oj-empty">{error || "正在加载题目…"}</div></main></>;
  }

  return (
    <>
      <Navbar />
      <main className="oj-ide-page">
        <div className="oj-ide-topbar">
          <div className="oj-ide-title">
            <Link className="oj-link-button" href={`/problems/${problem.display_id ?? problem.id}`}>← 返回题目</Link>
            <strong>#{problem.display_id} {problem.title}</strong>
            {submission && <VerdictBadge status={submission.status} />}
          </div>
          <div className="oj-ide-actions">
            <label className="oj-language-select">语言
              <select value={language} onChange={(event) => switchLanguage(event.target.value)}>
                {problem.supported_languages.map((item) => <option key={item} value={item}>{languageLabel(item)}</option>)}
              </select>
            </label>
            <button className="oj-button" type="button" onClick={() => void run()} disabled={busy || streaming}>运行自测 <kbd>F9</kbd></button>
            <button className="oj-button oj-button--primary" type="button" onClick={() => void submit()} disabled={busy || streaming || testdataBlocksSubmit(problem.testdata_status)}>提交评测 <kbd>F10</kbd></button>
            <Link className="oj-button" href={`/problems/${problem.display_id ?? problem.id}`}>退出 <kbd>Alt+Q</kbd></Link>
          </div>
        </div>
        {error && <div className="oj-error">{error}</div>}
        <div className="oj-ide-layout">
          <aside className="oj-ide-problem">
            <h1>{problem.title}</h1>
            <div className="oj-meta-line"><span>{formatTime(problem.time_limit_ms)}</span><span>{formatMemory(problem.memory_limit_kb)}</span><TestdataStatusBadge status={problem.testdata_status} error={problem.testdata_error} /></div>
            {testdataBlocksSubmit(problem.testdata_status) && <div className="oj-submit-warning">{testdataSubmitHint(problem.testdata_status)}</div>}
            {testdataNeedsWarning(problem.testdata_status) && <div className="oj-submit-warning">{testdataSubmitHint(problem.testdata_status)}</div>}
            <section><h2>题目描述</h2><MarkdownContent content={problem.statement} /></section>
            <section><h2>输入格式</h2><MarkdownContent content={problem.input_description} /></section>
            <section><h2>输出格式</h2><MarkdownContent content={problem.output_description} /></section>
            <section><h2>样例</h2>{problem.examples.map((example, index) => <div className="oj-ide-sample" key={index}><div><span>输入 {index + 1}</span><pre>{example.input || "（无）"}</pre></div><div><span>输出 {index + 1}</span><pre>{example.output || "（无）"}</pre></div></div>)}</section>
            <section><h2>数据范围</h2><MarkdownContent content={problem.constraints} /></section>
          </aside>
          <section className="oj-ide-workbench">
            <div className="oj-ide-editor">
              <CodeEditor value={code} language={language} onChange={updateCode} height="100%" />
            </div>
            <div className="oj-ide-bottom">
              <div className="oj-tabs">
                <button className={activeTab === "result" ? "active" : ""} type="button" onClick={() => setActiveTab("result")}>评测结果</button>
                <button className={activeTab === "output" ? "active" : ""} type="button" onClick={() => setActiveTab("output")}>自测输出</button>
                <button className={activeTab === "compile" ? "active" : ""} type="button" onClick={() => setActiveTab("compile")}>编译信息</button>
              </div>
              {activeTab === "result" && (
                submission?.type === "run" ? (
                  <div className="oj-empty-inline">这是自测运行，切换到「自测输出」查看结果。</div>
                ) : submission ? <CaseTable cases={submission.cases} /> : <div className="oj-empty-inline">{streaming ? "正在评测…" : "提交后在这里查看测试点。"}</div>
              )}
              {activeTab === "output" && (
                <div className="oj-self-test">
                  <label>自测输入<textarea rows={4} value={runInput} onChange={(event) => setRunInput(event.target.value)} placeholder="输入程序的标准输入" /></label>
                  <div className="oj-self-output">
                    <span>输出</span>
                    <pre>{submission?.stdout || submission?.stderr || (submission?.status === 1 ? "（无输出）" : "还没有运行结果。")}</pre>
                  </div>
                </div>
              )}
              {activeTab === "compile" && <pre className="oj-compile-output">{submission?.compile_output || "还没有编译信息。"}</pre>}
            </div>
          </section>
        </div>
      </main>
    </>
  );
}
