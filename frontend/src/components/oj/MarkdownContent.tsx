"use client";

import { useState, type HTMLAttributes } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

function CodeBlock({ className, children, node: _node, ...props }: HTMLAttributes<HTMLElement> & { node?: unknown }) {
  void _node;
  const [copied, setCopied] = useState(false);
  const language = className?.match(/language-([\w+#-]+)/)?.[1] || "text";
  const code = String(children).replace(/\n$/, "");
  const isBlock = Boolean(className) || String(children).includes("\n");

  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      setCopied(false);
    }
  }

  if (!isBlock) return <code className="oj-inline-code" {...props}>{children}</code>;
  return (
    <div className="oj-code-block">
      <div className="oj-code-toolbar"><span>{language}</span><button type="button" onClick={copy}>{copied ? "已复制" : "复制"}</button></div>
      <pre><code className={className} {...props}>{children}</code></pre>
    </div>
  );
}

const components: Components = {
  pre: ({ children }) => <>{children}</>,
  code: CodeBlock,
  a: ({ children, href }) => <a href={href} target="_blank" rel="noreferrer">{children}</a>,
  table: ({ children }) => <div className="oj-table-wrap"><table>{children}</table></div>,
};

export default function MarkdownContent({ content }: { content: string }) {
  return (
    <div className="oj-markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, errorColor: "#c0392b" }]]}
        components={components}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
