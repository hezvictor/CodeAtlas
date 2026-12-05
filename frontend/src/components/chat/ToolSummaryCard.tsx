"use client";

import Link from "next/link";
import type { ToolSummary, ToolSummaryItem } from "../../lib/chat/types";

const TOOL_LABELS: Record<string, string> = {
  create_problem: "创建题目",
  update_problem: "修改题目",
  add_test_cases: "写入测试数据",
  validate_problem: "校验题目",
  verify_problem: "参考解校验",
  delete_problem: "删除题目",
  search_problems: "搜索题库",
  get_problem: "读取题目",
  get_problem_facets: "读取题库分类",
};

const STATUS_LABELS: Record<string, string> = {
  ok: "已完成",
  verified: "已校验",
  confirmation_required: "等待确认",
  pending: "等待确认",
  confirmed: "已确认",
  cancelled: "已取消",
  expired: "已过期",
  invalid: "校验失败",
  failed: "失败",
  timeout: "超时",
  unavailable: "暂不可用",
  unverified: "未校验",
  missing: "无测试数据",
  budget_exceeded: "超出预算",
};

function statusTone(status: string): string {
  if (["ok", "verified", "confirmed"].includes(status)) return "ok";
  if (["confirmation_required", "pending", "unverified", "missing"].includes(status)) return "warn";
  return "error";
}

function problemHref(item: ToolSummaryItem): string | null {
  if (!item.problem_id) return null;
  return `/problems/${item.display_id ?? item.problem_id}`;
}

function Item({ item, onToolAction }: { item: ToolSummaryItem; onToolAction?: (actionId: string, confirm: boolean) => void }) {
  const href = item.tool === "delete_problem" && item.status === "confirmed" ? null : problemHref(item);
  const pending = item.tool === "delete_problem" && item.action_id
    && (item.status === "confirmation_required" || item.status === "pending");
  const changed = item.changed?.length ? `字段：${item.changed.join("、")}` : "";
  const files = item.files?.length ? `${item.files.length} 个文件` : "";
  const cases = item.cases ? `${item.cases} 个测试点` : "";
  return <li className={`tool-summary-item ${statusTone(item.status)}`}>
    <div className="tool-summary-row">
      <strong>{TOOL_LABELS[item.tool] || item.tool}</strong>
      <span className={`tool-summary-status ${statusTone(item.status)}`}>{STATUS_LABELS[item.status] || item.status}</span>
    </div>
    {item.message ? <p>{item.message}</p> : null}
    {changed ? <p>{changed}</p> : null}
    {files ? <p>{files}</p> : null}
    {cases ? <p>{cases}</p> : null}
    {item.error ? <p className="tool-summary-error">{item.error}</p> : null}
    {item.diff ? <details className="tool-summary-diff"><summary>查看修改</summary>
      {Object.entries(item.diff).map(([field, value]) => <div key={field}><b>{field}</b><del>{value.old}</del><ins>{value.new}</ins></div>)}
    </details> : null}
    <div className="tool-summary-actions">
      {href ? <Link href={href} className="message-action">打开题目</Link> : null}
      {pending && item.action_id && onToolAction ? <>
        <button type="button" className="message-action danger" onClick={() => onToolAction(item.action_id!, true)}>确认删除</button>
        <button type="button" className="message-action" onClick={() => onToolAction(item.action_id!, false)}>取消</button>
      </> : null}
    </div>
  </li>;
}

export default function ToolSummaryCard({ summary, onToolAction }: {
  summary?: ToolSummary | null;
  onToolAction?: (actionId: string, confirm: boolean) => void;
}) {
  const items = summary?.items || [];
  if (!items.length) return null;
  return <section className="tool-summary" aria-label="Agent 工具结果">
    <header><span>AGENT TOOLS</span><small>{items.length} 个操作</small></header>
    <ul>{items.map((item, index) => <Item key={`${item.tool}-${item.action_id || item.problem_id || index}`} item={item} onToolAction={onToolAction} />)}</ul>
  </section>;
}
