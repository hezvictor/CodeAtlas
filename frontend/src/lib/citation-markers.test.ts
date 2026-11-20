import assert from "node:assert/strict";
import test from "node:test";
import { decorateCitationMarkers } from "./citation-markers";

test("citation markers become numbered links in first-seen order", () => {
  const first = "11111111-1111-4111-8111-111111111111";
  const second = "22222222-2222-4222-8222-222222222222";
  const text = `答案一 [cite:${first}]，答案二 [cite:${second}]，再看 [cite:${first}]。`;

  const decorated = decorateCitationMarkers(text);

  assert.equal(decorated, "答案一 [1](#citation-1)，答案二 [2](#citation-2)，再看 [1](#citation-1)。");
});

test("text without citation markers is untouched", () => {
  assert.equal(decorateCitationMarkers("普通回答 [1] 不受影响"), "普通回答 [1] 不受影响");
  assert.equal(decorateCitationMarkers(""), "");
});
