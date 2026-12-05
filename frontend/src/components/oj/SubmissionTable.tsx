"use client";

import Link from "next/link";
import { formatDate, formatMemory, formatTime } from "../../lib/oj/format";
import { languageLabel } from "../../lib/oj/status";
import type { SubmissionSummary } from "../../lib/oj/types";
import VerdictBadge from "./VerdictBadge";

export default function SubmissionTable({ items }: { items: SubmissionSummary[] }) {
  if (!items.length) return <div className="oj-empty">还没有提交记录。</div>;
  return (
    <div className="oj-table-wrap">
      <table className="oj-table oj-submission-table">
        <thead>
          <tr><th>#</th><th>题目</th><th>状态</th><th>分数</th><th>时间</th><th>内存</th><th>语言</th><th>提交时间</th></tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.id}>
              <td className="oj-mono"><Link href={`/submissions/${item.id}`}>{item.id.slice(0, 8)}</Link></td>
              <td><Link href={`/problems/${item.problem_display_id ?? item.problem_id}`}>#{item.problem_display_id} {item.problem_title}</Link></td>
              <td><VerdictBadge status={item.status} /></td>
              <td className="oj-mono">{item.score}</td>
              <td className="oj-mono">{formatTime(item.time_ms)}</td>
              <td className="oj-mono">{formatMemory(item.memory_kb)}</td>
              <td>{languageLabel(item.language)}</td>
              <td className="oj-muted oj-nowrap">{formatDate(item.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
