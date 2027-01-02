import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";

const require = createRequire(import.meta.url);
function load(path, dependencies = {}) {
  const source = readFileSync(new URL(path, import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText;
  const exports = {};
  new Function("require", "exports", js)(name => name in dependencies ? dependencies[name] : require(name), exports);
  return exports;
}

test("preview credentials require a valid JWT shape and a same-origin request", () => {
  const { previewBearer, previewCookieName, previewCookieOptions, samePreviewOrigin } = load("../src/lib/procurementSsrSession.ts");
  assert.equal(previewBearer("abc.def.ghi"), "abc.def.ghi");
  assert.equal(previewBearer("abc.def"), null);
  assert.equal(previewBearer("abc.def.ghi\n"), null);
  assert.equal(previewBearer("a".repeat(3501) + ".b.c"), null);
  assert.match(previewCookieName(true), /^__Host-/);
  assert.deepEqual(previewCookieOptions(true), { httpOnly: true, secure: true, sameSite: "strict", path: "/" });
  const request = (origin, site = "same-origin") => new Request("http://localhost:3000/api/test", {
    headers: { host: "app.example", origin, "sec-fetch-site": site },
  });
  assert.equal(samePreviewOrigin(request("https://app.example")), true);
  assert.equal(samePreviewOrigin(request("https://evil.example")), false);
  assert.equal(samePreviewOrigin(request("https://app.example", "cross-site")), false);
  assert.equal(samePreviewOrigin(new Request("https://app.example")), false);
});

test("preview loader forwards the bearer to the existing authorized endpoint and reports safe timings", async () => {
  let seen;
  const { loadProcurementPreview, serverTimings } = load("../src/lib/procurementSsrLoader.ts", {
    "@/lib/workspaceReadProxy": { workspaceRead: async (request, path) => {
      seen = { authorization: request.headers.get("authorization"), path };
      return Response.json({ ok: true, summary: { parts: [] } }, {
        headers: { "Server-Timing": "auth_ms;dur=12, db_query_ms;dur=4, secret;dur=99" },
      });
    } },
  });
  const result = await loadProcurementPreview("abc.def.ghi", new URLSearchParams({ view: "summary" }));
  assert.equal(seen.authorization, "Bearer abc.def.ghi");
  assert.equal(seen.path, "/tools/procurement/workspace?view=summary");
  assert.equal(result.ok, true);
  assert.equal(result.server.auth_ms, 12);
  assert.equal(result.server.db_query_ms, 4);
  assert.equal(result.server.secret, undefined);
  assert.deepEqual(serverTimings("private;dur=50"), {});
});

test("rejected upstream reads never return preview data", async () => {
  const { loadProcurementPreview } = load("../src/lib/procurementSsrLoader.ts", {
    "@/lib/workspaceReadProxy": { workspaceRead: async () => new Response("denied", { status: 403 }) },
  });
  const result = await loadProcurementPreview("abc.def.ghi", new URLSearchParams());
  assert.equal(result.ok, false);
  assert.equal(result.data, undefined);
});

test("preview renders only the first 25 authorized rows into HTML", async () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const parts = Array.from({ length: 30 }, (_, i) => ({ mpn: "PART-" + i, quantity: 1, lifecycle: "Active" }));
  const page = load("../src/app/procurement/ssr-preview/page.tsx", {
    "next/headers": { cookies: async () => ({ get: () => ({ value: "abc.def.ghi" }) }) },
    "@/lib/procurementSsrSession": load("../src/lib/procurementSsrSession.ts"),
    "@/lib/procurementSsrLoader": { loadProcurementPreview: async () => ({
      ok: true, data: { ok: true, analysis_id: "analysis", reports: [], summary: { parts, plans: {} } }, server: {},
    }) },
    "@/lib/workbenchEvidence": { formatPlanMoney: String },
    "@/lib/display": { userFacingLabel: (v, fallback) => v || fallback },
    "./PreviewControls": { PreviewSetup: () => null, PreviewTiming: () => null },
  }).default;
  const html = renderToStaticMarkup(await page({ searchParams: Promise.resolve({}) }));
  assert.match(html, /PART-24/);
  assert.doesNotMatch(html, /PART-25|abc\.def\.ghi/);
  assert.match(html, /25 of 30/);
  assert.ok(React);
});

test("session endpoint rejects cross-origin and unverified requests before setting a cookie", async () => {
  const cookies = [];
  const NextResponse = { json(body, init = {}) {
    const response = Response.json(body, init);
    response.cookies = { set: (...args) => cookies.push(args) };
    return response;
  } };
  let calls = 0;
  let accepted = false;
  const route = load("../src/app/api/procurement-ssr-session/route.ts", {
    "next/server": { NextResponse },
    "@/lib/procurementSsrSession": load("../src/lib/procurementSsrSession.ts"),
    "@/lib/workspaceReadProxy": { workspaceRead: async () => {
      calls++;
      return Response.json(accepted ? { ok: true, user_id: "user" } : { detail: "denied" }, { status: accepted ? 200 : 401 });
    } },
  });
  const request = (origin, token = "abc.def.ghi", method = "POST") => new Request("https://app.example/api/test", {
    method, headers: { host: "app.example", origin, authorization: "Bearer " + token, "sec-fetch-site": "same-origin" },
  });
  assert.equal((await route.POST(request("https://evil.example"))).status, 403);
  assert.equal((await route.POST(request("https://app.example", "invalid"))).status, 401);
  assert.equal(calls, 0);
  assert.equal((await route.POST(request("https://app.example"))).status, 401);
  assert.equal(cookies.length, 0);
  accepted = true;
  assert.equal((await route.POST(request("https://app.example"))).status, 200);
  assert.equal(cookies[0][1], "abc.def.ghi");
  assert.equal(cookies[0][2].httpOnly, true);
  assert.equal((await route.DELETE(request("https://evil.example", "", "DELETE"))).status, 403);
  assert.equal((await route.DELETE(request("https://app.example", "", "DELETE"))).status, 200);
  assert.equal(cookies[1][2].maxAge, 0);
});
