/**
 * TemporaryFilePicker.tsx：证明临时文件选择器的上传入口、接收格式、
 * 已选文件列表与移除按钮，以及 disabled 状态下的全部禁用。
 */
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import TemporaryFilePicker from "./TemporaryFilePicker";
import type { SessionFile } from "./CitationPanel";

Object.assign(globalThis, { React });

function render(items: SessionFile[], disabled = false): string {
  return renderToStaticMarkup(
    <TemporaryFilePicker
      conversationId="conv-1"
      ensureConversation={async () => "conv-1"}
      token="token"
      items={items}
      onItems={() => undefined}
      disabled={disabled}
    />,
  );
}

test("空列表只显示上传按钮与隐藏的文件输入", () => {
  const html = render([]);

  assert.match(html, /<button type="button">＋ 临时文件<\/button>/);
  assert.match(html, /<input hidden="" type="file"/);
  assert.doesNotMatch(html, /<details>/);
});

test("文件输入限制为文档与代码格式，避免上传任意二进制", () => {
  const html = render([]);
  assert.match(
    html,
    /accept="\.md,\.markdown,\.docx,\.txt,\.c,\.cc,\.cpp,\.h,\.hpp,\.java,\.py,\.html,\.htm"/,
  );
});

test("已选文件折叠展示数量、文件名与逐个移除入口", () => {
  const html = render([
    { id: "f1", original_filename: "题解.md" },
    { id: "f2", original_filename: "补充材料.txt" },
  ]);

  assert.match(html, /<summary>2 个会话文件<\/summary>/);
  assert.match(html, /<div>题解\.md<button/);
  assert.match(html, /aria-label="移除题解\.md"/);
  assert.match(html, /<div>补充材料\.txt<button/);
  assert.match(html, /aria-label="移除补充材料\.txt"/);
  assert.equal(html.match(/×<\/button>/g)?.length, 2);
});

test("只有 title 没有 original_filename 时名称与 aria-label 退化为 undefined（实现缺陷）", () => {
  // 实现只读 item.original_filename，不像引用面板那样回落到 title。
  const html = render([{ id: "f2", title: "补充材料" }]);
  assert.match(html, /<div><button type="button" aria-label="移除undefined">×<\/button><\/div>/);
});

test("disabled 时上传按钮与移除按钮都不可点", () => {
  const html = render([{ id: "f1", original_filename: "题解.md" }], true);

  assert.match(html, /<button type="button" disabled="">＋ 临时文件<\/button>/);
  assert.match(html, /<button type="button" disabled="" aria-label="移除题解\.md">×<\/button>/);
});
