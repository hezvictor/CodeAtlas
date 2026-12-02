/**
 * MessageList.tsx：用服务端渲染断言失败/停止/生成中的占位文案，
 * 以及用户消息与模式切换分隔线。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import MessageList from "./MessageList";
import type { ChatMessage } from "../../lib/chat/types";

Object.assign(globalThis, { React });

function render(messages: ChatMessage[], running = false): string {
  return renderToStaticMarkup(<MessageList messages={messages} running={running} steps={[]} onRetry={() => undefined} onRegenerate={() => undefined} />);
}

test("空会话展示快捷入口", () => {
  const html = render([]);
  assert.match(html, /从一个问题开始/);
  assert.match(html, /普通问答/);
});

test("失败且没有内容的历史消息给出失败提示，而不是「正在生成」", () => {
  const html = render([{ role: "assistant", content: "", status: "failed", mode: "normal" }]);
  assert.match(html, /生成失败/);
  assert.doesNotMatch(html, /正在生成/);
});

test("停止且没有内容的消息显示已停止", () => {
  const html = render([{ role: "assistant", content: "", status: "cancelled", mode: "normal" }]);
  assert.match(html, /已停止生成/);
});

test("生成中的空消息显示正在生成", () => {
  const html = render([{ role: "user", content: "问题" }, { role: "assistant", content: "", status: "generating", mode: "normal" }]);
  assert.match(html, /正在生成/);
  assert.match(html, /<p class="message-plain">问题<\/p>/);
});

test("消息模式变化时插入切换分隔线", () => {
  const html = render([
    { role: "user", content: "先分析", mode: "normal" },
    { role: "assistant", content: "分析内容", mode: "acm_analysis" },
  ]);
  assert.match(html, /已切换到ACM 分析/);
});
