export type ProblemExample = {
  input: string;
  output: string;
  explanation?: string | null;
};

export type ProblemSummary = {
  id: string;
  display_id: number | null;
  source_type: string;
  slug: string;
  title: string;
  difficulty: string;
  tags: string[];
  supported_languages: string[];
  time_limit_ms: number;
  memory_limit_kb: number;
  testdata_status: string;
  solved: boolean;
  n_submit: number;
  n_accept: number;
  updated_at: string;
};

export type ProblemDetail = ProblemSummary & {
  statement: string;
  input_description: string;
  output_description: string;
  examples: ProblemExample[];
  constraints: string;
  checker_type: string;
  judge_config: string;
  files_summary: Record<string, { count: number; size_bytes: number }>;
  testdata_verified_at: string | null;
  testdata_verification_method: string | null;
  testdata_error: string | null;
  created_at: string;
};

export type ProblemShare = {
  id: string;
  code: string;
  display_code: string;
  include_testdata: boolean;
  testdata_size_bytes: number;
  import_count: number;
  created_at: string;
  expires_at: string | null;
};

export type ProblemSharePreview = {
  code: string;
  title: string;
  difficulty: string;
  tags: string[];
  statement_excerpt: string;
  include_testdata: boolean;
  testdata_count: number;
  testdata_size_bytes: number;
  testdata_status: string;
  created_at: string;
  expires_at: string | null;
};

export type ProblemPage = {
  items: ProblemSummary[];
  page: number;
  page_size: number;
  total: number;
};

export type ProblemFacets = {
  difficulties: string[];
  tags: string[];
};

export type ProblemFile = {
  name: string;
  kind: "testdata" | "additional";
  size_bytes: number;
  sha256: string;
  content_type: string;
  updated_at: string;
  synthetic: boolean;
};

export type ProblemFileList = {
  items: ProblemFile[];
  total_size_bytes: number;
};

export type JudgeConfig = {
  yaml: string;
  parsed: Record<string, unknown>;
  warnings: string[];
};

export type SubmissionCreated = {
  id: string;
  status: number;
};

export type SubmissionSummary = {
  id: string;
  problem_id: string;
  problem_display_id: number | null;
  problem_title: string;
  language: string;
  status: number;
  score: number;
  time_ms: number;
  memory_kb: number;
  type: "submit" | "run" | "verify";
  created_at: string;
  judged_at: string | null;
};

export type SubmissionCase = {
  case_no: number;
  subtask_id: number | null;
  status: number;
  score: number;
  time_ms: number;
  memory_kb: number;
  message: string | null;
};

export type SubmissionDetail = SubmissionSummary & {
  code: string;
  compile_output: string | null;
  stdout: string | null;
  stderr: string | null;
  message: string | null;
  rejudge_count: number;
  cases: SubmissionCase[];
};

export type SubmissionPage = {
  items: SubmissionSummary[];
  page: number;
  page_size: number;
  total: number;
};

export type CaseStat = {
  case_no: number;
  total: number;
  passed: number;
};

export type ProblemStatistics = {
  total_submissions: number;
  accepted_submissions: number;
  acceptance_rate: number;
  status_counts: Record<string, number>;
  case_stats: CaseStat[];
  avg_time_ms: number;
  max_time_ms: number;
  avg_memory_kb: number;
  max_memory_kb: number;
  language_counts: Record<string, number>;
  recent: SubmissionSummary[];
};

export type LanguageInfo = {
  id: string;
  name: string;
  version: string;
  source_file: string;
  time_rate: number;
  memory_rate: number;
};
