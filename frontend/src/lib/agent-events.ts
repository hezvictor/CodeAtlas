export type AgentStep = { id: string; title: string; state: "running" | "retrying" | "ok" | "no_hit" | "failed"; count?: number; sequence: number };
type AgentEvent = { step_id?: string; status?: string; count?: number; sequence?: number; title?: string; tool?: string; [key: string]: unknown };

const STEP_EVENT = /^(model|retrieval|tool)\.(started|completed|retrying|failed)$/;

function stateOf(name: string, data: AgentEvent): AgentStep["state"] {
  if (name.endsWith("started")) return "running";
  if (name.endsWith("retrying")) return "retrying";
  if (data.status === "no_hit") return "no_hit";
  if (data.status === "ok" || data.status === "verified" || data.status === "confirmation_required") return "ok";
  return "failed";
}

export function reduceAgentEvent(steps: AgentStep[], name: string, data: AgentEvent): AgentStep[] {
  if (["run.completed", "run.failed", "run.interrupted", "run.waiting"].includes(name)) return steps.map(step => step.state === "running" || step.state === "retrying" ? { ...step, state: "failed" } : step);
  if (!data.step_id || !STEP_EVENT.test(name)) return steps;
  const prior = steps.find(step => step.id === data.step_id);
  const sequence = data.sequence || 0;
  if (prior && prior.sequence >= sequence) return steps;
  const title = name.startsWith("tool.")
    ? (data.title || "调用工具")
    : name.startsWith("retrieval.") ? "检索知识库" : "整理回答";
  const step: AgentStep = { id: data.step_id, title, state: stateOf(name, data), sequence, count: data.count };
  const settled = name === "model.started" ? steps.map(item => item.id.startsWith("model-") && (item.state === "running" || item.state === "retrying") ? { ...item, state: "failed" as const } : item) : steps;
  return prior ? settled.map(item => item.id === step.id ? step : item) : [...settled, step];
}

export function runErrorMessage(code?: string) {
  return ({ CONTEXT_CAPACITY_UNKNOWN: "模型容量未知，请减少临时资料后重试。", CONTEXT_CAPACITY_EXCEEDED: "上下文超过模型容量，请选择更大容量模型或减少会话资料。全文未被截断。", TEMPORARY_CONTEXT_LOST: "临时资料缓存已失效，请重新上传所需文件，再恢复同一次运行。", TEMPORARY_QUOTE_LIMIT: "回答引用临时原文超过保存限制，请调整问题后重试。", TEMPORARY_CONTENT_PERSISTENCE: "回答包含临时原文，已拦截保存，请调整问题后重试。", TEMPORARY_METADATA_PERSISTENCE: "回答含临时文件元数据，已拦截保存。", RUN_BUDGET_EXCEEDED: "本次运行达到次数或时间预算，请调整问题后重试。", CONTEXT_WAIT_EXPIRED: "等待补充临时资料已超过7天，本次运行结束。", CHAT_MODEL_NOT_CONFIGURED: "尚未启用聊天模型，请先到模型配置启用一张聊天卡片。", MODEL_REQUEST_FAILED: "模型请求失败：请确认该模型已开通且名称可用，或到模型配置换一张聊天卡片后重试。", MODEL_TOOL_PROTOCOL_ERROR: "模型返回了不合法的工具调用，本次已停止工具模式；请换一个支持工具调用的模型重试。" } as Record<string, string>)[code || ""] || "生成失败，请检查模型连接后重试。";
}
