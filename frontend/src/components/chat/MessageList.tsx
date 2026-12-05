"use client";

import { useState } from "react";
import MessageContent from "../MessageContent";
import ChatRunProgress from "../ChatRunProgress";
import ToolSummaryCard from "./ToolSummaryCard";
import type { AgentStep } from "../../lib/agent-events";
import { CHAT_MODE_LABELS, type ChatMessage, type SolutionLanguage } from "../../lib/chat/types";

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return <button type="button" className="message-action" onClick={() => { navigator.clipboard?.writeText(text); setDone(true); window.setTimeout(() => setDone(false), 1200); }}>{done ? "已复制" : "复制"}</button>;
}

const QUICK_STARTS = [
  { title: "普通问答", detail: "解释一个概念或算法", prompt: "帮我解释一下这个算法的核心思想：" },
  { title: "分析这道题", detail: "先引用题目，再让我拆解", prompt: "帮我分析这道题的思路，不要直接给代码。" },
  { title: "帮我写代码", detail: "切到 ACM 解题模式", prompt: "按我的代码风格，写一个完整的解题程序。" },
];

export default function MessageList({ messages, running, steps, onRetry, onRegenerate, onQuickStart, onToolAction }: {
  messages: ChatMessage[];
  running: boolean;
  steps: AgentStep[];
  onRetry: (message: ChatMessage, edited?: string) => void;
  onRegenerate: (message: ChatMessage) => void;
  onQuickStart?: (prompt: string) => void;
  onToolAction?: (actionId: string, confirm: boolean) => void;
}) {
  if (!messages.length) {
    return <div className="chat-empty">
      <p className="eyebrow">CODEATLAS / READY</p>
      <h2>从一个问题开始</h2>
      <p className="muted">描述题意、贴一段代码，或者告诉我你卡在哪里。资料、临时文件和题库题目都可以一起带进来。</p>
      <div className="quick-starts">
        {QUICK_STARTS.map(item => <button key={item.title} type="button" onClick={() => onQuickStart?.(item.prompt)}>
          <strong>{item.title}</strong><small>{item.detail}</small>
        </button>)}
      </div>
    </div>;
  }

  return <div className="message-list" role="log" aria-live="polite">
    {messages.map((message, index) => {
      const previous = messages[index - 1];
      const changed = index > 0 && message.mode !== previous?.mode;
      const lastAssistant = message.role === "assistant" && index === messages.length - 1;
      const language = message.solution_language ? ` · ${languageLabel(message.solution_language)}` : "";
      return <div key={message.id || `${message.role}-${index}`}>
        {changed && <div className="mode-divider"><span>已切换到{CHAT_MODE_LABELS[message.mode || "normal"]}</span></div>}
        <article className={`message ${message.role}`}>
          <header className="message-head">
            <span className="message-author">{message.role === "user" ? "你" : "CODEATLAS"}</span>
            {message.role === "assistant" && <span className="message-tag">{CHAT_MODE_LABELS[message.mode || "normal"]}{language}</span>}
            {message.status === "generating" && <span className="message-tag">正在生成…</span>}
            {message.status === "failed" && <span className="message-tag failed">生成失败</span>}
            {message.status === "cancelled" && <span className="message-tag">已停止</span>}
          </header>
          {lastAssistant && <ChatRunProgress steps={steps} />}
          {message.role === "user"
            ? <p className="message-plain">{message.content}</p>
            : message.content
              ? <MessageContent content={message.content} />
              : message.status === "failed"
                ? <p className="message-plain muted">生成失败，请检查模型连接后重试。</p>
                : message.status === "cancelled"
                  ? <p className="message-plain muted">已停止生成。</p>
                  : <p className="message-plain muted">正在生成…</p>}
          {message.role === "assistant" && <ToolSummaryCard summary={message.tool_summary} onToolAction={onToolAction} />}
          <footer className="message-actions">
            <CopyButton text={message.content} />
            {message.id && !running && message.role === "user" && <button type="button" className="message-action" onClick={() => {
              const edited = window.prompt("修改消息并重新生成；此消息之后的对话会被清除", message.content);
              if (edited?.trim()) onRetry(message, edited.trim());
            }}>编辑并重试</button>}
            {message.id && !running && lastAssistant && <button type="button" className="message-action" onClick={() => onRegenerate(message)}>重新生成</button>}
          </footer>
        </article>
      </div>;
    })}
  </div>;
}

function languageLabel(language: SolutionLanguage): string {
  return language === "cpp" ? "C++" : language === "java" ? "Java" : "Python";
}
