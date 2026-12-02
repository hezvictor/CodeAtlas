/**
 * DocumentPreview.tsx：证明预览组件按扩展名分流（代码 / Markdown / 纯文本），
 * 并覆盖语言标签、行号、空文档占位与 Markdown 内的代码块。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import DocumentPreview, { codeLanguageForFilename, isCodeFilename, isMarkdownFilename } from "./DocumentPreview";

Object.assign(globalThis, { React });

function render(filename: string, text: string): string {
  return renderToStaticMarkup(<DocumentPreview filename={filename} text={text} />);
}

test("Markdown 扩展名识别不区分大小写与首尾空白", () => {
  assert.equal(isMarkdownFilename("notes.md"), true);
  assert.equal(isMarkdownFilename("NOTES.MD"), true);
  assert.equal(isMarkdownFilename("  readme.markdown  "), true);
  assert.equal(isMarkdownFilename("notes.txt"), false);
  assert.equal(isMarkdownFilename("md"), false);
  assert.equal(isMarkdownFilename(""), false);
});

test("代码扩展名映射到可读语言名，未知扩展名回落到 Code", () => {
  const expected: Record<string, string> = {
    "a.c": "C",
    "a.cc": "C++",
    "a.cpp": "C++",
    "a.h": "C/C++",
    "a.hpp": "C++",
    "a.java": "Java",
    "a.py": "Python",
  };
  for (const [filename, language] of Object.entries(expected)) {
    assert.equal(codeLanguageForFilename(filename), language, filename);
    assert.equal(isCodeFilename(filename), true, filename);
  }
  assert.equal(codeLanguageForFilename("a.txt"), "Code");
  assert.equal(isCodeFilename("a.txt"), false);
});

test("代码文件名同样不区分大小写并忽略首尾空白", () => {
  assert.equal(codeLanguageForFilename("  Main.JAVA "), "Java");
  assert.equal(isCodeFilename("Solution.CPP"), true);
});

test("Markdown 文档渲染标题、列表、表格与行内代码", () => {
  const html = render(
    "notes.md",
    "## 平成骑士\n\n- 第一部\n- 第二部\n\n| 年份 | 作品 |\n| --- | --- |\n| 2000 | 空我 |\n\n使用 `queue` 维护",
  );

  assert.match(html, /<div class="document-markdown-preview">/);
  assert.match(html, /<h2>平成骑士<\/h2>/);
  assert.match(html, /<ul>\s*<li>第一部<\/li>\s*<li>第二部<\/li>\s*<\/ul>/);
  assert.match(html, /<div class="document-markdown-table"><table>/);
  assert.match(html, /<td>空我<\/td>/);
  assert.match(html, /<code class="document-inline-code">queue<\/code>/);
});

test("Markdown 里的围栏代码按语言渲染成带工具栏的代码块", () => {
  const html = render("notes.md", '```python\nprint("hello")\n```');

  assert.match(html, /<span class="document-code-language">Python<\/span>/);
  assert.match(html, /复制代码/);
  assert.match(html, /print/);
});

test("没有语言标记的围栏代码被当成行内代码（渲染缺陷，见报告）", () => {
  const html = render("notes.md", "```\nplain fence\n```");
  assert.match(html, /<code class="document-inline-code">plain fence/);
  assert.doesNotMatch(html, /document-code-block/);
});

test("非 Markdown 文本落到纯文本 pre，保留换行", () => {
  const html = render("notes.txt", "line 1\nline 2");
  assert.equal(html, '<pre class="document-plain-preview">line 1\nline 2</pre>');
});

test("源码文件渲染出行号、语言标签与逐行高亮", () => {
  const html = render("segment-tree.cpp", "#include <bits/stdc++.h>\nint main() {\n  return 0;\n}");

  assert.match(html, /<span class="document-code-language">C\+\+<\/span>/);
  assert.match(html, /复制代码/);
  assert.match(html, /class="document-code-line-number"[^>]*>1<\/span>/);
  assert.match(html, /class="document-code-line-number"[^>]*>4<\/span>/);
  assert.match(html, /class="document-code-line-text"/);
  assert.match(html, /segment|include/);
});

test("Python 源码的语言标签统一显示为 Python", () => {
  const html = render("solution.py", "print(1)");
  assert.match(html, /<span class="document-code-language">Python<\/span>/);
});

test("空文档在三种预览模式下都给出解析未完成的占位", () => {
  assert.match(render("notes.md", ""), /文档尚未完成解析，稍后刷新。/);
  assert.match(render("notes.txt", ""), /文档尚未完成解析，稍后刷新。/);
  assert.match(render("main.cpp", ""), /文档尚未完成解析，稍后刷新。/);
});

test("Markdown 中的原始 HTML 被转义", () => {
  const html = render("notes.markdown", "<script>alert(1)</script>");
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});

test("Markdown 外部链接加 target=_blank 与 rel=noreferrer", () => {
  const html = render("notes.md", "[文档](https://example.com)");
  assert.match(html, /<a href="https:\/\/example.com" target="_blank" rel="noreferrer">文档<\/a>/);
});
