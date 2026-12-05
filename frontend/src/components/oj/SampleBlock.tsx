"use client";

import { useState } from "react";
import type { ProblemExample } from "../../lib/oj/types";

export default function SampleBlock({ example, index }: { example: ProblemExample; index: number }) {
  const [copied, setCopied] = useState<"input" | "output" | null>(null);

  async function copy(kind: "input" | "output", value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(kind);
      window.setTimeout(() => setCopied(null), 1200);
    } catch {
      setCopied(null);
    }
  }

  return (
    <div className="oj-sample">
      <div className="oj-sample-head">
        <strong>样例 {index + 1}</strong>
        {example.explanation && <span className="oj-muted">{example.explanation}</span>}
      </div>
      <div className="oj-sample-grid">
        <div className="oj-sample-pane">
          <div className="oj-sample-label">
            输入数据 {index + 1}
            <button type="button" onClick={() => copy("input", example.input)}>{copied === "input" ? "已复制" : "Copy"}</button>
          </div>
          <pre>{example.input || "（无）"}</pre>
        </div>
        <div className="oj-sample-pane">
          <div className="oj-sample-label">
            输出数据 {index + 1}
            <button type="button" onClick={() => copy("output", example.output)}>{copied === "output" ? "已复制" : "Copy"}</button>
          </div>
          <pre>{example.output || "（无）"}</pre>
        </div>
      </div>
    </div>
  );
}
