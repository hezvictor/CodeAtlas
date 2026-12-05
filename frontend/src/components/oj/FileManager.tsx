"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { deleteFile, downloadFile, downloadTestdataZip, getFiles, getJudgeConfig, importZip, readTextFile, renameFile, saveJudgeConfig, uploadFiles, writeTextFile } from "../../lib/oj/api";
import { formatBytes, formatDate } from "../../lib/oj/format";
import type { ProblemFile } from "../../lib/oj/types";

type Kind = "testdata" | "additional";
type Modal =
  | { type: "create"; kind: Kind }
  | { type: "rename"; kind: Kind; filename: string }
  | { type: "preview"; kind: Kind; filename: string; content: string }
  | { type: "config"; yaml: string; warnings: string[] };

export default function FileManager({ problemId }: { problemId: string }) {
  const [files, setFiles] = useState<ProblemFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [modal, setModal] = useState<Modal | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [formName, setFormName] = useState("");
  const [formContent, setFormContent] = useState("");
  const [configText, setConfigText] = useState("");
  const testdataInput = useRef<HTMLInputElement>(null);
  const additionalInput = useRef<HTMLInputElement>(null);
  const zipInput = useRef<HTMLInputElement>(null);
  const configAutoOpened = useRef(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await getFiles(problemId);
      setFiles(result.items);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "文件加载失败");
    } finally {
      setLoading(false);
    }
  }, [problemId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const testdata = files.filter((file) => file.kind === "testdata");
  const additional = files.filter((file) => file.kind === "additional");

  function flash(message: string) {
    setNotice(message);
    window.setTimeout(() => setNotice(""), 3000);
  }

  async function doUpload(kind: Kind, list: FileList | null) {
    if (!list?.length) return;
    setBusy(true);
    try {
      const result = await uploadFiles(problemId, Array.from(list), kind);
      flash(`已上传 ${result.uploaded.length} 个文件${result.skipped.length ? `，跳过 ${result.skipped.length} 个` : ""}${result.errors.length ? `，失败 ${result.errors.length} 个` : ""}`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "上传失败");
    } finally {
      setBusy(false);
      if (testdataInput.current) testdataInput.current.value = "";
      if (additionalInput.current) additionalInput.current.value = "";
    }
  }

  async function handleRename() {
    if (!modal || modal.type !== "rename" || !formName.trim()) return;
    setBusy(true);
    try {
      await renameFile(problemId, modal.filename, formName.trim(), modal.kind);
      setModal(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重命名失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreate() {
    if (!modal || modal.type !== "create" || !formName.trim()) return;
    setBusy(true);
    try {
      await writeTextFile(problemId, formName.trim(), formContent, modal.kind);
      setModal(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "创建失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(kind: Kind, filename: string) {
    if (!window.confirm(`确定删除 ${filename} 吗？`)) return;
    setBusy(true);
    try {
      await deleteFile(problemId, filename, kind);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteSelected() {
    if (!selected.size || !window.confirm(`确定删除选中的 ${selected.size} 个文件吗？`)) return;
    setBusy(true);
    try {
      for (const key of selected) {
        const [kind, ...rest] = key.split(":");
        const filename = rest.join(":");
        await deleteFile(problemId, filename, kind as Kind);
      }
      setSelected(new Set());
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "批量删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function openConfig() {
    setBusy(true);
    try {
      const config = await getJudgeConfig(problemId);
      setConfigText(config.yaml);
      setModal({ type: "config", yaml: config.yaml, warnings: config.warnings });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "配置加载失败");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (new URLSearchParams(window.location.search).get("config") !== "1") return;
    if (configAutoOpened.current) return;
    configAutoOpened.current = true;
    void openConfig();
    // The query string is only read once on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [problemId]);

  async function saveConfig() {
    setBusy(true);
    try {
      const result = await saveJudgeConfig(problemId, configText);
      setModal({ type: "config", yaml: result.yaml, warnings: result.warnings });
      flash(result.warnings.length ? result.warnings.join("；") : "配置已保存");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "配置保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function preview(kind: Kind, filename: string) {
    setBusy(true);
    try {
      const content = await readTextFile(problemId, filename, kind);
      setModal({ type: "preview", kind, filename, content });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "预览失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleZip(list: FileList | null) {
    if (!list?.length) return;
    setBusy(true);
    try {
      const result = await importZip(problemId, list[0], "testdata");
      flash(`导入 ${result.imported.length} 个，跳过 ${result.skipped.length} 个${result.errors.length ? `，错误：${result.errors.slice(0, 2).join("；")}` : ""}`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "zip 导入失败");
    } finally {
      setBusy(false);
      if (zipInput.current) zipInput.current.value = "";
    }
  }

  function toggle(kind: Kind, filename: string) {
    const key = `${kind}:${filename}`;
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });
  }

  function renderCard(kind: Kind, items: ProblemFile[], title: string) {
    return (
      <section className="oj-card oj-file-card" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); void doUpload(kind, event.dataTransfer.files); }}>
        <div className="oj-card-head">
          <h2>{title}</h2>
          <div className="oj-toolbar">
            {kind === "testdata" && <button className="oj-button oj-button--small" type="button" onClick={openConfig}>配置</button>}
            <button className="oj-button oj-button--small" type="button" onClick={() => { setFormName(""); setFormContent(""); setModal({ type: "create", kind }); }}>创建</button>
            <button className="oj-button oj-button--small" type="button" onClick={() => (kind === "testdata" ? testdataInput : additionalInput).current?.click()}>上传</button>
            {kind === "testdata" && <button className="oj-button oj-button--small" type="button" onClick={() => zipInput.current?.click()}>导入 zip</button>}
            {kind === "testdata" && <button className="oj-button oj-button--small" type="button" onClick={() => void downloadTestdataZip(problemId).catch((reason) => setError(reason instanceof Error ? reason.message : "下载失败"))}>下载 zip</button>}
          </div>
        </div>
        <div className="oj-file-table-wrap">
          <table className="oj-table oj-file-table">
            <thead><tr><th className="oj-checkbox-col" /><th>文件名</th><th>大小</th><th>更新时间</th><th className="oj-actions-col">操作</th></tr></thead>
            <tbody>
              {items.map((file) => (
                <tr key={`${file.kind}:${file.name}`}>
                  <td><input type="checkbox" checked={selected.has(`${file.kind}:${file.name}`)} onChange={() => toggle(file.kind as Kind, file.name)} aria-label={`选择 ${file.name}`} /></td>
                  <td>
                    <button className="oj-file-name" type="button" onClick={() => file.name === "config.yaml" ? void openConfig() : void preview(kind, file.name)}>
                      {file.name}
                    </button>
                    {file.synthetic && <span className="oj-mini-tag">配置</span>}
                  </td>
                  <td className="oj-mono">{formatBytes(file.size_bytes)}</td>
                  <td className="oj-muted oj-nowrap">{formatDate(file.updated_at)}</td>
                  <td>
                    <div className="oj-row-actions">
                      <button className="oj-link-button" type="button" onClick={() => file.name === "config.yaml" ? void openConfig() : void preview(kind, file.name)}>查看</button>
                      {!file.synthetic && <button className="oj-link-button" type="button" onClick={() => void downloadFile(problemId, file.name, kind).catch((reason) => setError(reason instanceof Error ? reason.message : "下载失败"))}>下载</button>}
                      {!file.synthetic && <button className="oj-link-button" type="button" onClick={() => { setFormName(file.name); setModal({ type: "rename", kind, filename: file.name }); }}>重命名</button>}
                      <button className="oj-link-button oj-danger" type="button" onClick={() => void handleDelete(kind, file.name)}>删除</button>
                    </div>
                  </td>
                </tr>
              ))}
              {!items.length && <tr><td colSpan={5} className="oj-empty-cell">还没有文件，拖拽或点击「上传」。</td></tr>}
            </tbody>
          </table>
        </div>
        <div className="oj-file-footer">
          <span className="oj-muted">{items.length} 个文件</span>
          <div className="oj-toolbar">
            <button className="oj-button oj-button--small" type="button" disabled={!selected.size} onClick={() => void handleDeleteSelected()}>移除选中</button>
          </div>
        </div>
      </section>
    );
  }

  return (
    <div className="oj-files-page">
      {notice && <div className="oj-notice">{notice}</div>}
      {error && <div className="oj-error">{error}<button type="button" onClick={() => setError("")}>×</button></div>}
      <input ref={testdataInput} type="file" multiple hidden onChange={(event) => void doUpload("testdata", event.target.files)} />
      <input ref={additionalInput} type="file" multiple hidden onChange={(event) => void doUpload("additional", event.target.files)} />
      <input ref={zipInput} type="file" accept=".zip" hidden onChange={(event) => void handleZip(event.target.files)} />
      <div className="oj-file-grid">
        {renderCard("testdata", testdata, "测试数据")}
        {renderCard("additional", additional, "文件")}
      </div>
      {loading && <div className="oj-muted">正在加载文件…</div>}
      {busy && <div className="oj-busy">处理中…</div>}

      {modal && (
        <div className="oj-modal-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && setModal(null)}>
          <div className="oj-modal">
            <div className="oj-modal-head">
              <h2>{modal.type === "config" ? "评测设置 config.yaml" : modal.type === "preview" ? modal.filename : modal.type === "rename" ? "重命名文件" : "创建文件"}</h2>
              <button className="oj-icon-button" type="button" onClick={() => setModal(null)}>×</button>
            </div>
            {(modal.type === "create" || modal.type === "rename") && (
              <label className="oj-form-label">文件名<input value={formName} onChange={(event) => setFormName(event.target.value)} placeholder={modal.type === "create" ? "1.in" : "新文件名"} /></label>
            )}
            {modal.type === "create" && (
              <label className="oj-form-label">内容<textarea rows={10} value={formContent} onChange={(event) => setFormContent(event.target.value)} spellCheck={false} /></label>
            )}
            {modal.type === "preview" && <pre className="oj-preview">{modal.content || "（空文件）"}</pre>}
            {modal.type === "config" && (
              <>
                <p className="oj-muted">支持 Hydro 常用字段：type/time/memory/filename/checker_type/cases/subtasks/langs。</p>
                <textarea className="oj-config-textarea" rows={18} value={configText} onChange={(event) => setConfigText(event.target.value)} spellCheck={false} />
                {modal.warnings.length > 0 && <div className="oj-warning">{modal.warnings.join("；")}</div>}
              </>
            )}
            <div className="oj-modal-actions">
              <button className="oj-button" type="button" onClick={() => setModal(null)}>关闭</button>
              {modal.type === "create" && <button className="oj-button oj-button--primary" type="button" disabled={busy} onClick={() => void handleCreate()}>创建</button>}
              {modal.type === "rename" && <button className="oj-button oj-button--primary" type="button" disabled={busy} onClick={() => void handleRename()}>保存</button>}
              {modal.type === "config" && <button className="oj-button oj-button--primary" type="button" disabled={busy} onClick={() => void saveConfig()}>保存并校验</button>}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
