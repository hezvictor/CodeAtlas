import { formatMemory, formatTime } from "../../lib/oj/format";
import type { SubmissionCase } from "../../lib/oj/types";
import VerdictBadge from "./VerdictBadge";

export default function CaseTable({ cases }: { cases: SubmissionCase[] }) {
  if (!cases.length) return <div className="oj-empty-inline">还没有测试点结果。</div>;
  return (
    <div className="oj-table-wrap">
      <table className="oj-table oj-case-table">
        <thead>
          <tr><th>测试点</th><th>状态</th><th>时间</th><th>内存</th><th>得分</th><th>说明</th></tr>
        </thead>
        <tbody>
          {cases.map((item) => (
            <tr key={item.case_no}>
              <td className="oj-mono">#{item.case_no}{item.subtask_id !== null ? ` / ST${item.subtask_id}` : ""}</td>
              <td><VerdictBadge status={item.status} /></td>
              <td className="oj-mono">{formatTime(item.time_ms)}</td>
              <td className="oj-mono">{formatMemory(item.memory_kb)}</td>
              <td className="oj-mono">{item.score}</td>
              <td className="oj-case-message">{item.message || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
