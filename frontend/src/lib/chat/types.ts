export type ChatMode = "normal" | "acm_analysis" | "acm_solution";
export type SolutionLanguage = "cpp" | "java" | "python";
export type KnowledgeKind = "material" | "code";

export const CHAT_MODE_LABELS: Record<ChatMode, string> = {
  normal: "普通模式",
  acm_analysis: "ACM 分析",
  acm_solution: "ACM 解题",
};

export const CHAT_MODE_DESCRIPTIONS: Record<ChatMode, string> = {
  normal: "通用问答，读取资料与临时文件",
  acm_analysis: "拆解题目，不输出完整代码",
  acm_solution: "按你的代码风格生成竞赛程序",
};

export const SOLUTION_LANGUAGE_LABELS: Record<SolutionLanguage, string> = {
  cpp: "C++",
  java: "Java",
  python: "Python",
};

export const KIND_LABELS: Record<KnowledgeKind, string> = {
  material: "资料",
  code: "代码",
};

export type RetrievalStatus = "not_requested" | "pending" | "no_hit" | "ok" | "failed";

export type RetrievalPoolSummary = { candidates: number; kept: number; documents: number };

export type RetrievalSummary = {
  status?: RetrievalStatus;
  materials?: RetrievalPoolSummary;
  code?: RetrievalPoolSummary;
  reranked?: boolean;
  fallback?: string;
  elapsed_ms?: number;
};

export type Citation = {
  chunk_id: string;
  quote: string;
  score: number;
  locator?: Record<string, unknown>;
  document_title?: string | null;
  file_name?: string | null;
  kind?: string | null;
  explicitly_cited?: boolean;
  source_deleted?: boolean;
};

export type Conversation = {
  id: string;
  title: string;
  updated_at: string;
  pinned?: boolean;
  mode?: string;
};

export type ToolSummaryItem = {
  tool: string;
  title?: string;
  status: string;
  problem_id?: string;
  display_id?: number | null;
  action_id?: string;
  submission_id?: string;
  testdata_status?: string;
  changed?: string[];
  diff?: Record<string, { old: string; new: string }>;
  files?: string[];
  cases?: number;
  issues?: string[];
  error?: string;
  message?: string;
};

export type ToolSummary = { items: ToolSummaryItem[] };

export type ChatMessage = {
  id?: string;
  created_at?: string;
  position?: number;
  role: "user" | "assistant";
  content: string;
  status?: string;
  problem_id?: string | null;
  mode?: ChatMode;
  solution_language?: SolutionLanguage | null;
  tool_summary?: ToolSummary | null;
};

export type ProblemSummary = {
  id: string;
  title: string;
  difficulty: string;
  tags: string[];
};

export type SessionFile = {
  id: string;
  original_filename?: string | null;
  title?: string | null;
  extension?: string | null;
  status?: string | null;
  characters?: number;
};

export type SessionSourceQuote = {
  chunk_id: string | null;
  message_id: string;
  quote: string;
};

export type SessionSourceDocument = {
  document_id: string;
  kind: KnowledgeKind | string;
  title: string;
  filename: string | null;
  cited: boolean;
  hits: number;
  last_used_at: string;
  deleted: boolean;
  quotes: SessionSourceQuote[];
};

export type SessionSources = {
  documents: SessionSourceDocument[];
  temporary_files: SessionFile[];
};

export function emptySources(): SessionSources {
  return { documents: [], temporary_files: [] };
}
