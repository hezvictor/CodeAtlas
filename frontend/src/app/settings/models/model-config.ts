export type ModelKind = "chat" | "embedding" | "reranker";

export type ModelConfig = {
  id: string;
  kind: ModelKind;
  name: string;
  base_url: string;
  model_name: string;
  context_window_tokens: number | null;
  enabled: boolean;
  status: string;
  verification_error: string | null;
  usability_status: string;
  usability_error: string | null;
  usability_tested_at: string | null;
  tool_capability: string;
  tool_probe_error: string | null;
  tool_tested_at: string | null;
  last_tested_at: string | null;
  has_api_key: boolean;
  created_at: string;
  updated_at: string;
};

export const MODEL_KINDS: { id: ModelKind; label: string; description: string }[] = [
  {
    id: "chat",
    label: "聊天模型",
    description: "聊天、题目分析和 ACM 模式都使用这里启用的卡片。一次只能启用一张。",
  },
  {
    id: "embedding",
    label: "Embedding 模型",
    description: "知识库索引和检索使用这里启用的卡片。当前数据库向量维度固定为 1024；更换模型后建议重建已有索引。",
  },
  {
    id: "reranker",
    label: "Reranker",
    description: "可选。启用后参与知识库检索重排；没有启用时自动使用 RRF 排序。",
  },
];

export function statusLabel(status: string): string {
  return ({
    verified: "连接成功",
    unsupported: "不支持自动测试",
    failed: "连接失败",
    unverified: "待测试",
  } as Record<string, string>)[status] || "待测试";
}

export function statusTone(status: string): "ready" | "warning" | "error" | "idle" {
  if (status === "verified") return "ready";
  if (status === "unsupported") return "warning";
  if (status === "failed") return "error";
  return "idle";
}

export function usabilityLabel(status: string): string {
  return ({
    verified: "模型可用",
    failed: "模型不可用",
    unverified: "模型未验证",
  } as Record<string, string>)[status] || "模型未验证";
}

export function usabilityTone(status: string): "ready" | "error" | "idle" {
  if (status === "verified") return "ready";
  if (status === "failed") return "error";
  return "idle";
}

export function toolCapabilityLabel(value: string): string {
  return ({
    verified: "支持工具",
    unsupported: "仅聊天",
    failed: "工具调用异常",
    unknown: "工具能力未验证",
  } as Record<string, string>)[value] || "工具能力未验证";
}

export function toolCapabilityTone(value: string): "ready" | "warning" | "error" | "idle" {
  if (value === "verified") return "ready";
  if (value === "unsupported") return "warning";
  if (value === "failed") return "error";
  return "idle";
}

export function canUseTools(value: string): boolean {
  return value === "verified";
}

export function canEnable(status: string, usabilityStatus: string): boolean {
  const reachable = status === "verified" || status === "unsupported";
  return reachable && usabilityStatus === "verified";
}

export function enableHint(status: string, usabilityStatus: string): string {
  if (status !== "verified" && status !== "unsupported") return "请先测试连接，再启用这张卡片";
  if (usabilityStatus !== "verified") return "请先完成模型可用性测试，再启用这张卡片";
  return "启用这张卡片";
}

export function configsOfKind(configs: ModelConfig[], kind: ModelKind): ModelConfig[] {
  return configs.filter(config => config.kind === kind);
}

export function enabledConfig(configs: ModelConfig[], kind: ModelKind): ModelConfig | undefined {
  return configsOfKind(configs, kind).find(config => config.enabled);
}

export function enabledSummary(configs: ModelConfig[], kind: ModelKind): string {
  const current = enabledConfig(configs, kind);
  return current ? `当前启用：${current.name}` : "当前没有启用卡片";
}

export function formatContextWindow(tokens: number | null): string {
  if (!tokens) return "";
  if (tokens >= 1000) return `${Math.round(tokens / 1000)}k 上下文`;
  return `${tokens} tokens`;
}

export function formatTestedAt(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return `最近测试 ${date.toLocaleString("zh-CN", { hour12: false })}`;
}

export function formatUsabilityAt(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return `最近可用性测试 ${date.toLocaleString("zh-CN", { hour12: false })}`;
}

export function parseContextWindow(value: string): number | null | undefined {
  const text = value.trim();
  if (!text) return null;
  const tokens = Number(text);
  if (!Number.isInteger(tokens) || tokens < 256 || tokens > 2_000_000) return undefined;
  return tokens;
}
