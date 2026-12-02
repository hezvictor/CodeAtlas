/**
 * auth.ts：证明会话存取、Bearer 头替换、401 刷新重放与并发刷新去重的行为边界。
 *
 * 这些用例全部显式安装 localStorage / fetch 替身，因为 auth.ts 直接读取这两个
 * 浏览器全局对象；模块级的 refreshing 单例也要求每个用例在 await 完成后再退出。
 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  API,
  apiFetch,
  clearSession,
  getRefresh,
  getToken,
  saveSession,
  withCurrentAccessToken,
  type User,
} from "./auth";
import {
  bodyOf,
  flushMicrotasks,
  headerOf,
  installFetch,
  installLocalStorage,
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

const session = { access_token: "access-1", refresh_token: "refresh-1", user };

test("会话助手能完整保存、读取并清除三份凭证", () => {
  const storage = installLocalStorage();
  try {
    assert.equal(getToken(), "", "未登录时 access token 是空串而不是 null");
    assert.equal(getRefresh(), "", "未登录时 refresh token 是空串");

    saveSession(session);
    assert.equal(getToken(), "access-1");
    assert.equal(getRefresh(), "refresh-1");
    assert.deepEqual(JSON.parse(storage.storage.getItem("codeatlas_user")!), user);

    clearSession();
    assert.equal(getToken(), "");
    assert.equal(getRefresh(), "");
    assert.equal(storage.storage.getItem("codeatlas_user"), null);
  } finally {
    storage.restore();
  }
});

test("已有 Bearer 头会被新 token 覆盖，其余头部与方法保持不变", () => {
  const init: RequestInit = {
    method: "POST",
    headers: { Authorization: "Bearer stale", "Content-Type": "application/json" },
  };

  const next = withCurrentAccessToken(init, "fresh");
  const headers = new Headers(next.headers);

  assert.equal(headers.get("Authorization"), "Bearer fresh");
  assert.equal(headers.get("Content-Type"), "application/json");
  assert.equal(next.method, "POST");
  // 原对象不被就地修改，调用方可以安全复用。
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer stale");
});

test("没有 Authorization 的请求不会被偷偷加上 token", () => {
  const next = withCurrentAccessToken({ method: "POST" }, "fresh");
  assert.equal(new Headers(next.headers).has("Authorization"), false);
});

test("传入空 token 时不会清掉调用方自带的 Bearer 头", () => {
  // 现状：只有 non-empty accessToken 才会覆盖；登出后 header 仍是旧的串。
  const next = withCurrentAccessToken({ headers: { Authorization: "Bearer stale" } }, "");
  assert.equal(new Headers(next.headers).get("Authorization"), "Bearer stale");
});

test("API 常量默认指向本机后端，且可被 NEXT_PUBLIC_API_BASE_URL 覆盖", () => {
  assert.equal(API, process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000/api/v1");
});

test("非 401 响应原样返回，不触发刷新", async () => {
  const storage = installSession();
  const fetchStub = installFetch(() => jsonResponse({ detail: "server exploded" }, 500));
  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const response = await apiFetch(`${API}/ping`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    });
    assert.equal(response.status, 500);
    assert.equal(fetchStub.calls.length, 1, "401 之外的错误不应触发一次刷新请求");
  });
});

test("401 后用 refresh token 换新会话，并用新 access token 重放原请求", async () => {
  const storage = installSession("access-1", "refresh-1");
  const refreshed = { access_token: "access-2", refresh_token: "refresh-2", user };
  const fetchStub = installFetch((input, init) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse(refreshed);
    if (headerOf(init, "Authorization") === "Bearer access-2") return jsonResponse({ ok: true });
    return jsonResponse({ detail: "token expired" }, 401);
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const response = await apiFetch(`${API}/conversations`, {
      method: "POST",
      headers: { Authorization: `Bearer ${getToken()}` },
    });

    assert.equal(response.status, 200);
    assert.equal(fetchStub.calls.length, 3);
    assert.match(fetchStub.calls[0].url, /\/conversations$/);
    assert.match(fetchStub.calls[1].url, /\/auth\/refresh$/);
    assert.match(fetchStub.calls[2].url, /\/conversations$/);
    assert.deepEqual(JSON.parse(bodyOf(fetchStub.calls[1].init)), { refresh_token: "refresh-1" });
    assert.equal(headerOf(fetchStub.calls[2].init, "Authorization"), "Bearer access-2");
    // 刷新返回的新会话被落盘，后续请求无需再刷新。
    assert.equal(getToken(), "access-2");
    assert.equal(getRefresh(), "refresh-2");
  });
});

test("缺少 refresh token 的 401 直接判定登录失效并清空本地会话", async () => {
  const storage = installLocalStorage({ codeatlas_access_token: "access-1" });
  const fetchStub = installFetch(() => jsonResponse({ detail: "expired" }, 401));

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(
      apiFetch(`${API}/data`, { headers: { Authorization: "Bearer access-1" } }),
      /登录已失效，请重新登录/,
    );
    assert.equal(storage.storage.getItem("codeatlas_access_token"), null);
    assert.equal(fetchStub.calls.length, 1, "没有 refresh token 时不应请求刷新接口");
  });
});

test("刷新接口返回 401 时抛错并清空会话", async () => {
  const storage = installSession();
  const fetchStub = installFetch((input) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) return jsonResponse({ detail: "revoked" }, 401);
    return jsonResponse({ detail: "expired" }, 401);
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(
      apiFetch(`${API}/data`, { headers: { Authorization: "Bearer access-1" } }),
      /登录已失效，请重新登录/,
    );
    assert.equal(storage.storage.getItem("codeatlas_access_token"), null);
    assert.equal(storage.storage.getItem("codeatlas_refresh_token"), null);
  });
});

test("重放后仍是 401 说明刷新无效，抛错并清空会话", async () => {
  const storage = installSession();
  const fetchStub = installFetch((input) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) {
      return jsonResponse({ access_token: "access-2", refresh_token: "refresh-2", user });
    }
    return jsonResponse({ detail: "still unauthorized" }, 401);
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(
      apiFetch(`${API}/data`, { headers: { Authorization: "Bearer access-1" } }),
      /登录已失效，请重新登录/,
    );
    assert.equal(storage.storage.getItem("codeatlas_access_token"), null);
  });
});

test("并发 401 只共享一次刷新请求，不会把 refresh token 用两遍", async () => {
  const storage = installSession();
  let releaseRefresh!: (response: Response) => void;
  const refreshGate = new Promise<Response>((resolve) => {
    releaseRefresh = resolve;
  });
  let refreshCalls = 0;
  const fetchStub = installFetch((input, init) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) {
      refreshCalls += 1;
      return refreshGate;
    }
    if (headerOf(init, "Authorization") === "Bearer access-2") return jsonResponse({ ok: true });
    return jsonResponse({ detail: "expired" }, 401);
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    const first = apiFetch(`${API}/a`, { headers: { Authorization: "Bearer access-1" } });
    const second = apiFetch(`${API}/b`, { headers: { Authorization: "Bearer access-1" } });

    await flushMicrotasks();
    assert.equal(refreshCalls, 1, "两个并发 401 应共用同一个 refreshing promise");

    releaseRefresh(jsonResponse({ access_token: "access-2", refresh_token: "refresh-2", user }));
    const [a, b] = await Promise.all([first, second]);
    assert.equal(a.status, 200);
    assert.equal(b.status, 200);
    assert.equal(refreshCalls, 1);
  });
});

test("重放阶段的网络异常也会清空会话（现状行为，见实现问题报告）", async () => {
  const storage = installSession();
  let retried = false;
  const fetchStub = installFetch((input) => {
    const url = String(input);
    if (url.endsWith("/auth/refresh")) {
      return jsonResponse({ access_token: "access-2", refresh_token: "refresh-2", user });
    }
    if (!retried) {
      retried = true;
      return jsonResponse({ detail: "expired" }, 401);
    }
    throw new TypeError("fetch failed");
  });

  await withGlobals([fetchStub.restore, storage.restore], async () => {
    await assert.rejects(
      apiFetch(`${API}/data`, { headers: { Authorization: "Bearer access-1" } }),
      /fetch failed/,
    );
    // 一次瞬时网络抖动就把用户登出，这是当前实现的选择。
    assert.equal(storage.storage.getItem("codeatlas_access_token"), null);
    assert.equal(storage.storage.getItem("codeatlas_refresh_token"), null);
  });
});
