/**
 * ConversationMenu.tsx：证明会话操作菜单的动作集合与置顶文案随 pinned 变化，
 * 并且始终不暴露「分享」这类不存在的入口。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ConversationMenu, { conversationMenuActions } from "./ConversationMenu";

Object.assign(globalThis, { React });

function render(pinned?: boolean): string {
  return renderToStaticMarkup(
    <ConversationMenu
      pinned={pinned}
      onRename={() => undefined}
      onTogglePin={() => undefined}
      onMultiSelect={() => undefined}
      onDelete={() => undefined}
      onClose={() => undefined}
    />,
  );
}

test("未置顶会话的菜单动作是重命名 / 置顶 / 多选 / 删除", () => {
  assert.deepEqual(conversationMenuActions(false), ["重命名", "置顶", "多选", "删除"]);
});

test("已置顶会话的置顶动作变为取消置顶", () => {
  assert.deepEqual(conversationMenuActions(true), ["重命名", "取消置顶", "多选", "删除"]);
});

test("菜单渲染出四个 menuitem，删除项带 danger 样式", () => {
  const html = render(false);
  assert.match(html, /class="conversation-menu" role="menu"/);
  assert.equal(html.match(/role="menuitem"/g)?.length, 4);
  assert.match(html, /✎ 重命名/);
  assert.match(html, /⌃ 置顶/);
  assert.match(html, /☷ 多选/);
  assert.match(html, /<button role="menuitem" class="danger">♲ 删除<\/button>/);
});

test("已置顶时显示取消置顶而不是置顶", () => {
  const html = render(true);
  assert.match(html, /⌃ 取消置顶/);
  assert.doesNotMatch(html, /⌃ 置顶/);
});

test("菜单不包含分享入口", () => {
  assert.doesNotMatch(render(false), /分享/);
  assert.doesNotMatch(JSON.stringify(conversationMenuActions(true)), /分享/);
});
