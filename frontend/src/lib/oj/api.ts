"use client";

import { API, apiFetch, getToken } from "../auth";
import { SseDecoder, type SseFrame } from "../sse";
import type {
  JudgeConfig,
  LanguageInfo,
  ProblemDetail,
  ProblemFacets,
  ProblemFileList,
  ProblemPage,
  ProblemShare,
  ProblemSharePreview,
  ProblemStatistics,
  SubmissionCreated,
  SubmissionDetail,
  SubmissionPage,
  SubmissionSummary,
} from "./types";

export class ApiError extends Error {
  code: string;
  status: number;
  details: unknown;

  constructor(message: string, code = "REQUEST_FAILED", status = 0, details: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

function authHeaders(): HeadersInit {
  return { Authorization: `Bearer ${getToken()}` };
}

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Authorization")) headers.set("Authorization", `Bearer ${getToken()}`);
  if (!(init.body instanceof FormData) && init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await apiFetch(`${API}${path}`, { ...init, headers });
  if (!response.ok) {
    let payload: { code?: string; message?: string; details?: unknown } = {};
    try {
      payload = await response.json();
    } catch {
      // ignore non-JSON errors
    }
    throw new ApiError(
      payload.message || `请求失败（${response.status}）`,
      payload.code || "REQUEST_FAILED",
      response.status,
      payload.details,
    );
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function filenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1]);
    } catch {
      return fallback;
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain?.[1] || fallback;
}

export async function getProblems(params: {
  query?: string;
  difficulty?: string;
  tag?: string;
  status?: string;
  page?: number;
  page_size?: number;
}): Promise<ProblemPage> {
  return request<ProblemPage>(`/problems${query(params)}`);
}

export async function getProblemFacets(): Promise<ProblemFacets> {
  return request<ProblemFacets>("/problems/facets");
}

export async function getProblem(identifier: string | number): Promise<ProblemDetail> {
  return request<ProblemDetail>(`/problems/${encodeURIComponent(String(identifier))}`);
}

export async function createProblem(payload: Record<string, unknown>): Promise<ProblemDetail> {
  return request<ProblemDetail>("/problems", { method: "POST", body: JSON.stringify(payload) });
}

export async function updateProblem(
  identifier: string | number,
  payload: Record<string, unknown>,
): Promise<ProblemDetail> {
  return request<ProblemDetail>(`/problems/${encodeURIComponent(String(identifier))}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteProblem(identifier: string | number): Promise<void> {
  await request<void>(`/problems/${encodeURIComponent(String(identifier))}`, { method: "DELETE" });
}

export async function createProblemShare(
  identifier: string | number,
  options: { include_testdata: boolean; expires_in_days: number | null },
): Promise<ProblemShare> {
  return request<ProblemShare>(`/problems/${encodeURIComponent(String(identifier))}/share`, {
    method: "POST",
    body: JSON.stringify(options),
  });
}

export async function listProblemShares(identifier: string | number): Promise<ProblemShare[]> {
  return request<ProblemShare[]>(`/problems/${encodeURIComponent(String(identifier))}/shares`);
}

export async function previewProblemShare(code: string): Promise<ProblemSharePreview> {
  return request<ProblemSharePreview>(`/problem-shares/${encodeURIComponent(code.trim())}`);
}

export async function importProblemShare(code: string): Promise<ProblemDetail> {
  return request<ProblemDetail>(`/problem-shares/${encodeURIComponent(code.trim())}/import`, {
    method: "POST",
  });
}

export async function revokeProblemShare(shareId: string): Promise<void> {
  return request<void>(`/problem-shares/${encodeURIComponent(shareId)}`, { method: "DELETE" });
}

export async function markTestdataVerified(identifier: string | number): Promise<ProblemDetail> {
  return request<ProblemDetail>(`/problems/${encodeURIComponent(String(identifier))}/testdata/verify`, {
    method: "POST",
  });
}

export async function copyProblem(identifier: string | number): Promise<ProblemDetail> {
  return request<ProblemDetail>(`/problems/${encodeURIComponent(String(identifier))}/copy`, {
    method: "POST",
  });
}

export async function getFiles(identifier: string | number): Promise<ProblemFileList> {
  return request<ProblemFileList>(`/problems/${encodeURIComponent(String(identifier))}/files`);
}

export async function uploadFiles(
  identifier: string | number,
  files: File[],
  kind: "testdata" | "additional",
  overwrite = false,
): Promise<{ uploaded: unknown[]; skipped: string[]; errors: string[] }> {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  return request(`/problems/${encodeURIComponent(String(identifier))}/files${query({ kind, overwrite })}`, {
    method: "POST",
    body: form,
  });
}

export async function writeTextFile(
  identifier: string | number,
  filename: string,
  content: string,
  kind: "testdata" | "additional",
): Promise<unknown> {
  return request(`/problems/${encodeURIComponent(String(identifier))}/files/${encodeURIComponent(filename)}${query({ kind })}`, {
    method: "PUT",
    body: JSON.stringify({ content }),
  });
}

export async function renameFile(
  identifier: string | number,
  filename: string,
  newName: string,
  kind: "testdata" | "additional",
): Promise<unknown> {
  return request(`/problems/${encodeURIComponent(String(identifier))}/files/${encodeURIComponent(filename)}${query({ kind })}`, {
    method: "PATCH",
    body: JSON.stringify({ new_name: newName }),
  });
}

export async function deleteFile(
  identifier: string | number,
  filename: string,
  kind: "testdata" | "additional",
): Promise<void> {
  await request<void>(`/problems/${encodeURIComponent(String(identifier))}/files/${encodeURIComponent(filename)}${query({ kind })}`, {
    method: "DELETE",
  });
}

export async function downloadFile(
  identifier: string | number,
  filename: string,
  kind: "testdata" | "additional",
): Promise<void> {
  const response = await apiFetch(
    `${API}/problems/${encodeURIComponent(String(identifier))}/files/${encodeURIComponent(filename)}${query({ kind, download: 1 })}`,
    { headers: authHeaders() },
  );
  if (!response.ok) throw new ApiError("下载失败", "DOWNLOAD_FAILED", response.status);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

export async function readTextFile(
  identifier: string | number,
  filename: string,
  kind: "testdata" | "additional",
): Promise<string> {
  const response = await apiFetch(
    `${API}/problems/${encodeURIComponent(String(identifier))}/files/${encodeURIComponent(filename)}${query({ kind })}`,
    { headers: authHeaders() },
  );
  if (!response.ok) throw new ApiError("文件读取失败", "FILE_NOT_FOUND", response.status);
  return response.text();
}

export async function getJudgeConfig(identifier: string | number): Promise<JudgeConfig> {
  return request<JudgeConfig>(`/problems/${encodeURIComponent(String(identifier))}/judge-config`);
}

export async function saveJudgeConfig(
  identifier: string | number,
  yaml: string,
): Promise<JudgeConfig> {
  return request<JudgeConfig>(`/problems/${encodeURIComponent(String(identifier))}/judge-config`, {
    method: "PUT",
    body: JSON.stringify({ yaml }),
  });
}

export async function importZip(
  identifier: string | number,
  file: File,
  kind: "testdata" | "additional" = "testdata",
): Promise<{ imported: string[]; skipped: string[]; errors: string[] }> {
  const form = new FormData();
  form.append("file", file);
  return request(`/problems/${encodeURIComponent(String(identifier))}/files/import-zip${query({ kind })}`, {
    method: "POST",
    body: form,
  });
}

export async function downloadTestdataZip(identifier: string | number): Promise<void> {
  const response = await apiFetch(
    `${API}/problems/${encodeURIComponent(String(identifier))}/testdata.zip`,
    { headers: authHeaders() },
  );
  if (!response.ok) throw new ApiError("下载失败", "DOWNLOAD_FAILED", response.status);
  const blob = await response.blob();
  const filename = filenameFromDisposition(
    response.headers.get("Content-Disposition"),
    "testdata.zip",
  );
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

export async function submitSolution(payload: {
  problem_id: string;
  language: string;
  code: string;
}): Promise<SubmissionCreated> {
  return request<SubmissionCreated>("/submissions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function runSolution(payload: {
  problem_id: string;
  language: string;
  code: string;
  input: string;
}): Promise<SubmissionCreated> {
  return request<SubmissionCreated>("/submissions/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getSubmissions(params: {
  problem_id?: string;
  status?: number;
  type?: string;
  page?: number;
  page_size?: number;
}): Promise<SubmissionPage> {
  return request<SubmissionPage>(`/submissions${query(params)}`);
}

export async function getSubmission(id: string): Promise<SubmissionDetail> {
  return request<SubmissionDetail>(`/submissions/${encodeURIComponent(id)}`);
}

export async function rejudgeSubmission(id: string): Promise<{ queued: number }> {
  return request(`/submissions/${encodeURIComponent(id)}/rejudge`, { method: "POST" });
}

export async function rejudgeProblem(identifier: string | number): Promise<{ queued: number }> {
  return request(`/problems/${encodeURIComponent(String(identifier))}/rejudge`, { method: "POST" });
}

export async function getStatistics(identifier: string | number): Promise<ProblemStatistics> {
  return request<ProblemStatistics>(`/problems/${encodeURIComponent(String(identifier))}/statistics`);
}

export async function getLanguages(): Promise<LanguageInfo[]> {
  return request<LanguageInfo[]>("/languages");
}

export async function streamSubmission(
  id: string,
  onFrame: (frame: SseFrame) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await apiFetch(`${API}/submissions/${encodeURIComponent(id)}/stream`, {
    headers: { ...authHeaders(), Accept: "text/event-stream" },
    signal,
  });
  if (!response.ok || !response.body) throw new ApiError("实时连接失败", "SSE_FAILED", response.status);
  const reader = response.body.getReader();
  const decoder = new SseDecoder();
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const frame of decoder.push(value)) onFrame(frame);
    }
  } finally {
    reader.releaseLock();
  }
}

export function submissionSummaryType(item: SubmissionSummary): string {
  return item.type;
}
