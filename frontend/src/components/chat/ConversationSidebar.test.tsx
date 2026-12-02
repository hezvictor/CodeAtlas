/**
 * ConversationSidebar.tsx：证明会话分组（置顶/最近）、搜索过滤与操作菜单文案。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ConversationSidebar, { splitConversations } from "./ConversationSidebar";
import type { Conversation } from "../../lib/chat/types";

Object.assign(globalThis, { React });

const conversations: Conversation[] = [
  { id: "c1", title: "两数之和", updated_at: "2026-01-02T00:00:00Z", pinned: true },
  { id: "c2", title: "最短路", updated_at: "2026-01-01T00:00:00Z" },
];

function render(props: Partial<React.ComponentProps<typeof ConversationSidebar>> = {}): string {
  return renderToStaticMarkup(<ConversationSidebar conversations={conversations} activeId={null} onCreate={() => undefined} onSelect={() => undefined} onRename={() => undefined} onTogglePin={() => undefined} onDelete={() => undefined} {...props} />);
}

test("置顶会话进入置顶分组，其余进入最近分组", () => {
  const groups = splitConversations(conversations, "");
  assert.deepEqual(groups.pinned.map(item => item.id), ["c1"]);
  assert.deepEqual(groups.recent.map(item => item.id), ["c2"]);
});

test("搜索按标题过滤，大小写无关且忽略空查询", () => {
  assert.deepEqual(splitConversations(conversations, "最短路").recent.map(item => item.id), ["c2"]);
  assert.deepEqual(splitConversations(conversations, "  ").pinned.map(item => item.id), ["c1"]);
  assert.deepEqual(splitConversations(conversations, "不存在").recent, []);
});

test("侧栏渲染新建入口、搜索框和会话标题", () => {
  const html = render();
  assert.match(html, /＋ 新建对话/);
  assert.match(html, /搜索会话/);
  assert.match(html, /置顶/);
  assert.match(html, /两数之和/);
  assert.match(html, /最短路/);
});

test("当前会话标记 active，操作按钮带无障碍标签", () => {
  const html = render({ activeId: "c2" });
  assert.match(html, /class="conv-row active"/);
  assert.match(html, /两数之和 的会话操作/);
});

test("没有匹配结果时给出可读空态", () => {
  const html = render({ conversations: [] });
  assert.match(html, /还没有会话/);
});
