"use client";

import Link from "next/link";
import type { ProblemDetail } from "../../lib/oj/types";

type Props = {
  problem: ProblemDetail;
  busy?: boolean;
  onEdit: () => void;
  onCopy: () => void;
  onDelete: () => void;
  onDownload: () => void;
  onRejudge: () => void;
  onShare?: () => void;
  onVerifyTestdata?: () => void;
};

export default function ProblemSidebar({ problem, busy, onEdit, onCopy, onDelete, onDownload, onRejudge, onShare, onVerifyTestdata }: Props) {
  const identifier = problem.display_id ?? problem.id;
  return (
    <aside className="oj-sidebar">
      <div className="oj-sidebar-card">
        <Link className="oj-sidebar-action oj-sidebar-action--primary" href={`/problems/${identifier}/ide`}>
          <span>▶</span> 进入在线编程模式
          <kbd>Alt+E</kbd>
        </Link>
        <Link className="oj-sidebar-action" href={`/problems/${identifier}/ide?submit=1`}><span>⇧</span> 提交</Link>
        <button className="oj-sidebar-action" type="button" onClick={onRejudge} disabled={busy}><span>↻</span> 重测整题</button>
        <Link className="oj-sidebar-action" href={`/problems/${identifier}/files`}><span>▤</span> 文件</Link>
        <Link className="oj-sidebar-action" href={`/problems/${identifier}/statistics`}><span>▥</span> 统计</Link>
        <button className="oj-sidebar-action" type="button" onClick={onEdit}><span>✎</span> 编辑</button>
        <Link className="oj-sidebar-action" href={`/problems/${identifier}/files?config=1`}><span>⚙</span> 评测设置</Link>
        <button className="oj-sidebar-action" type="button" onClick={onDownload}><span>⇩</span> 下载测试数据</button>
        {onVerifyTestdata && (problem.testdata_status === "unverified" || problem.testdata_status === "invalid") && (
          <button className="oj-sidebar-action" type="button" onClick={onVerifyTestdata} disabled={busy}><span>✓</span> 标记测试数据已校验</button>
        )}
        <button className="oj-sidebar-action" type="button" onClick={onCopy}><span>⧉</span> 复制题目</button>
        {onShare && <button className="oj-sidebar-action" type="button" onClick={onShare}><span>⤴</span> 分享题目</button>}
        <button className="oj-sidebar-action oj-danger" type="button" onClick={onDelete}><span>⌫</span> 删除</button>
      </div>
      <div className="oj-sidebar-card">
        <div className="oj-sidebar-title">AI 助教</div>
        <Link className="oj-sidebar-action" href={`/chat?problem_id=${problem.id}&mode=acm_analysis`}><span>◇</span> AI 分析</Link>
        <Link className="oj-sidebar-action" href={`/chat?problem_id=${problem.id}&mode=acm_solution`}><span>◆</span> AI 解题</Link>
      </div>
    </aside>
  );
}
