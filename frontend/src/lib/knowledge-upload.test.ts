/**
 * knowledge.ts 的 uploadWithProgress：证明上传 XHR 在「传输完成」「服务器拒绝」
 * 「网络中断」「用户取消」四类路径上的进度上报、错误文案与监听器清理。
 *
 * Node 没有 XMLHttpRequest，这里用一个可手动触发回调的替身精确控制时序。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { uploadWithProgress } from "./knowledge";
import { installGlobal, installSession } from "../__tests__/support";

type ProgressLike = { lengthComputable: boolean; loaded: number; total: number };

class FakeXhr {
  static instances: FakeXhr[] = [];

  upload: { onprogress?: (event: ProgressLike) => void } = {};
  method = "";
  url = "";
  status = 200;
  responseText = "{}";
  sent = false;
  aborted = false;
  body: Document | XMLHttpRequestBodyInit | null = null;
  headers = new Map<string, string>();
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;

  constructor() {
    FakeXhr.instances.push(this);
  }

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string) {
    this.headers.set(name, value);
  }

  send(body?: Document | XMLHttpRequestBodyInit | null) {
    this.sent = true;
    this.body = body ?? null;
  }

  abort() {
    this.aborted = true;
    this.onabort?.();
  }
}

function installXhr() {
  FakeXhr.instances = [];
  const restore = installGlobal("XMLHttpRequest", FakeXhr);
  return {
    last(): FakeXhr {
      const instance = FakeXhr.instances[FakeXhr.instances.length - 1];
      assert.ok(instance, "应当已经创建 XMLHttpRequest");
      return instance;
    },
    restore,
  };
}

function respond(xhr: FakeXhr, status: number, body: string) {
  xhr.status = status;
  xhr.responseText = body;
  xhr.onload?.();
}

test("上传成功时解析服务器响应、带上 Bearer 头并发送 FormData", async () => {
  const storage = installSession("upload-token");
  const xhr = installXhr();
  try {
    const body = new FormData();
    const request = uploadWithProgress("http://api/upload", body, new AbortController().signal, () => {});
    respond(xhr.last(), 201, '{"id":"doc-1"}');

    const document = await request;
    assert.equal(document.id, "doc-1");
    assert.equal(xhr.last().method, "POST");
    assert.equal(xhr.last().url, "http://api/upload");
    assert.equal(xhr.last().headers.get("Authorization"), "Bearer upload-token");
    assert.equal(xhr.last().body, body);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("上传进度按整数百分比上报，不可计算长度的事件被忽略", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const percents: number[] = [];
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, (value) => {
      percents.push(value);
    });

    const instance = xhr.last();
    instance.upload.onprogress?.({ lengthComputable: false, loaded: 10, total: 100 });
    instance.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 3 });
    instance.upload.onprogress?.({ lengthComputable: true, loaded: 2, total: 3 });
    instance.upload.onprogress?.({ lengthComputable: true, loaded: 3, total: 3 });
    respond(instance, 200, '{"id":"doc-1"}');
    await request;

    assert.deepEqual(percents, [33, 67, 100]);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("服务器用 detail 字符串拒绝时原样展示该原因", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 409, '{"detail":"同名文件已存在"}');
    await assert.rejects(request, /同名文件已存在/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("服务器用嵌套 detail.message 拒绝时取出内层文案", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 507, '{"detail":{"message":"存储空间不足"}}');
    await assert.rejects(request, /存储空间不足/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("服务器用顶层 message 拒绝时也能识别", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 429, '{"message":"请求过于频繁"}');
    await assert.rejects(request, /请求过于频繁/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("401 且没有错误体时提示重新登录", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 401, "{}");
    await assert.rejects(request, /登录已失效，请重新登录后重试/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("非 2xx 且没有可读原因时回落到通用上传失败文案", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 500, "{}");
    await assert.rejects(request, /上传失败，请重试/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("响应不是 JSON 时提示服务器响应无效，即使状态码是 2xx", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    respond(xhr.last(), 200, "<html>login page</html>");
    await assert.rejects(request, /服务器响应无效，请重试/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("网络错误提示检查网络，而不是伪造成服务器错误", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const request = uploadWithProgress("/upload", new FormData(), new AbortController().signal, () => {});
    xhr.last().onerror?.();
    await assert.rejects(request, /文件传输失败，请检查网络后重试/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("传输中途取消提示未保存的文件已中断", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const controller = new AbortController();
    const request = uploadWithProgress("/upload", new FormData(), controller.signal, () => {});
    assert.equal(xhr.last().sent, true);
    controller.abort();
    assert.equal(xhr.last().aborted, true, "取消信号应转发给 XHR");
    await assert.rejects(request, /未保存的文件传输已中断/);
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("信号在发起前已取消时直接拒绝且不发送请求", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const controller = new AbortController();
    controller.abort();
    const request = uploadWithProgress("/upload", new FormData(), controller.signal, () => {});
    await assert.rejects(request, /文件传输已中断/);
    assert.equal(xhr.last().sent, false, "已取消的请求不应真正发出");
  } finally {
    xhr.restore();
    storage.restore();
  }
});

test("上传成功后解绑取消监听，避免迟到的 abort 影响已完成请求", async () => {
  const storage = installSession();
  const xhr = installXhr();
  try {
    const controller = new AbortController();
    const request = uploadWithProgress("/upload", new FormData(), controller.signal, () => {});
    const instance = xhr.last();
    respond(instance, 200, '{"id":"doc-1"}');
    await request;

    controller.abort();
    assert.equal(instance.aborted, false, "成功后 abort 监听应已移除");
  } finally {
    xhr.restore();
    storage.restore();
  }
});
