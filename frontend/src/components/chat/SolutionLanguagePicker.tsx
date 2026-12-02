"use client";

import { SOLUTION_LANGUAGE_LABELS, type SolutionLanguage } from "../../lib/chat/types";

const LANGUAGES: { value: SolutionLanguage; detail: string }[] = [
  { value: "cpp", detail: "适合大多数竞赛题" },
  { value: "java", detail: "标准 Main 类入口" },
  { value: "python", detail: "简洁的竞赛输入输出" },
];

export default function SolutionLanguagePicker({ current, onSelect, onClose }: { current?: SolutionLanguage | null; onSelect: (language: SolutionLanguage) => void; onClose: () => void }) {
  return <div className="dialog-backdrop" role="presentation" onMouseDown={onClose}>
    <section className="solution-dialog" role="dialog" aria-modal="true" aria-labelledby="solution-language-title" onMouseDown={event => event.stopPropagation()}>
      <header className="solution-dialog-head">
        <div><span className="eyebrow">ACM SOLUTION</span><h2 id="solution-language-title">选择解题语言</h2></div>
        <button type="button" className="dialog-close" onClick={onClose} aria-label="关闭语言选择">×</button>
      </header>
      <p className="muted">之后生成的代码会使用这门语言，并按「代码」桶里的写法习惯来组织。</p>
      <div className="solution-options">
        {LANGUAGES.map(language => <button key={language.value} type="button" aria-pressed={language.value === current} className={language.value === current ? "selected" : ""} onClick={() => onSelect(language.value)}>
          <strong>{SOLUTION_LANGUAGE_LABELS[language.value]}</strong><small>{language.detail}</small>
        </button>)}
      </div>
    </section>
  </div>;
}
