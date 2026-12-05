"use client";

import Link from "next/link";
import { use, useEffect, useState } from "react";
import Navbar from "../../../../components/Navbar";
import FileManager from "../../../../components/oj/FileManager";
import { getProblem } from "../../../../lib/oj/api";
import type { ProblemDetail } from "../../../../lib/oj/types";

export default function ProblemFilesPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [problem, setProblem] = useState<ProblemDetail | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    getProblem(id).then(setProblem).catch((reason) => setError(reason instanceof Error ? reason.message : "题目加载失败"));
  }, [id]);

  return (
    <>
      <Navbar />
      <main className="oj-page">
        <div className="oj-breadcrumb"><Link href="/problems">我的题库</Link><span>/</span><Link href={`/problems/${problem?.display_id ?? id}`}>{problem?.title || "题目"}</Link><span>/</span><span>文件</span></div>
        <div className="oj-page-head">
          <div>
            <div className="oj-eyebrow">TESTDATA & FILES</div>
            <h1>测试数据与文件</h1>
            <p className="oj-muted">测试数据遵循 Hydro 的 1.in / 1.out / config.yaml 约定；也可以直接上传 zip。</p>
          </div>
          {problem && <Link className="oj-button" href={`/problems/${problem.display_id ?? problem.id}`}>返回题目</Link>}
        </div>
        {error && <div className="oj-error">{error}</div>}
        {problem ? <FileManager problemId={problem.id} /> : <div className="oj-card oj-empty">正在加载题目…</div>}
      </main>
    </>
  );
}
