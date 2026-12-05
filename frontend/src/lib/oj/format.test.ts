import assert from "node:assert/strict";
import test from "node:test";
import { formatBytes, formatMemory, formatPercent, formatTime, shortId } from "./format";

test("time formatting switches to seconds", () => {
  assert.equal(formatTime(12), "12ms");
  assert.equal(formatTime(1000), "1s");
  assert.equal(formatTime(1500), "1.50s");
  assert.equal(formatTime(null), "—");
});

test("memory formatting switches to MB", () => {
  assert.equal(formatMemory(512), "512KB");
  assert.equal(formatMemory(1024), "1MB");
  assert.equal(formatMemory(1536), "1.5MB");
});

test("bytes and percentages are compact", () => {
  assert.equal(formatBytes(4), "4 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatPercent(0.583), "58.3%");
});

test("short id handles missing values", () => {
  assert.equal(shortId(1), "1");
  assert.equal(shortId(null), "—");
});
