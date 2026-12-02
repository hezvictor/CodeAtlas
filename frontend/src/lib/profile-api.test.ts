/**
 * profile-api.ts：证明个人资料、改密、头像三个接口的请求构造，
 * 以及「改密成功才清理本地会话、失败必须保留登录态」的安全约定。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { patchPassword, patchProfile, postAvatar } from "./profile-api";
import { API, type User } from "./auth";
import {
  bodyOf,
  headerOf,
  installFetch,
  installSession,
  jsonResponse,
  withGlobals,
} from "../__tests__/support";

const user: User = {
  id: "user-1",
  email: "alice@example.com",
  nickname: "Alice",
  avatar_url: null,
  created_at: "2026-01-01T00:00:00Z",
};

test("patchProfile 用 PATCH + JSON 提交字段并返回新的用户对象", async () => {
  const storage = installSession("profile-token");
  const fetchStub = installFetch(() => jsonResponse(user));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const fields = { nickname: "Alice", email: "alice@example.com" };
    const result = await patchProfile(fields);

    assert.deepEqual(result, user);
    assert.equal(fetchStub.calls.length, 1);
    assert.equal(fetchStub.calls[0].url, `${API}/users/me`);
    assert.equal(fetchStub.calls[0].init?.method, "PATCH");
    assert.equal(headerOf(fetchStub.calls[0].init, "Authorization"), "Bearer profile-token");
    assert.equal(headerOf(fetchStub.calls[0].init, "Content-Type"), "application/json");
    assert.deepEqual(JSON.parse(bodyOf(fetchStub.calls[0].init)), fields);
  });
});

test("patchProfile 失败时抛错且保留登录态", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => jsonResponse({ detail: "邮箱已被注册" }, 409));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(patchProfile({ email: "taken@example.com" }), /邮箱已被注册/);
    assert.equal(storage.storage.getItem("codeatlas_access_token"), "access-1");
  });
});

test("patchPassword 成功后清空本地凭证，要求重新登录", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => new Response(null, { status: 204 }));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await patchPassword({ current_password: "old", new_password: "new-password" });

    assert.equal(fetchStub.calls[0].url, `${API}/users/me/password`);
    assert.equal(fetchStub.calls[0].init?.method, "PATCH");
    assert.deepEqual(JSON.parse(bodyOf(fetchStub.calls[0].init)), {
      current_password: "old",
      new_password: "new-password",
    });
    assert.equal(storage.storage.getItem("codeatlas_access_token"), null);
    assert.equal(storage.storage.getItem("codeatlas_refresh_token"), null);
    assert.equal(storage.storage.getItem("codeatlas_user"), null);
  });
});

test("patchPassword 失败时不清会话，用户仍可继续操作", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => jsonResponse({ detail: "当前密码不正确" }, 400));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(
      patchPassword({ current_password: "wrong", new_password: "new-password" }),
      /当前密码不正确/,
    );
    assert.equal(storage.storage.getItem("codeatlas_access_token"), "access-1");
    assert.equal(storage.storage.getItem("codeatlas_refresh_token"), "refresh-1");
  });
});

test("postAvatar 以 multipart 提交文件，不手写 Content-Type", async () => {
  const storage = installSession("avatar-token");
  let received: FormData | null = null;
  const fetchStub = installFetch((_input, init) => {
    received = init?.body as FormData;
    return jsonResponse({ ...user, avatar_url: "https://cdn/avatar.png" });
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const file = new File(["image-bytes"], "avatar.png", { type: "image/png" });
    const result = await postAvatar(file);

    assert.equal(fetchStub.calls[0].url, `${API}/users/me/avatar`);
    assert.equal(fetchStub.calls[0].init?.method, "POST");
    assert.equal(headerOf(fetchStub.calls[0].init, "Authorization"), "Bearer avatar-token");
    // 交给浏览器/undici 自动生成 multipart boundary，手写 Content-Type 会破坏上传。
    assert.equal(new Headers(fetchStub.calls[0].init?.headers).has("Content-Type"), false);

    const form = received as unknown as FormData;
    const uploaded = form.get("file") as File;
    assert.equal(uploaded.name, "avatar.png");
    assert.equal(uploaded.size, file.size);
    assert.equal(result.avatar_url, "https://cdn/avatar.png");
  });
});

test("postAvatar 失败时把服务端原因抛给调用方", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => jsonResponse({ detail: "头像文件过大" }, 413));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(postAvatar(new File(["x"], "a.png")), /头像文件过大/);
  });
});
