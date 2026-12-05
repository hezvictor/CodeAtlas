"use client";

import Link from "next/link";
import { formatDate } from "../../lib/oj/format";
import type { ProblemSummary } from "../../lib/oj/types";

type Props = {
  items: ProblemSummary[];
  onCopy: (problem: ProblemSummary) => void;
  onDelete: (problem: ProblemSummary) => void;
};

export default function ProblemTable({ items, onCopy, onDelete }: Props) {
  return (
    <div className="oj-table-wrap oj-problem-table-wrap">
      <table className="oj-table oj-problem-table">
        <thead>
          <tr>
            <th className="oj-col-status">状态</th>
            <th>题目</th>
            <th className="oj-col-difficulty">难度</th>
            <th className="oj-col-tags">标签</th>
            <th className="oj-col-rate">提交 / 通过</th>
            <th className="oj-col-updated">更新时间</th>
            <th className="oj-col-actions">操作</th>
          </tr>
        </thead>
        <tbody>
          {items.map((problem) => (
            <tr key={problem.id}>
              <td className="oj-col-status">
                {problem.solved ? (
                  <span className="oj-solved" title="已通过">✓</span>
                ) : problem.n_submit > 0 ? (
                  <span className="oj-attempted" title="尝试过">·</span>
                ) : (
                  <span className="oj-muted">—</span>
                )}
              </td>
              <td>
                <div className="oj-problem-title-cell">
                  <span className="oj-problem-id">#{problem.display_id ?? "—"}</span>
                  <Link href={`/problems/${problem.display_id ?? problem.id}`} className="oj-problem-link">
                    {problem.title}
                  </Link>
                  {problem.source_type === "default" && <span className="oj-mini-tag">默认</span>}
                </div>
              </td>
              <td><span className={`oj-difficulty oj-difficulty--${problem.difficulty}`}>{problem.difficulty}</span></td>
              <td>
                <div className="oj-tag-list">
                  {problem.tags.length ? problem.tags.slice(0, 4).map((tag) => <span key={tag} className="oj-tag">{tag}</span>) : <span className="oj-muted">—</span>}
                </div>
              </td>
              <td className="oj-mono">{problem.n_submit} / {problem.n_accept}</td>
              <td className="oj-muted oj-nowrap">{formatDate(problem.updated_at)}</td>
              <td>
                <div className="oj-row-actions">
                  <Link className="oj-link-button" href={`/problems/${problem.display_id ?? problem.id}`}>查看</Link>
                  <button className="oj-link-button" type="button" onClick={() => onCopy(problem)}>复制</button>
                  <button className="oj-link-button oj-danger" type="button" onClick={() => onDelete(problem)}>删除</button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
