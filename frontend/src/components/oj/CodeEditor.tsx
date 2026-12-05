"use client";

import dynamic from "next/dynamic";
import { useState } from "react";

const MonacoEditor = dynamic(
  async () => (await import("@monaco-editor/react")).default,
  {
    ssr: false,
    loading: () => <div className="oj-editor-loading">正在加载编辑器…</div>,
  },
);

const MONACO_LANGUAGE: Record<string, string> = {
  cpp17: "cpp",
  python3: "python",
};

export default function CodeEditor({
  value,
  language,
  onChange,
  height = "100%",
}: {
  value: string;
  language: string;
  onChange: (value: string) => void;
  height?: string;
}) {
  const [plain, setPlain] = useState(false);
  return (
    <div className="oj-code-editor">
      <div className="oj-editor-toolbar">
        <span>{language === "cpp17" ? "C++17" : "Python 3"}</span>
        <button className="oj-link-button" type="button" onClick={() => setPlain((current) => !current)}>
          {plain ? "使用 Monaco" : "纯文本编辑"}
        </button>
      </div>
      {plain ? (
        <textarea
          className="oj-code-textarea"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          spellCheck={false}
        />
      ) : (
        <div style={{ height }}>
          <MonacoEditor
            height={height}
            language={MONACO_LANGUAGE[language] || "cpp"}
            theme="vs"
            value={value}
            onChange={(next) => onChange(next ?? "")}
            options={{
              minimap: { enabled: false },
              fontSize: 13,
              lineHeight: 21,
              scrollBeyondLastLine: false,
              automaticLayout: true,
              tabSize: 4,
              renderWhitespace: "selection",
              padding: { top: 12 },
            }}
          />
        </div>
      )}
    </div>
  );
}
