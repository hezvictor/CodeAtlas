"use client";

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { API } from "../../lib/auth";
import { apiFetch } from "../../lib/errors";
import type { ProblemSummary } from "../../lib/chat/types";

export type MentionMenuHandle = { handleKey: (key: string) => boolean };

/** Search the problem library for the `@` picker. */
export default forwardRef<MentionMenuHandle, { token: string; query: string; onSelect: (problem: ProblemSummary) => void }>(
  function ProblemMentionMenu({ token, query, onSelect }, ref) {
    const [items, setItems] = useState<ProblemSummary[]>([]);
    const [activeIndex, setActiveIndex] = useState(0);
    const [loaded, setLoaded] = useState(false);
    const activeRef = useRef<HTMLButtonElement>(null);
    useEffect(() => {
      if (!token) return;
      let cancelled = false;
      const params = new URLSearchParams({ page: "1", page_size: "8" });
      if (query) params.set("query", query);
      const timer = window.setTimeout(() => {
        apiFetch(`${API}/problems?${params}`, { headers: { Authorization: `Bearer ${token}` } })
          .then(response => response.json())
          .then((data: { items?: ProblemSummary[] }) => { if (!cancelled) { setItems(data.items || []); setLoaded(true); } })
          .catch(() => { if (!cancelled) { setItems([]); setLoaded(true); } });
      }, 120);
      return () => { cancelled = true; window.clearTimeout(timer); };
    }, [token, query]);
    useEffect(() => { setActiveIndex(0); }, [query, items.length]);
    useEffect(() => { activeRef.current?.scrollIntoView({ block: "nearest" }); }, [activeIndex]);
    useImperativeHandle(ref, () => ({
      handleKey(key: string) {
        if (!items.length) return false;
        if (key === "ArrowDown") { setActiveIndex(index => (index + 1) % items.length); return true; }
        if (key === "ArrowUp") { setActiveIndex(index => (index - 1 + items.length) % items.length); return true; }
        if (key === "Enter" || key === "Tab") { onSelect(items[activeIndex]); return true; }
        return false;
      },
    }), [activeIndex, items, onSelect]);
    if (!loaded) return <div className="mention-menu" role="listbox" aria-label="题目候选列表"><p className="mention-empty">正在搜索题库…</p></div>;
    if (!items.length) return <div className="mention-menu" role="listbox" aria-label="题目候选列表"><p className="mention-empty">没有找到匹配的题目</p></div>;
    return <div className="mention-menu" role="listbox" aria-label="题目候选列表">
      <p className="mention-hint">回车引用题目，Esc 关闭</p>
      {items.map((problem, index) => <button key={problem.id} type="button" role="option" aria-selected={index === activeIndex} className={index === activeIndex ? "active" : ""} ref={index === activeIndex ? activeRef : null} onMouseEnter={() => setActiveIndex(index)} onClick={() => onSelect(problem)}>
        <strong>{problem.title}</strong><small>{problem.difficulty} · {problem.tags.join("、") || "无标签"}</small>
      </button>)}
    </div>;
  },
);
