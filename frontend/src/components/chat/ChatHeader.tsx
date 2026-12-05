"use client";

import { useState } from "react";
import { CHAT_MODE_LABELS, type ChatMode } from "../../lib/chat/types";

export default function ChatHeader({ title, mode, modelName, toolLabel, running, sourcesOpen, onRename, onToggleSessions, onToggleSources }: {
  title: string;
  mode: ChatMode;
  modelName?: string;
  toolLabel?: string;
  running: boolean;
  sourcesOpen: boolean;
  onRename: (title: string) => void;
  onToggleSessions: () => void;
  onToggleSources: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title);

  function submit() {
    const next = draft.trim();
    if (next && next !== title) onRename(next);
    setEditing(false);
  }

  return <header className="chat-header">
    <button type="button" className="chat-icon-button sessions-toggle" aria-label="打开会话列表" onClick={onToggleSessions}>☰</button>
    <div className="chat-title-block">
      {editing
        ? <form onSubmit={event => { event.preventDefault(); submit(); }}><input className="chat-title-input" autoFocus aria-label="会话标题" value={draft} maxLength={200} onChange={event => setDraft(event.target.value)} onBlur={submit} onKeyDown={event => { if (event.key === "Escape") setEditing(false); }} /></form>
        : <button type="button" className="chat-title" title="点击重命名" onClick={() => { setDraft(title); setEditing(true); }}>{title}</button>}
      <p className="chat-meta">{CHAT_MODE_LABELS[mode]}{modelName ? ` · ${modelName}` : ""}{toolLabel ? ` · ${toolLabel}` : ""}{running ? " · 生成中" : ""}</p>
    </div>
    <button type="button" className={`chat-icon-button sources-toggle ${sourcesOpen ? "active" : ""}`} aria-expanded={sourcesOpen} onClick={onToggleSources}>本会话文件</button>
  </header>;
}
