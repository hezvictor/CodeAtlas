/**
 * citation-markers.ts：证明 [cite:...] 标记被按「首次出现顺序」编号，
 * 重复引用复用同一编号，链接锚点指向会话文件面板里的 chunk，且不会注入标识符内容。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { decorateCitationMarkers } from "./citation-markers";

const FIRST = "11111111-1111-4111-8111-111111111111";
const SECOND = "22222222-2222-4222-8222-222222222222";
const anchor = (identifier: string) => `#cite-${identifier}`;

test("按首次出现顺序编号，重复引用复用同一个编号", () => {
  const content = `答案一 [cite:${FIRST}]，答案二 [cite:${SECOND}]，再看 [cite:${FIRST}]。`;

  assert.equal(
    decorateCitationMarkers(content),
    `答案一 [1](${anchor(FIRST)})，答案二 [2](${anchor(SECOND)})，再看 [1](${anchor(FIRST)})。`,
  );
});

test("标记内的空白被裁剪，[cite: id ] 与 [cite:id] 视为同一来源", () => {
  assert.equal(
    decorateCitationMarkers("[cite: abc ] 与 [cite:abc]"),
    `[1](${anchor("abc")}) 与 [1](${anchor("abc")})`,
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
    `[1](${anchor("a")})[2](${anchor("b")})[1](${anchor("a")})`,
  );
});

test("标识符里的正则元字符按字面量处理，不参与模式匹配", () => {
  const identifier = "doc(1).v2+beta?";
  assert.equal(
    decorateCitationMarkers(`[cite:${identifier}]`),
    `[1](#cite-${encodeURIComponent(identifier)})`,
  );
});

test("多次调用互不影响（模块级全局正则没有 lastIndex 泄漏）", () => {
  assert.equal(decorateCitationMarkers("[cite:a]"), `[1](${anchor("a")})`);
  assert.equal(decorateCitationMarkers("[cite:b]"), `[1](${anchor("b")})`);
  assert.equal(decorateCitationMarkers("[cite:a][cite:b]"), `[1](${anchor("a")})[2](${anchor("b")})`);
});

test("编号是纯数字，标识符内容被 URL 编码后不会注入 HTML", () => {
  const html = decorateCitationMarkers('[cite:<script>alert(1)</script>]');
  assert.equal(html, "[1](#cite-%3Cscript%3Ealert(1)%3C%2Fscript%3E)");
  assert.doesNotMatch(html, /<script>/);
});
