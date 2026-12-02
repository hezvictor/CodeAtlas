/**
 * Navbar.tsx：证明顶部导航的品牌、五个入口、未登录态的双按钮，
 * 以及在没有知识库摘要时不会渲染处理徽标。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import Navbar from "./Navbar";

Object.assign(globalThis, { React });

function render(): string {
  return renderToStaticMarkup(<Navbar />);
}

test("品牌区指向首页并展示 CodeAtlas", () => {
  const html = render();
  assert.match(html, /<a class="brand" href="\/"><i><\/i>CodeAtlas<\/a>/);
});

test("导航包含首页 / 聊天 / 题库 / 知识库 / 模型配置五个入口", () => {
  const html = render();
  const links = [
    ["首页", "/"],
    ["聊天", "/chat"],
    ["题库", "/problems"],
    ["知识库", "/knowledge"],
    ["模型配置", "/settings/models"],
  ];
  for (const [label, href] of links) {
    assert.match(html, new RegExp(`<a href="${href}">${label}</a>`), label);
  }
});

test("没有本地会话时展示登录与注册，而不是个人中心", () => {
  const html = render();
  assert.match(html, /<a class="pill" href="\/auth\/login">登录<\/a>/);
  assert.match(html, /<a class="pill fill" href="\/auth\/register">注册<\/a>/);
  assert.doesNotMatch(html, /个人中心/);
  assert.doesNotMatch(html, /退出登录/);
});

test("知识库摘要为空时不渲染处理中/待配置/失败/完成徽标", () => {
  const html = render();
  assert.doesNotMatch(html, /处理中 \d+/);
  assert.doesNotMatch(html, /待配置 \d+/);
  assert.doesNotMatch(html, /失败 \d+/);
  assert.doesNotMatch(html, /完成 \d+/);
});
