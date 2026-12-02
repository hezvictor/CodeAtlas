/**
 * sse.ts：证明 SSE 解码器对分帧、分块、UTF-8 多字节边界、CRLF 与坏负载的处理。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { SseDecoder } from "./sse";

const encoder = new TextEncoder();

function decodeAll(...chunks: string[]) {
  const decoder = new SseDecoder();
  return chunks.flatMap((chunk) => decoder.push(encoder.encode(chunk)));
}

test("解析单个完整帧，暴露 event 与 JSON data", () => {
  const frames = decodeAll('event: run.started\ndata: {"run_id":"r-1","sequence":1}\n\n');
  assert.deepEqual(frames, [{ event: "run.started", data: { run_id: "r-1", sequence: 1 } }]);
});

test("缺少 event 行时事件名默认为 message", () => {
  assert.deepEqual(decodeAll('data: {"content":"hi"}\n\n'), [{ event: "message", data: { content: "hi" } }]);
});

test("多行 data 用换行拼接后再解析 JSON", () => {
  assert.deepEqual(decodeAll('event: chunk\ndata: {"a":\ndata: 1}\n\n'), [
    { event: "chunk", data: { a: 1 } },
  ]);
});

test("只缓存未完成帧，等下一块到达后再一次性产出", () => {
  const decoder = new SseDecoder();
  const first = decoder.push(encoder.encode('event: message.final\ndata: {"content":"你'));
  assert.deepEqual(first, [], "半截帧不能提前产出");
  const second = decoder.push(encoder.encode('好"}\n\n'));
  assert.deepEqual(second, [{ event: "message.final", data: { content: "你好" } }]);
});

test("UTF-8 多字节字符被切块时不会产生乱码", () => {
  const payload = encoder.encode('data: {"content":"你好👋"}\n\n');
  // 末尾 5 个字节的切点落在 emoji 内部，保证切点位于多字节序列中间。
  const decoder = new SseDecoder();
  const head = decoder.push(payload.slice(0, payload.length - 5));
  const tail = decoder.push(payload.slice(payload.length - 5));
  assert.deepEqual([...head, ...tail], [{ event: "message", data: { content: "你好👋" } }]);
});

test("逐字节推送也能还原完整帧", () => {
  const bytes = encoder.encode('event: ping\ndata: {"ok":true}\n\n');
  const decoder = new SseDecoder();
  const frames = [];
  for (const byte of bytes) frames.push(...decoder.push(new Uint8Array([byte])));
  assert.deepEqual(frames, [{ event: "ping", data: { ok: true } }]);
});

test("同时处理 CRLF、空行分隔与一块多帧", () => {
  const frames = decodeAll(
    'event: run.started\r\ndata: {"run_id":"r"}\r\n\r\nevent: run.completed\r\ndata: {"status":"completed"}\r\n\r\n',
  );
  assert.deepEqual(frames.map((frame) => frame.event), ["run.started", "run.completed"]);
});

test("CR 与 LF 被切在两个块里也能归一化", () => {
  const decoder = new SseDecoder();
  assert.deepEqual(decoder.push(encoder.encode('event: a\ndata: {"n":1}\r')), []);
  assert.deepEqual(decoder.push(encoder.encode('\n\r\n')), [{ event: "a", data: { n: 1 } }]);
});

test("没有 data 的帧与注释行被忽略", () => {
  const frames = decodeAll(': keep-alive\n\nevent: ping\n\ndata: {"x":1}\n\n');
  assert.deepEqual(frames, [{ event: "message", data: { x: 1 } }]);
});

test("event 名前后空白被裁剪，data 冒号后的空格可选", () => {
  const frames = decodeAll('event:   message.final   \ndata:{"ok":1}\n\n');
  assert.deepEqual(frames, [{ event: "message.final", data: { ok: 1 } }]);
});

test("非法 JSON 负载直接抛错，避免下游拿到半截数据", () => {
  const decoder = new SseDecoder();
  assert.throws(() => decoder.push(encoder.encode("data: {oops}\n\n")), SyntaxError);
});

test("负载必须是对象：数组、null、标量都视为无效", () => {
  for (const payload of ["[]", "null", "42", '"text"', "true"]) {
    const decoder = new SseDecoder();
    assert.throws(
      () => decoder.push(encoder.encode(`data: ${payload}\n\n`)),
      /Invalid SSE payload/,
      `payload ${payload} 应被拒绝`,
    );
  }
});

test("空块与空推送不产生帧且不破坏后续解析", () => {
  const decoder = new SseDecoder();
  assert.deepEqual(decoder.push(new Uint8Array()), []);
  assert.deepEqual(decoder.push(encoder.encode("\n\n")), []);
  assert.deepEqual(decoder.push(encoder.encode('data: {"ok":true}\n\n')), [
    { event: "message", data: { ok: true } },
  ]);
});
