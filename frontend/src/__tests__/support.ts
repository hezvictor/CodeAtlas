/**
 * 测试公共支撑。
 *
 * 本项目的测试跑在 Node 里，没有浏览器全局对象（localStorage / window / document /
 * XMLHttpRequest 都不存在）。这里用最小的可观测替身把它们安装到 globalThis 上，
 * 并返回 restore 句柄，保证用例之间互不污染。
 *
 * 注意：这些文件不是测试文件，`npm test` 的 glob 不会执行它们。
 */

export type Restore = () => void;

/** 安装一个全局属性，并返回恢复原状的函数。 */
function defineGlobal(name: string, value: unknown): Restore {
  const original = Object.getOwnPropertyDescriptor(globalThis, name);
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  return () => {
    if (original) Object.defineProperty(globalThis, name, original);
    else Reflect.deleteProperty(globalThis, name);
  };
}

/** 安装任意全局替身（例如 XMLHttpRequest），并返回恢复函数。 */
export function installGlobal(name: string, value: unknown): Restore {
  return defineGlobal(name, value);
}

/** 按安装的逆序恢复所有全局替身，即使回调抛错也不会泄漏状态。 */
export async function withGlobals(restores: Restore[], run: () => Promise<void> | void): Promise<void> {
  try {
    await run();
  } finally {
    for (const restore of [...restores].reverse()) restore();
  }
}

export type StorageStub = { storage: Storage; values: Map<string, string>; restore: Restore };

/** 内存版 localStorage，可断言 token 的读写与清除。 */
export function installLocalStorage(initial: Record<string, string> = {}): StorageStub {
  const values = new Map(Object.entries(initial));
  const storage = {
    getItem(key: string) {
      return values.has(key) ? values.get(key)! : null;
    },
    setItem(key: string, value: string) {
      values.set(key, String(value));
    },
    removeItem(key: string) {
      values.delete(key);
    },
    clear() {
      values.clear();
    },
    key(index: number) {
      return [...values.keys()][index] ?? null;
    },
    get length() {
      return values.size;
    },
  } as unknown as Storage;
  return { storage, values, restore: defineGlobal("localStorage", storage) };
}

/** 已登录态：默认注入 access / refresh 两个 token。 */
export function installSession(access = "access-1", refresh = "refresh-1"): StorageStub {
  return installLocalStorage({
    codeatlas_access_token: access,
    codeatlas_refresh_token: refresh,
  });
}

export type RecordedEvent = { type: string; detail?: unknown };

/** 记录 window.dispatchEvent 的替身，用于断言错误提示与知识库刷新事件。 */
export function installWindow() {
  const events: RecordedEvent[] = [];
  const windowStub = {
    dispatchEvent(event: Event) {
      events.push({ type: event.type, detail: (event as CustomEvent<unknown>).detail });
      return true;
    },
    addEventListener() {
      /* 服务端渲染不会触发监听注册 */
    },
    removeEventListener() {
      /* 同上 */
    },
    location: { href: "http://localhost/" },
    confirm: () => true,
  };
  return { events, restore: defineGlobal("window", windowStub) };
}

/** 最小 document 替身，主要服务于 visibilityState 相关的可见性判断。 */
export function installDocument(visibilityState: DocumentVisibilityState = "visible") {
  const documentStub = {
    visibilityState,
    addEventListener() {
      /* no-op */
    },
    removeEventListener() {
      /* no-op */
    },
  };
  return { restore: defineGlobal("document", documentStub) };
}

export type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response> | Response;
export type FetchCall = { url: string; init: RequestInit | undefined };

/** 可记录调用的 fetch 替身；断言 URL、方法、请求头与请求体都靠它的 calls。 */
export function installFetch(handler: FetchHandler) {
  const calls: FetchCall[] = [];
  const stub = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    calls.push({ url, init });
    return handler(input, init);
  };
  return { calls, restore: defineGlobal("fetch", stub) };
}

/** JSON 响应构造器。 */
export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** 无内容响应构造器（如 204）。 */
export function emptyResponse(status = 204): Response {
  return new Response(null, { status });
}

/** 读取已安装 fetch 调用里的某个请求头。 */
export function headerOf(init: RequestInit | undefined, name: string): string | null {
  return new Headers(init?.headers).get(name);
}

/** 读取字符串请求体，非字符串（例如 FormData）返回空串。 */
export function bodyOf(init: RequestInit | undefined): string {
  return typeof init?.body === "string" ? init.body : "";
}

/** 让已排队的 microtask / setTimeout(0) 全部跑完。 */
export function flushMicrotasks(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}
