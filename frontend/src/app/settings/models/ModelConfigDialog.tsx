"use client";

import { FormEvent, useEffect, useState } from "react";
import { API, apiFetch, getToken } from "../../../lib/auth";
import { formatContextWindow, ModelConfig, ModelKind, parseContextWindow } from "./model-config";

async function responseJson<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail || body.message;
    throw new Error(typeof detail === "string" ? detail : detail?.message || "请求失败");
  }
  return body as T;
}

type Props = {
  kind: ModelKind;
  editing: ModelConfig | null;
  onClose: () => void;
  onSaved: (message: string) => void;
};

const kindTitles: Record<ModelKind, string> = {
  chat: "聊天模型",
  embedding: "Embedding 模型",
  reranker: "Reranker",
};

export default function ModelConfigDialog({ kind, editing, onClose, onSaved }: Props) {
  const [name, setName] = useState(editing?.name || "");
  const [baseUrl, setBaseUrl] = useState(editing?.base_url || "");
  const [apiKey, setApiKey] = useState("");
  const [modelName, setModelName] = useState(editing?.model_name || "");
  const [contextWindow, setContextWindow] = useState(editing?.context_window_tokens ? String(editing.context_window_tokens) : "");
  const [models, setModels] = useState<string[]>([]);
  const [remoteError, setRemoteError] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [formError, setFormError] = useState("");
  const [saving, setSaving] = useState(false);
  const title = `${editing ? "编辑" : "新建"}${kindTitles[kind]}`;
  const headers = { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" };

  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);

  async function fetchModels() {
    const base = baseUrl.trim();
    if (!base) { setRemoteError("请先填写 Base URL"); return; }
    const useSavedKey = Boolean(editing && !apiKey.trim() && base === editing.base_url);
    if (!useSavedKey && !apiKey.trim()) {
      setRemoteError("请先填写 API Key；也可以先保存卡片，再回来获取模型列表");
      return;
    }
    setLoadingModels(true); setRemoteError("");
    try {
      const data = useSavedKey
        ? await responseJson<{ items: string[]; error?: string | null }>(await apiFetch(`${API}/model-configs/${editing?.id}/remote-models`, { method: "POST", headers }))
        : await responseJson<{ items: string[]; error?: string | null }>(await apiFetch(`${API}/model-configs/remote-models`, { method: "POST", headers, body: JSON.stringify({ base_url: base, api_key: apiKey.trim() }) }));
      if (data.error) { setRemoteError(data.error); setModels([]); return; }
      if (!data.items.length) { setRemoteError("服务商没有返回模型列表，可以直接手动填写模型名"); setModels([]); return; }
      setModels(data.items);
      if (!modelName.trim() && data.items.length === 1) setModelName(data.items[0]);
    } catch (error) {
      setRemoteError(error instanceof Error ? error.message : "获取模型列表失败");
    } finally {
      setLoadingModels(false);
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setFormError("");
    const trimmedName = name.trim();
    const trimmedBase = baseUrl.trim();
    const trimmedModel = modelName.trim();
    if (!trimmedName || !trimmedBase || !trimmedModel) { setFormError("名称、Base URL 和模型名称都不能为空"); return; }
    if (!editing && !apiKey.trim()) { setFormError("新建卡片必须填写 API Key"); return; }
    const window = kind === "chat" ? parseContextWindow(contextWindow) : null;
    if (window === undefined) { setFormError("上下文窗口必须是 256 到 2000000 之间的整数"); return; }
    const credentialsChanged = Boolean(editing && (trimmedBase !== editing.base_url || trimmedModel !== editing.model_name || apiKey.trim()));
    const payload: Record<string, unknown> = { name: trimmedName, base_url: trimmedBase, model_name: trimmedModel };
    if (kind === "chat") payload.context_window_tokens = window;
    if (apiKey.trim()) payload.api_key = apiKey.trim();
    if (!editing) payload.kind = kind;
    setSaving(true);
    try {
      await responseJson<ModelConfig>(await apiFetch(editing ? `${API}/model-configs/${editing.id}` : `${API}/model-configs`, {
        method: editing ? "PATCH" : "POST",
        headers,
        body: JSON.stringify(payload),
      }));
      onSaved(editing ? (credentialsChanged ? "卡片已更新；请重新测试后再启用" : "卡片已更新") : "卡片已创建；请测试连接后再启用");
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  return <div className="model-dialog-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="model-dialog" role="dialog" aria-modal="true" aria-labelledby="model-dialog-title">
      <div className="model-dialog-head">
        <div><div className="eyebrow">{editing ? "EDIT CARD" : "NEW CARD"}</div><h2 id="model-dialog-title">{title}</h2></div>
        <button className="model-dialog-close" type="button" aria-label="关闭" onClick={onClose}>×</button>
      </div>
      <p className="model-dialog-note">
        {kind === "chat" ? "启用后，聊天页面会直接使用这张卡片的 Base URL、Key 和模型名称。" : null}
        {kind === "embedding" ? "知识库索引和检索会使用这张卡片；向量维度仍需为 1024。" : null}
        {kind === "reranker" ? "可选卡片；启用后参与知识库检索重排。没有启用时使用 RRF。" : null}
      </p>
      <form className="model-form" onSubmit={save}>
        <label className="model-field"><span>配置名称</span><input autoFocus value={name} onChange={event => setName(event.target.value)} placeholder={kind === "chat" ? "例如 DeepSeek 聊天" : kind === "embedding" ? "例如 百炼 Embedding" : "例如 重排模型"} maxLength={100} required /></label>
        <label className="model-field"><span>Base URL</span><input value={baseUrl} onChange={event => setBaseUrl(event.target.value)} placeholder="https://api.example.com/v1" maxLength={500} required /><small>填写到 /v1 为止；测试只会请求 GET /models。</small></label>
        <label className="model-field"><span>API Key</span><input value={apiKey} onChange={event => setApiKey(event.target.value)} type="password" autoComplete="new-password" placeholder={editing ? "留空则保持原 Key" : "API Key"} maxLength={500} required={!editing} /><small>Key 会加密保存，页面不会回显明文。</small></label>
        <label className="model-field"><span>模型名称</span><div className="model-model-row"><input value={modelName} onChange={event => setModelName(event.target.value)} placeholder={kind === "chat" ? "例如 deepseek-chat" : kind === "embedding" ? "例如 text-embedding-v3" : "例如 bge-reranker-v2-m3"} list="model-remote-options" maxLength={200} required /><button className="pill model-model-fetch" type="button" onClick={fetchModels} disabled={loadingModels}>{loadingModels ? "获取中…" : "获取列表"}</button></div><datalist id="model-remote-options">{models.map(model => <option key={model} value={model} />)}</datalist>{remoteError ? <small className="model-field-error">{remoteError}</small> : null}</label>
        {kind === "chat" ? <label className="model-field"><span>上下文窗口（可选）</span><input value={contextWindow} onChange={event => setContextWindow(event.target.value)} inputMode="numeric" placeholder="例如 64000；留空则不预检容量" /><small>用于在发送前估算上下文是否超出模型容量。{contextWindow.trim() && parseContextWindow(contextWindow) ? `当前：${formatContextWindow(parseContextWindow(contextWindow) || 0)}` : ""}</small></label> : null}
        {formError ? <p className="model-form-error" role="alert">{formError}</p> : null}
        <div className="model-dialog-actions"><button className="pill" type="button" onClick={onClose}>取消</button><button className="pill fill" type="submit" disabled={saving}>{saving ? "保存中…" : "保存卡片"}</button></div>
      </form>
    </div>
  </div>;
}
