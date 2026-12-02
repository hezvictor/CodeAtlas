/**
 * citation-markers.ts：证明 [cite:...] 标记被按「首次出现顺序」编号，
 * 重复引用复用同一编号，且不会误伤普通文本。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { decorateCitationMarkers } from "./citation-markers";

test("按首次出现顺序编号，重复引用复用同一个编号", () => {
  const first = "11111111-1111-4111-8111-111111111111";
  const second = "22222222-2222-4222-8222-222222222222";
  const content = `答案一 [cite:${first}]，答案二 [cite:${second}]，再看 [cite:${first}]。`;

  assert.equal(
    decorateCitationMarkers(content),
    "答案一 [1](#citation-1)，答案二 [2](#citation-2)，再看 [1](#citation-1)。",
  );
});

test("标记内的空白被裁剪，[cite: id ] 与 [cite:id] 视为同一来源", () => {
  assert.equal(
    decorateCitationMarkers("[cite: abc ] 与 [cite:abc]"),
    "[1](#citation-1) 与 [1](#citation-1)",
  );
});

test("没有标记的文本完全不受影响，包括普通方括号数字", () => {
  assert.equal(decorateCitationMarkers("普通回答 [1] 不受影响"), "普通回答 [1] 不受影响");
  assert.equal(decorateCitationMarkers("空标记 [cite] 不匹配"), "空标记 [cite] 不匹配");
});

test("空字符串原样返回", () => {
  assert.equal(decorateCitationMarkers(""), "");
});

test("相邻标记各自编号，不会被合并", () => {
  assert.equal(
    decorateCitationMarkers("[cite:a][cite:b][cite:a]"),
    "[1](#citation-1)[2](#citation-2)[1](#citation-1)",
  );
});

test("标识符里的正则元字符按字面量处理，不参与模式匹配", () => {
  const identifier = "doc(1).v2+beta?";
  assert.equal(
    decorateCitationMarkers(`[cite:${identifier}]`),
    "[1](#citation-1)",
  );
});

test("多次调用互不影响（模块级全局正则没有 lastIndex 泄漏）", () => {
  assert.equal(decorateCitationMarkers("[cite:a]"), "[1](#citation-1)");
  assert.equal(decorateCitationMarkers("[cite:b]"), "[1](#citation-1)");
  assert.equal(decorateCitationMarkers("[cite:a][cite:b]"), "[1](#citation-1)[2](#citation-2)");
});

test("编号是纯数字，不会把标识符内容注入链接", () => {
  const html = decorateCitationMarkers('[cite:<script>alert(1)</script>]');
  assert.equal(html, "[1](#citation-1)");
  assert.doesNotMatch(html, /<script>/);
});
