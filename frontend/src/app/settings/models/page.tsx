"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Navbar from "../../../components/Navbar";
import { API, apiFetch, getToken } from "../../../lib/auth";
import ModelConfigDialog from "./ModelConfigDialog";
import {
  canEnable,
  configsOfKind,
  enabledConfig,
  enabledSummary,
  enableHint,
  formatContextWindow,
  formatTestedAt,
  formatUsabilityAt,
  MODEL_KINDS,
  ModelConfig,
  ModelKind,
  statusLabel,
  statusTone,
  toolCapabilityLabel,
  toolCapabilityTone,
  usabilityLabel,
  usabilityTone,
} from "./model-config";
import { EditIcon, KindIcon, PlusIcon, TestIcon, TrashIcon } from "./icons";

async function responseJson<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail || body.message;
    throw new Error(typeof detail === "string" ? detail : detail?.message || "请求失败");
  }
  return body as T;
}

type DialogState = { kind: ModelKind; editing: ModelConfig | null } | null;

export default function ModelSettingsPage() {
  const [token, setToken] = useState("");
  const [configs, setConfigs] = useState<ModelConfig[]>([]);
  const [tab, setTab] = useState<ModelKind>("chat");
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState("");
  const [testingId, setTestingId] = useState("");
  const [verifyingId, setVerifyingId] = useState("");
  const [dialog, setDialog] = useState<DialogState>(null);
  const [deleteTarget, setDeleteTarget] = useState<ModelConfig | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    const access = getToken();
    setToken(access);
    if (!access) { setLoading(false); return; }
    const rows = await responseJson<ModelConfig[]>(await apiFetch(`${API}/model-configs`, { headers: { Authorization: `Bearer ${access}` }, cache: "no-store" }));
    setConfigs(rows);
    setError("");
  }, []);

  useEffect(() => {
    setLoading(true);
    load().catch(caught => setError(caught instanceof Error ? caught.message : "模型配置加载失败")).finally(() => setLoading(false));
  }, [load]);

  useEffect(() => {
    const refresh = () => { if (document.visibilityState === "visible" && getToken()) load().catch(() => undefined); };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    return () => { document.removeEventListener("visibilitychange", refresh); window.removeEventListener("focus", refresh); };
  }, [load]);

  const currentConfigs = useMemo(() => configsOfKind(configs, tab), [configs, tab]);
  const currentEnabled = useMemo(() => enabledConfig(configs, tab), [configs, tab]);

  async function toggle(config: ModelConfig) {
    if (busyId) return;
    setBusyId(config.id); setError(""); setMessage("");
    try {
      await responseJson<ModelConfig>(await apiFetch(`${API}/model-configs/${config.id}/${config.enabled ? "disable" : "enable"}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
      }));
      await load();
      setMessage(config.enabled ? `已停用「${config.name}」` : `已启用「${config.name}」，同类型的其他卡片已自动停用`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "切换启用状态失败");
    } finally { setBusyId(""); }
  }

  async function test(config: ModelConfig) {
    if (testingId) return;
    setTestingId(config.id); setError(""); setMessage(`正在测试「${config.name}」，只请求 GET /models…`);
    try {
      const updated = await responseJson<ModelConfig>(await apiFetch(`${API}/model-configs/${config.id}/test`, {
        method: "POST",
        headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
      }));
      setConfigs(items => items.map(item => item.id === updated.id ? updated : item));
      setMessage(updated.status === "verified" ? "连接成功，可以启用这张卡片"
        : updated.status === "unsupported" ? "服务商不支持 GET /models；无法自动验证，但仍可启用"
        : updated.verification_error || "连接失败，请检查 Base URL 和 API Key");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "测试连接失败");
    } finally { setTestingId(""); }
  }

  async function verifyModel(config: ModelConfig) {
    if (verifyingId) return;
    setVerifyingId(config.id); setError(""); setMessage(`正在真实调用「${config.name}」验证模型可用性…`);
    try {
      const updated = await responseJson<ModelConfig>(await apiFetch(`${API}/model-configs/${config.id}/verify-model`, {
        method: "POST",
        headers: { Authorization: `Bearer ${getToken()}`, "Content-Type": "application/json" },
      }));
      setConfigs(items => items.map(item => item.id === updated.id ? updated : item));
      if (updated.usability_status !== "verified") {
        setMessage(updated.usability_error || "模型不可用，请检查模型名称是否已开通");
      } else if (updated.tool_capability === "verified") {
        setMessage("聊天可用，工具往返验证通过；普通聊天会自动启用题库工具");
      } else if (updated.tool_capability === "unsupported") {
        setMessage("聊天可用，但该模型仅支持聊天，不会收到题库工具");
      } else {
        setMessage(updated.tool_probe_error || "聊天可用；工具能力暂时未能确认，普通聊天不受影响");
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "模型可用性验证失败");
    } finally { setVerifyingId(""); }
  }

  async function remove(config: ModelConfig) {
    setBusyId(config.id); setError(""); setMessage("");
    try {
      await responseJson<void>(await apiFetch(`${API}/model-configs/${config.id}`, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${getToken()}` },
      }));
      if (dialog?.editing?.id === config.id) setDialog(null);
      await load();
      setMessage("卡片已删除");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "删除卡片失败");
    } finally { setBusyId(""); setDeleteTarget(null); }
  }

  if (!token) return <><Navbar /><main className="workspace"><h1 className="page-title">请先登录</h1><p className="sub">登录后才能管理模型配置。</p></main></>;

  return <>
    <Navbar />
    <main className="workspace model-settings-page">
      <div className="eyebrow">MODEL SETTINGS</div>
      <div className="model-settings-hero">
        <div>
          <h1 className="page-title">模型配置</h1>
          <p className="sub">每张卡片是一组独立的 Base URL、API Key 和模型名称。聊天、知识库索引和重排只读取当前启用的卡片；同一类型同时只能启用一张。启用前需要先「测试」连接，再「验证」模型能真实调用；聊天卡片还会做一次工具往返探测，不支持工具的模型仍可用于普通聊天，但会标记为「仅聊天」。</p>
        </div>
        <button className="pill fill model-new-button" type="button" onClick={() => setDialog({ kind: tab, editing: null })}><PlusIcon /> 新建卡片</button>
      </div>

      <div className="model-tabs" role="tablist" aria-label="模型类型">
        {MODEL_KINDS.map(kind => {
          const items = configsOfKind(configs, kind.id);
          return <button
            key={kind.id}
            className={`model-tab ${tab === kind.id ? "active" : ""}`}
            role="tab"
            aria-selected={tab === kind.id}
            type="button"
            onClick={() => setTab(kind.id)}
          >
            <span className={`model-tab-icon ${kind.id}`}><KindIcon kind={kind.id} /></span>
            <span className="model-tab-text"><b>{kind.label}</b><small>{items.length} 张卡片{items.some(item => item.enabled) ? " · 使用中" : ""}</small></span>
          </button>;
        })}
      </div>

      <section className="model-section" aria-live="polite">
        <div className="model-section-head">
          <div>
            <h2>{MODEL_KINDS.find(kind => kind.id === tab)?.label}</h2>
            <p>{MODEL_KINDS.find(kind => kind.id === tab)?.description}</p>
          </div>
          <span className={`model-enabled-summary ${currentEnabled ? "on" : ""}`}>{enabledSummary(configs, tab)}</span>
        </div>

        {loading ? <div className="panel model-empty">正在读取模型配置…</div>
          : currentConfigs.length === 0 ? <div className="panel model-empty">
            <strong>还没有{tab === "chat" ? "聊天" : tab === "embedding" ? " Embedding" : " Reranker"}卡片</strong>
            <p>新建一张卡片，填写 Base URL、API Key 和模型名称，先测试连接，再验证模型可用后即可启用。</p>
            <button className="pill fill" type="button" onClick={() => setDialog({ kind: tab, editing: null })}><PlusIcon /> 新建卡片</button>
          </div>
          : <div className="model-card-list">
            {currentConfigs.map(config => {
              const busy = busyId === config.id;
              const testing = testingId === config.id;
              const verifying = verifyingId === config.id;
              const enableDisabled = !config.enabled && !canEnable(config.status, config.usability_status);
              return <article className={`model-card ${config.enabled ? "enabled" : ""}`} key={config.id}>
                <div className={`model-card-icon ${config.kind}`}><KindIcon kind={config.kind} /></div>
                <div className="model-card-body">
                  <div className="model-card-title">
                    <strong>{config.name}</strong>
                    {config.enabled ? <span className="model-in-use">使用中</span> : null}
                    <span className={`model-status ${statusTone(config.status)}`}>{statusLabel(config.status)}</span>
                    <span className={`model-status ${usabilityTone(config.usability_status)}`}>{usabilityLabel(config.usability_status)}</span>
                    {config.kind === "chat" ? <span className={`model-status ${toolCapabilityTone(config.tool_capability)}`}>{toolCapabilityLabel(config.tool_capability)}</span> : null}
                  </div>
                  <div className="model-card-meta">
                    <span className="model-pill">{config.model_name}</span>
                    {config.context_window_tokens ? <span>{formatContextWindow(config.context_window_tokens)}</span> : null}
                    <span>{config.has_api_key ? "Key 已保存" : "未保存 Key"}</span>
                  </div>
                  <a className="model-card-url" href={config.base_url} target="_blank" rel="noreferrer">{config.base_url}</a>
                  {config.verification_error ? <p className="model-card-error">{config.verification_error}</p> : null}
                  {config.usability_error ? <p className="model-card-error">模型可用性：{config.usability_error}</p> : null}
                  {config.kind === "chat" && config.tool_probe_error ? <p className="model-card-error">工具能力：{config.tool_probe_error}</p> : null}
                  <small className="model-card-tested">{formatTestedAt(config.last_tested_at)}{config.usability_tested_at ? ` · ${formatUsabilityAt(config.usability_tested_at)}` : ""}{config.tool_tested_at ? " · 工具能力已探测" : ""}</small>
                </div>
                <div className="model-card-actions">
                  <button
                    className={`model-enable ${config.enabled ? "on" : ""}`}
                    type="button"
                    disabled={busy || enableDisabled}
                    title={config.enabled ? "点击停用" : enableHint(config.status, config.usability_status)}
                    onClick={() => toggle(config)}
                  >{busy ? "处理中…" : config.enabled ? "已启用" : "启用"}</button>
                  <button className="model-test-button" type="button" aria-label={`测试连接 ${config.name}`} title="测试连接（只请求 GET /models，不调用模型）" disabled={testing || busy} onClick={() => test(config)}>{testing ? <span className="model-spinner" /> : <TestIcon />}<span>{testing ? "测试中" : "测试"}</span></button>
                  <button className="model-test-button verify" type="button" aria-label={`验证模型 ${config.name}`} title="模型可用性测试（真实调用一次模型，会产生一次极小请求）" disabled={verifying || busy} onClick={() => verifyModel(config)}>{verifying ? <span className="model-spinner" /> : <TestIcon />}<span>{verifying ? "验证中" : "验证"}</span></button>
                  <button className="model-icon-button model-action-with-text" type="button" aria-label={`编辑 ${config.name}`} title="编辑" disabled={busy} onClick={() => setDialog({ kind: config.kind, editing: config })}><EditIcon /><span>编辑</span></button>
                  <button className="model-icon-button danger model-action-with-text" type="button" aria-label={`删除 ${config.name}`} title="删除" disabled={busy} onClick={() => setDeleteTarget(config)}><TrashIcon /><span>删除</span></button>
                </div>
              </article>;
            })}
          </div>}
      </section>

      {dialog ? <ModelConfigDialog
        key={`${dialog.kind}-${dialog.editing?.id || "new"}`}
        kind={dialog.kind}
        editing={dialog.editing}
        onClose={() => setDialog(null)}
        onSaved={savedMessage => { setDialog(null); setMessage(savedMessage); load().catch(() => undefined); }}
      /> : null}
      {deleteTarget ? <div className="model-dialog-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget && busyId !== deleteTarget.id) setDeleteTarget(null); }}>
        <div className="model-confirm" role="alertdialog" aria-modal="true" aria-labelledby="model-delete-title">
          <div className="eyebrow">DELETE CARD</div>
          <h2 id="model-delete-title">删除卡片</h2>
          <p>确定删除「{deleteTarget.name}」？{deleteTarget.enabled ? "删除后该类型将没有启用卡片。" : ""}</p>
          <div className="model-confirm-actions">
            <button className="pill" type="button" disabled={busyId === deleteTarget.id} onClick={() => setDeleteTarget(null)}>取消</button>
            <button className="pill model-confirm-delete" type="button" disabled={busyId === deleteTarget.id} onClick={() => remove(deleteTarget)}>{busyId === deleteTarget.id ? "删除中…" : "确认删除"}</button>
          </div>
        </div>
      </div> : null}
      {message || error ? <div className={`toast ${error ? "error" : "success"}`} role={error ? "alert" : "status"}>{error || message}</div> : null}
    </main>
  </>;
}
