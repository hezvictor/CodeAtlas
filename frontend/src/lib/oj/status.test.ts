import assert from "node:assert/strict";
import test from "node:test";
import { isRunning, isTerminal, languageLabel, statusInfo, statusShort } from "./status";

test("known statuses expose short labels and tones", () => {
  assert.equal(statusShort(1), "AC");
  assert.equal(statusInfo(1).tone, "ac");
  assert.equal(statusShort(7), "CE");
  assert.equal(statusInfo(20).tone, "running");
});

test("unknown statuses fall back safely", () => {
  const info = statusInfo(999);
  assert.equal(info.short, "999");
  assert.match(info.label, /未知/);
});

test("terminal and running sets cover lifecycle", () => {
  for (const code of [1, 2, 3, 4, 5, 6, 7, 8, 31]) assert.equal(isTerminal(code), true);
  for (const code of [0, 20, 21, 22]) assert.equal(isRunning(code), true);
  assert.equal(isTerminal(20), false);
});

test("language labels are human readable", () => {
  assert.equal(languageLabel("cpp17"), "C++17");
  assert.equal(languageLabel("python3"), "Python 3");
  assert.equal(languageLabel("rust"), "rust");
});
