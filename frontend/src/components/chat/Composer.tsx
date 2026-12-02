"use client";

import { useEffect, useRef, useState } from "react";
import ModeSwitcher from "./ModeSwitcher";
import ProblemMentionMenu, { type MentionMenuHandle } from "./ProblemMentionMenu";
import { CHAT_MODE_LABELS, SOLUTION_LANGUAGE_LABELS, type ChatMode, type ProblemSummary, type SessionFile, type SolutionLanguage } from "../../lib/chat/types";
import { applyMention, composerSummary, detectMention, insertMentionTrigger, type MentionState } from "../../lib/chat/composer";

const ACCEPT = ".md,.markdown,.docx,.txt,.c,.cc,.cpp,.h,.hpp,.java,.py,.html,.htm";

export default function Composer({ value, onChange, onSubmit, running, waiting, sending, mode, onModeChange, language, onPickLanguage, problem, onProblemSelect, onClearProblem, files, uploading, onUpload, onRemoveFile, onStop, onResume, token, disabled = false }: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  running: boolean;
  waiting: boolean;
  sending: boolean;
  mode: ChatMode;
  onModeChange: (mode: ChatMode) => void;
  language: SolutionLanguage | null;
  onPickLanguage: () => void;
  problem: ProblemSummary | null;
  onProblemSelect: (problem: ProblemSummary) => void;
  onClearProblem: () => void;
  files: SessionFile[];
  uploading: boolean;
  onUpload: (file: File) => void;
  onRemoveFile: (id: string) => void;
  onStop: () => void;
  onResume: () => void;
  token: string;
  disabled?: boolean;
}) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<MentionMenuHandle>(null);
  const [mention, setMention] = useState<MentionState | null>(null);
  const summary = composerSummary({ problemTitle: problem?.title, languageLabel: language ? SOLUTION_LANGUAGE_LABELS[language] : undefined, fileCount: files.length });
  const blocked = running || waiting || disabled;

  useEffect(() => { if (!value) setMention(null); }, [value]);

  function change(next: string, caret: number) {
    onChange(next);
    setMention(detectMention(next, caret));
  }

  function selectProblem(selected: ProblemSummary) {
    const next = mention ? applyMention(value, mention) : value;
    onChange(next);
    onProblemSelect(selected);
    setMention(null);
    textareaRef.current?.focus();
  }

  function keyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (mention && menuRef.current?.handleKey(event.key)) {
      event.preventDefault();
      return;
    }
    if (event.key === "Escape") { setMention(null); return; }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!blocked && value.trim()) onSubmit();
    }
  }

  function insertAt() {
    const caret = textareaRef.current?.selectionStart ?? value.length;
    const inserted = insertMentionTrigger(value, caret);
    onChange(inserted.value);
    setMention(detectMention(inserted.value, inserted.caret));
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
      textareaRef.current?.setSelectionRange(inserted.caret, inserted.caret);
    });
  }

  return <form className="composer" onSubmit={event => { event.preventDefault(); if (!blocked && value.trim()) onSubmit(); }}>
    {(problem || language || files.length > 0) && <div className="composer-chips">
      {problem && <span className="composer-chip problem">@{problem.title}<button type="button" aria-label="移除题目引用" onClick={onClearProblem}>×</button></span>}
      {mode === "acm_solution" && <button type="button" className="composer-chip language" onClick={onPickLanguage}>{language ? SOLUTION_LANGUAGE_LABELS[language] : "选择语言"}<span aria-hidden="true">⌄</span></button>}
      {files.length > 0 && <details className="composer-files">
        <summary className="composer-chip files">{files.length} 个临时文件</summary>
        <ul>{files.map(file => <li key={file.id}><span>{file.original_filename || file.title || "临时文件"}</span><button type="button" aria-label={`移除 ${file.original_filename || "临时文件"}`} disabled={blocked} onClick={() => onRemoveFile(file.id)}>×</button></li>)}</ul>
      </details>}
    </div>}
    <div className="composer-input">
      <textarea ref={textareaRef} value={value} rows={1} disabled={blocked} placeholder={mode === "acm_solution" ? "描述题目或粘贴题意，输入 @ 引用题库题目" : "向 CodeAtlas 提问，输入 @ 引用题库题目"} onChange={event => change(event.target.value, event.target.selectionStart)} onKeyDown={keyDown} />
      {mention && <ProblemMentionMenu ref={menuRef} token={token} query={mention.query} onSelect={selectProblem} />}
    </div>
    <div className="composer-tools">
      <div className="composer-tools-left">
        <ModeSwitcher mode={mode} disabled={blocked} onChange={onModeChange} />
        <button type="button" className="composer-tool" onClick={insertAt} disabled={blocked}>@ 题目</button>
        <button type="button" className="composer-tool" disabled={blocked || uploading} onClick={() => fileRef.current?.click()}>{uploading ? "解析全文…" : "＋ 临时文件"}</button>
        <input ref={fileRef} hidden type="file" accept={ACCEPT} onChange={event => { const file = event.target.files?.[0]; event.target.value = ""; if (file) onUpload(file); }} />
        <span className="composer-summary">{summary || CHAT_MODE_LABELS[mode]}</span>
      </div>
      <div className="composer-tools-right">
        {waiting
          ? <><button type="button" className="composer-tool" onClick={onStop}>结束运行</button><button type="button" className="send" onClick={onResume}>恢复运行</button></>
          : running
            ? <button type="button" className="send stop" onClick={onStop}>停止</button>
            : <button type="submit" className="send" disabled={!value.trim() || sending}>发送 ↑</button>}
      </div>
    </div>
  </form>;
}
