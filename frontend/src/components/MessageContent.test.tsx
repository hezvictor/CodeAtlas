/**
 * MessageContent.tsx：用 react-dom/server 渲染助手消息，证明 Markdown 结构、
 * 代码块工具栏、引用标记锚点、外链安全属性与原始 HTML 转义。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import MessageContent from "./MessageContent";

// 项目以 tsconfig 的 jsx: preserve + tsx 运行测试，JSX 走 classic 运行时，
// 对没有默认导入 React 的组件需要把 React 放到全局。
Object.assign(globalThis, { React });

function render(content: string): string {
  return renderToStaticMarkup(<MessageContent content={content} />);
}

test("渲染标题、有序列表、表格与强调等 Markdown 结构", () => {
  const html = render("## 算法\n\n1. 读取输入\n2. 输出结果\n\n| 名称 | 复杂度 |\n| --- | --- |\n| 二分 | O(log n) |\n\n**重点**与~~删除线~~");

  assert.match(html, /<h2>算法<\/h2>/);
  assert.match(html, /<ol>\s*<li>读取输入<\/li>\s*<li>输出结果<\/li>\s*<\/ol>/);
  assert.match(html, /<div class="message-table-wrap"><table>/);
  assert.match(html, /<th>名称<\/th>/);
  assert.match(html, /<td>O\(log n\)<\/td>/);
  assert.match(html, /<strong>重点<\/strong>/);
  assert.match(html, /<del>删除线<\/del>/);
});

test("带语言标记的围栏代码渲染成代码块，并提供复制按钮与语言标签", () => {
  const html = render("```cpp\nint main() { return 0; }\n```");

  assert.match(html, /<div class="message-code-block">/);
  assert.match(html, /<span>cpp<\/span>/);
  assert.match(html, /复制代码/);
  assert.match(html, /<pre><code class="language-cpp">int main\(\) \{ return 0; \}/);
});

test("行内代码渲染为 message-inline-code，不与代码块混淆", () => {
  const html = render("使用 `std::sort` 排序");
  assert.match(html, /<p>使用 <code class="message-inline-code">std::sort<\/code> 排序<\/p>/);
});

test("没有语言标记的围栏代码仍渲染为代码块", () => {
  const html = render("```\nplain fence\n```");
  assert.match(html, /message-code-block/);
  assert.match(html, /plain fence/);
  assert.match(html, /<span>text<\/span>/, "缺少 language 时回落到 text");
});

test("引用标记被替换为可点击的编号锚点", () => {
  const html = render("结论见 [cite:chunk-123]，补充见 [cite:chunk-456]。");

  assert.match(html, /<a href="#cite-chunk-123" class="message-citation">1<\/a>/);
  assert.match(html, /<a href="#cite-chunk-456" class="message-citation">2<\/a>/);
  assert.doesNotMatch(html, /\[cite:/);
});

test("外部链接加 target=_blank 与 rel=noreferrer，内部锚点不加", () => {
  const html = render("[参考](https://example.com/doc) 与 [锚点](#cite-chunk-456)");

  assert.match(html, /<a href="https:\/\/example.com\/doc" target="_blank" rel="noreferrer">参考<\/a>/);
  assert.match(html, /<a href="#cite-chunk-456" class="message-citation">锚点<\/a>/);
});

test("响应里的原始 HTML 被转义，不会执行脚本", () => {
  const html = render("<script>alert('xss')</script>");

  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});

test("空回答只渲染空容器，不产生多余节点", () => {
  assert.equal(render(""), '<div class="message-markdown"></div>');
});

test("react-markdown 的内部 node 属性不会泄漏到 DOM", () => {
  const html = render("## 标题\n\n段落");
  assert.doesNotMatch(html, /\[object Object\]/);
  assert.doesNotMatch(html, /node=/);
});
