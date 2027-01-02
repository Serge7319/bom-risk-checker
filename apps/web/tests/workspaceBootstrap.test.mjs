import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import ts from "typescript";

function loadModule(path, globals = {}) {
  const source = readFileSync(new URL(path, import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const exports = {};
  runInNewContext(js, { exports, ...globals });
  return exports;
}

test("report bootstrap starts only a matching signed-in read and consumes it once", async () => {
  const reportBootstrapScript = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  const token = "a." + Buffer.from(JSON.stringify({ sub: "user", exp: Math.floor(Date.now() / 1000) + 600 })).toString("base64url") + ".c";
  const calls = [];
  const window = {};
  const context = { window, location: { pathname: "/reports/report-1" }, localStorage: {
    getItem: () => JSON.stringify({ access_token: token, user_id: "user" }),
  }, atob, fetch: (path, options) => { calls.push([path, options]); return Promise.resolve({ ok: true }); } };
  runInNewContext(reportBootstrapScript, context);
  assert.equal(calls[0][0], "/api/report-summary?id=report-1");
  assert.equal(calls[0][1].headers.Authorization, "Bearer " + token);
  const bootstrapModule = loadModule("../src/lib/reportBootstrap.ts", { window, Date });
  assert.equal(await bootstrapModule.takeReportBootstrap(token, "/reports/report-1/summary") instanceof Object, true);
  assert.equal(bootstrapModule.takeReportBootstrap(token, "/reports/report-1/summary"), null);
  runInNewContext(reportBootstrapScript, { ...context, location: { pathname: "/reports/../admin" } });
  assert.equal(calls.length, 1);
  runInNewContext(reportBootstrapScript, context);
  assert.equal(bootstrapModule.takeReportBootstrap("another-token", "/reports/report-1/summary"), null);
});

test("expired and mismatched sessions do not start report reads", () => {
  const reportBootstrapScript = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  for (const claims of [{ sub: "other", exp: Date.now() / 1000 + 600 }, { sub: "user", exp: 1 }]) {
    const token = "a." + Buffer.from(JSON.stringify(claims)).toString("base64url") + ".c";
    runInNewContext(reportBootstrapScript, {
      window: {}, location: { pathname: "/reports" }, atob,
      localStorage: { getItem: () => JSON.stringify({ access_token: token, user_id: "user" }) },
      fetch: () => { throw Error("unexpected fetch"); },
    });
  }
});

test("workspace proxy requires a bearer and preserves private responses and timing", async () => {
  let calls = 0;
  const { workspaceRead } = loadModule("../src/lib/workspaceReadProxy.ts", {
    process: { env: { CADIVOR_INTERNAL_API_BASE: "http://api.railway.internal", NEXT_PUBLIC_API_BASE: "https://api.example.com" } },
    Response, Headers, AbortSignal, URL, performance,
    fetch: async (url, options) => {
      calls++;
      assert.equal(url, "http://api.railway.internal/report-directory");
      assert.equal(options.redirect, "error");
      return new Response('{"ok":true}', { headers: { "Server-Timing": "auth_ms;dur=12" } });
    },
  });
  assert.equal((await workspaceRead(new Request("https://app.example"), "/report-directory")).status, 401);
  assert.equal(calls, 0);
  const response = await workspaceRead(new Request("https://app.example", { headers: { Authorization: "Bearer abc.def" } }), "/report-directory");
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  assert.match(response.headers.get("Server-Timing"), /^auth_ms;dur=12, proxy_upstream;dur=[\d.]+, proxy_route;desc="internal"$/);
  assert.equal(await response.text(), '{"ok":true}');
});

test("workspace proxy labels public fallback after internal transport failure", async () => {
  const calls = [];
  const { workspaceRead } = loadModule("../src/lib/workspaceReadProxy.ts", {
    process: { env: { CADIVOR_INTERNAL_API_BASE: "http://api.railway.internal", NEXT_PUBLIC_API_BASE: "https://api.example.com" } },
    Response, Headers, AbortSignal, URL, performance,
    fetch: async (url) => {
      calls.push(url);
      if (url.startsWith("http://")) throw Error("unavailable");
      return new Response('{"ok":true}', { headers: { "Server-Timing": "app;dur=10" } });
    },
  });
  const response = await workspaceRead(new Request("https://app.example", {
    headers: { Authorization: "Bearer abc.def" },
  }), "/report-directory");
  assert.deepEqual(calls, ["http://api.railway.internal/report-directory", "https://api.example.com/report-directory"]);
  assert.match(response.headers.get("Server-Timing"), /proxy_route;desc="public"/);
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
});

test("asynchronous bootstrap resolves the same scoped Procurement selection as the page", async () => {
  const script = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  const token = "a." + Buffer.from(JSON.stringify({ sub: "user", exp: Math.floor(Date.now() / 1000) + 600 })).toString("base64url") + ".c";
  const calls = [];
  const window = {};
  const storage = {
    cadivor_next_session: JSON.stringify({ access_token: token, user_id: "user" }),
    "cadivor_next_last_analysis:user": JSON.stringify({ analysis_id: "saved-report" }),
  };
  const context = {
    window, location: { pathname: "/procurement", search: "" }, URLSearchParams, atob,
    sessionStorage: { getItem: () => null },
    localStorage: { getItem: key => storage[key] || null },
    fetch: (path, options) => { calls.push([path, options]); return Promise.resolve({ ok: true }); },
  };
  runInNewContext(script, context);
  runInNewContext(script, context);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "/api/procurement-summary?analysis_id=saved-report");
  assert.equal(calls[0][1].headers.Authorization, "Bearer " + token);
  const { takeProcurementSummaryBootstrap } = loadModule("../src/lib/procurementBootstrap.ts", { window, Date });
  assert.equal((await takeProcurementSummaryBootstrap(token, "saved-report")).ok, true);
  assert.equal(takeProcurementSummaryBootstrap(token, "saved-report"), null);
  assert.equal(window.__cadivorWorkspaceBootstrapConsumed, true);
});

test("a late asynchronous script cannot duplicate a request already started by the page", () => {
  const script = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  const window = {};
  const { takeReportBootstrap } = loadModule("../src/lib/reportBootstrap.ts", { window, Date });
  assert.equal(takeReportBootstrap("token", "/report-directory"), null);
  let calls = 0;
  runInNewContext(script, {
    window, location: { pathname: "/reports" },
    fetch: () => { calls++; return Promise.resolve({ ok: true }); },
  });
  assert.equal(calls, 0);
});

test("Procurement honors the requested analysis and rejects mismatched or expired sessions", () => {
  const script = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  for (const [sub, exp, expected] of [["user", Date.now() / 1000 + 600, 1], ["other", Date.now() / 1000 + 600, 0], ["user", 1, 0]]) {
    const token = "a." + Buffer.from(JSON.stringify({ sub, exp })).toString("base64url") + ".c";
    const calls = [];
    runInNewContext(script, {
      window: {}, location: { pathname: "/procurement", search: "?analysis_id=explicit" },
      URLSearchParams, atob, sessionStorage: { getItem: () => null }, localStorage: { getItem: () => JSON.stringify({ access_token: token, user_id: "user" }) },
      fetch: path => { calls.push(path); return Promise.resolve({ ok: true }); },
    });
    assert.equal(calls.length, expected);
    if (expected) assert.equal(calls[0], "/api/procurement-summary?analysis_id=explicit");
  }
});

test("SSR-ready sessions skip the duplicate Procurement bootstrap while reports still work", () => {
  const script = readFileSync(new URL("../public/cadivor-workspace-bootstrap-v2.js", import.meta.url), "utf8");
  let calls = [];
  const context = {
    window: {}, location: { pathname: "/procurement", search: "" }, URLSearchParams, atob,
    sessionStorage: { getItem: () => "1" },
    localStorage: { getItem: () => JSON.stringify({ access_token: "a.b.c" }) },
    fetch: path => { calls.push(path); return Promise.resolve({ ok: true }); },
  };
  runInNewContext(script, context);
  assert.equal(calls.length, 0);
});
