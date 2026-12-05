"use client";

import { FormEvent, useEffect, useState } from "react";
import { createProblem, updateProblem } from "../../lib/oj/api";
import type { ProblemDetail, ProblemExample } from "../../lib/oj/types";
import MarkdownContent from "./MarkdownContent";

type FormState = {
  title: string;
  difficulty: string;
  tags: string;
  statement: string;
  input_description: string;
  output_description: string;
  examples: ProblemExample[];
  constraints: string;
  languages: string[];
  time_limit_ms: number;
  memory_limit_kb: number;
};

const DIFFICULTIES = ["入门", "简单", "中等", "困难"];
const LANGUAGES = [
  { id: "cpp17", label: "C++17" },
  { id: "python3", label: "Python 3" },
];

const EMPTY: FormState = {
  title: "",
  difficulty: "入门",
  tags: "",
  statement: "",
  input_description: "",
  output_description: "",
  examples: [{ input: "", output: "" }],
  constraints: "",
  languages: ["cpp17", "python3"],
  time_limit_ms: 1000,
  memory_limit_kb: 262144,
};

function toForm(problem: ProblemDetail | null): FormState {
  if (!problem) return { ...EMPTY, examples: [{ input: "", output: "" }], languages: [...EMPTY.languages] };
  return {
    title: problem.title,
    difficulty: problem.difficulty,
    tags: problem.tags.join(", "),
    statement: problem.statement,
    input_description: problem.input_description,
    output_description: problem.output_description,
    examples: problem.examples.length ? problem.examples : [{ input: "", output: "" }],
    constraints: problem.constraints,
    languages: problem.supported_languages,
    time_limit_ms: problem.time_limit_ms,
    memory_limit_kb: problem.memory_limit_kb,
  };
}

export default function ProblemEditor({
  problem,
  onSaved,
  onClose,
}: {
  problem: ProblemDetail | null;
  onSaved: (saved: ProblemDetail) => void;
  onClose: () => void;
}) {
  const [form, setForm] = useState<FormState>(() => toForm(problem));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(false);

  useEffect(() => {
    setForm(toForm(problem));
    setError("");
    setPreview(false);
  }, [problem]);

  function update<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function updateExample(index: number, key: "input" | "output", value: string) {
    setForm((current) => ({
      ...current,
      examples: current.examples.map((example, idx) => (idx === index ? { ...example, [key]: value } : example)),
    }));
  }

  function toggleLanguage(id: string) {
    setForm((current) => ({
      ...current,
      languages: current.languages.includes(id)
        ? current.languages.filter((item) => item !== id)
        : [...current.languages, id],
    }));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError("");
    const payload = {
      title: form.title,
      difficulty: form.difficulty,
      tags: form.tags.split(",").map((tag) => tag.trim()).filter(Boolean),
      statement: form.statement,
      input_description: form.input_description,
      output_description: form.output_description,
      examples: form.examples.filter((example) => example.input || example.output),
      constraints: form.constraints,
      supported_languages: form.languages,
      time_limit_ms: Number(form.time_limit_ms),
      memory_limit_kb: Number(form.memory_limit_kb),
    };
    try {
      const saved = problem ? await updateProblem(problem.id, payload) : await createProblem(payload);
      onSaved(saved);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="oj-drawer-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <aside className="oj-drawer" aria-label={problem ? "编辑题目" : "新建题目"}>
        <div className="oj-drawer-head">
          <div>
            <span className="oj-eyebrow">{problem ? "EDIT PROBLEM" : "NEW PROBLEM"}</span>
            <h2>{problem ? "编辑题目" : "新建题目"}</h2>
          </div>
          <button className="oj-icon-button" type="button" aria-label="关闭" onClick={onClose}>×</button>
        </div>
        <form className="oj-form" onSubmit={submit}>
          <label>标题<input value={form.title} onChange={(event) => update("title", event.target.value)} required /></label>
          <div className="oj-form-grid">
            <label>难度<select value={form.difficulty} onChange={(event) => update("difficulty", event.target.value)}>{DIFFICULTIES.map((item) => <option key={item}>{item}</option>)}</select></label>
            <label>标签<span className="oj-field-hint">逗号分隔</span><input value={form.tags} onChange={(event) => update("tags", event.target.value)} placeholder="输入输出, 数学" /></label>
          </div>
          <div className="oj-form-grid">
            <label>时间限制 (ms)<input type="number" min={100} max={60000} value={form.time_limit_ms} onChange={(event) => update("time_limit_ms", Number(event.target.value))} /></label>
            <label>内存限制 (KB)<input type="number" min={16384} max={524288} step={1024} value={form.memory_limit_kb} onChange={(event) => update("memory_limit_kb", Number(event.target.value))} /></label>
          </div>
          <div className="oj-form-label-row"><span>题目描述</span><button className="oj-link-button" type="button" onClick={() => setPreview((current) => !current)}>{preview ? "返回编辑" : "预览 Markdown"}</button></div>
          {preview ? <div className="oj-preview-box"><MarkdownContent content={form.statement || "*还没有内容*"} /></div> : <textarea aria-label="题目描述" rows={8} value={form.statement} onChange={(event) => update("statement", event.target.value)} required />}
          <label>输入格式<textarea rows={3} value={form.input_description} onChange={(event) => update("input_description", event.target.value)} required /></label>
          <label>输出格式<textarea rows={3} value={form.output_description} onChange={(event) => update("output_description", event.target.value)} required /></label>
          <div className="oj-example-editor">
            <div className="oj-form-label-row"><span>样例</span><button className="oj-link-button" type="button" onClick={() => update("examples", [...form.examples, { input: "", output: "" }])}>＋ 添加样例</button></div>
            {form.examples.map((example, index) => (
              <div className="oj-example-edit-row" key={index}>
                <label>输入<textarea rows={2} value={example.input} onChange={(event) => updateExample(index, "input", event.target.value)} /></label>
                <label>输出<textarea rows={2} value={example.output} onChange={(event) => updateExample(index, "output", event.target.value)} /></label>
                <button className="oj-icon-button oj-danger" type="button" aria-label="删除样例" onClick={() => update("examples", form.examples.filter((_, idx) => idx !== index))}>×</button>
              </div>
            ))}
          </div>
          <label>数据范围<textarea rows={3} value={form.constraints} onChange={(event) => update("constraints", event.target.value)} required /></label>
          <fieldset className="oj-fieldset">
            <legend>支持语言</legend>
            <div className="oj-checkbox-row">
              {LANGUAGES.map((language) => (
                <label key={language.id} className="oj-checkbox-label">
                  <input type="checkbox" checked={form.languages.includes(language.id)} onChange={() => toggleLanguage(language.id)} />
                  {language.label}
                </label>
              ))}
            </div>
          </fieldset>
          {error && <p className="oj-form-error">{error}</p>}
          <div className="oj-drawer-actions">
            <button className="oj-button" type="button" onClick={onClose}>取消</button>
            <button className="oj-button oj-button--primary" type="submit" disabled={saving}>{saving ? "保存中…" : "保存题目"}</button>
          </div>
        </form>
      </aside>
    </div>
  );
}
