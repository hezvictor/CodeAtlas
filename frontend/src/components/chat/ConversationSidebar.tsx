"use client";

import { useMemo, useState } from "react";
import type { Conversation } from "../../lib/chat/types";

export function splitConversations(conversations: Conversation[], query: string): { pinned: Conversation[]; recent: Conversation[] } {
  const needle = query.trim().toLowerCase();
  const filtered = needle ? conversations.filter(item => item.title.toLowerCase().includes(needle)) : conversations;
  return {
    pinned: filtered.filter(item => item.pinned),
    recent: filtered.filter(item => !item.pinned),
  };
}

type Props = {
  conversations: Conversation[];
  activeId: string | null;
  onSelect: (conversation: Conversation) => void;
  onCreate: () => void;
  onRename: (conversation: Conversation, title: string) => void;
  onTogglePin: (conversation: Conversation) => void;
  onDelete: (conversation: Conversation) => void;
};

export default function ConversationSidebar({ conversations, activeId, onSelect, onCreate, onRename, onTogglePin, onDelete }: Props) {
  const [query, setQuery] = useState("");
  const [menuId, setMenuId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const groups = useMemo(() => splitConversations(conversations, query), [conversations, query]);

  function beginRename(conversation: Conversation) {
    setMenuId(null);
    setEditingId(conversation.id);
    setDraftTitle(conversation.title);
  }

  function submitRename(conversation: Conversation) {
    const title = draftTitle.trim();
    if (title && title !== conversation.title) onRename(conversation, title);
    setEditingId(null);
  }

  const row = (conversation: Conversation) => <li key={conversation.id} className={`conv-row ${activeId === conversation.id ? "active" : ""}`}>
    {editingId === conversation.id
      ? <form className="conv-rename" onSubmit={event => { event.preventDefault(); submitRename(conversation); }}>
          <input autoFocus aria-label="会话名称" value={draftTitle} maxLength={200} onChange={event => setDraftTitle(event.target.value)} onBlur={() => submitRename(conversation)} onKeyDown={event => { if (event.key === "Escape") setEditingId(null); }} />
        </form>
      : <button type="button" className="conv-title" onClick={() => onSelect(conversation)} title={conversation.title}>
          {conversation.pinned && <span className="conv-pin" aria-label="已置顶">⌃</span>}
          <span>{conversation.title}</span>
        </button>}
    <button type="button" className="conv-more" aria-label={`${conversation.title} 的会话操作`} aria-expanded={menuId === conversation.id} onClick={() => setMenuId(menuId === conversation.id ? null : conversation.id)}>⋯</button>
    {menuId === conversation.id && <div className="conv-menu" role="menu">
      <button type="button" role="menuitem" onClick={() => beginRename(conversation)}>重命名</button>
      <button type="button" role="menuitem" onClick={() => { onTogglePin(conversation); setMenuId(null); }}>{conversation.pinned ? "取消置顶" : "置顶"}</button>
      <button type="button" role="menuitem" className="danger" onClick={() => { setMenuId(null); onDelete(conversation); }}>删除</button>
    </div>}
  </li>;

  return <aside className="conv-sidebar" aria-label="会话列表">
    <button type="button" className="new-conversation" onClick={onCreate}>＋ 新建对话</button>
    <label className="conv-search"><span className="sr-only">搜索会话</span><input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索会话" /></label>
    <div className="conv-scroll">
      {groups.pinned.length > 0 && <section><h2 className="conv-group-title">置顶</h2><ul>{groups.pinned.map(row)}</ul></section>}
      <section><h2 className="conv-group-title">{groups.pinned.length ? "最近" : "全部会话"}</h2>
        {groups.recent.length === 0 ? <p className="conv-empty">{query ? "没有匹配的会话" : "还没有会话，直接提问即可创建。"}</p> : <ul>{groups.recent.map(row)}</ul>}
      </section>
    </div>
  </aside>;
}
