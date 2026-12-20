/**
 * background.js 回归用例：node --test tests/background_regression.test.mjs
 *
 * 用 vm 加载 service worker 并注入 Chrome API mock，验证 MV3 worker 唤醒时
 * 不会在令牌装载完成前发出未鉴权请求。
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const CODE = fs.readFileSync(new URL("../background.js", import.meta.url), "utf8");

function boot({ sessionDelayMs = 20 } = {}) {
  const listeners = {};
  const requests = [];
  const store = {
    enabled: true, program: "wget", arguments: "", concurrentLimit: 5,
    speedLimit: 0, forwardCookies: false, customReferer: "", customUserAgent: "",
    proxyUrl: "", recentDownloads: [], notifyPrefs: {}, warnDuplicates: true,
  };
  const chrome = {
    storage: {
      local: {
        get: async (keys) => {
          const out = {};
          for (const k of Array.isArray(keys) ? keys : [keys]) out[k] = store[k];
          return out;
        },
        set: async (obj) => Object.assign(store, obj),
        remove: async () => {},
      },
      session: {
        get: async () => {
          if (sessionDelayMs) await new Promise((r) => setTimeout(r, sessionDelayMs));
          return { authToken: "secret" };
        },
        set: async () => {},
        remove: async () => {},
      },
      onChanged: { addListener: (fn) => (listeners.storageChanged = fn) },
    },
    alarms: { create: () => {}, onAlarm: { addListener: (fn) => (listeners.alarm = fn) } },
    contextMenus: {
      removeAll: (cb) => cb && cb(), create: () => {},
      onClicked: { addListener: (fn) => (listeners.contextMenu = fn) },
    },
    commands: { onCommand: { addListener: (fn) => (listeners.command = fn) } },
    runtime: {
      onMessage: { addListener: (fn) => (listeners.message = fn) },
      onInstalled: { addListener: () => {} },
      sendMessage: async () => {},
      getManifest: () => ({ version: "1.10.1" }),
      lastError: undefined,
    },
    downloads: {
      onCreated: { addListener: (fn) => (listeners.downloadCreated = fn) },
      cancel: () => {},
    },
    notifications: { create: () => {}, onClicked: { addListener: () => {} }, clear: () => {} },
    action: { setBadgeText: () => {}, setBadgeBackgroundColor: () => {} },
    tabs: { query: async () => [{}], get: async () => ({ url: "" }), sendMessage: () => {}, create: () => {} },
    cookies: { getAll: async () => [] },
    scripting: { executeScript: () => {} },
  };

  const ctx = vm.createContext({
    chrome,
    console: { log: () => {}, warn: () => {}, error: () => {}, debug: () => {} },
    setTimeout, clearTimeout, Promise, Math, Date, JSON, Set, Map, RegExp, URL, String,
    Object, Array, Number, Boolean, Error, TypeError, encodeURIComponent, decodeURIComponent,
    AbortSignal: { timeout: () => new AbortController().signal },
    fetch: async (url, opts) => {
      requests.push({ url, opts });
      if (url.endsWith("/ping")) {
        return { ok: true, status: 200, json: async () => ({ status: "ok", version: "1.10.1", available_programs: [] }) };
      }
      return { ok: true, status: 200, json: async () => ({ status: "success", message: "ok" }) };
    },
  });
  vm.runInContext(CODE, ctx, { filename: "background.js" });
  return { listeners, requests };
}

test("service worker 唤醒竞态：受保护端点的请求不会漏掉 Bearer 令牌", async () => {
  const { listeners, requests } = boot({ sessionDelayMs: 40 });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // 分别在令牌装载前、装载后触发受保护的 /tasks 请求
  await sleep(10);
  listeners.message({ type: "list-tasks" }, {}, () => {});
  await sleep(10);
  listeners.message({ type: "list-tasks" }, {}, () => {});
  await sleep(80);
  listeners.message({ type: "list-tasks" }, {}, () => {});
  await sleep(20);

  const taskReqs = requests.filter((r) => r.url.endsWith("/tasks"));
  assert.ok(taskReqs.length > 0, "令牌装载完成后应能请求受保护端点");
  for (const r of taskReqs) {
    assert.equal(r.opts.headers.Authorization, "Bearer secret",
      "storage.session 异步装载完成前不得发出未鉴权的受保护端点请求");
  }
});

test("启动读取不会覆盖更新的令牌", async () => {
  const { listeners, requests } = boot({ sessionDelayMs: 40 });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // 读取 pending 期间由 session onChanged 应用新令牌
  listeners.storageChanged(
    { authToken: { newValue: "fresh", oldValue: "secret" } }, "session");
  await sleep(60);
  listeners.message({ type: "list-tasks" }, {}, () => {});
  await sleep(20);
  const taskReqs = requests.filter((r) => r.url.endsWith("/tasks"));
  assert.ok(taskReqs.length > 0, "建立连接后应能发出 /tasks 请求");
  for (const r of taskReqs) {
    assert.equal(r.opts.headers.Authorization, "Bearer fresh",
      "启动读取的旧快照不能覆盖新令牌");
  }
});

test("服务器未连接时 list-tasks 不产生请求", async () => {
  const { listeners, requests } = boot({ sessionDelayMs: 0 });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  await sleep(30);
  const before = requests.filter((r) => r.url.endsWith("/tasks")).length;
  assert.equal(before, 0);
  // 明确触发一次状态确认，避免依赖 serverConnected 的隐式初值
  listeners.alarm({ name: "df-ping" });
  await sleep(30);
  listeners.message({ type: "list-tasks" }, {}, () => {});
  await sleep(20);
  assert.ok(requests.some((r) => r.url.endsWith("/tasks")),
    "已连接服务器后应记录 /tasks 请求");
});
