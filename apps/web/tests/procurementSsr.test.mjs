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
const sessions = load("../src/lib/procurementSsrSession.ts");
const preferences = load("../src/lib/procurementPreference.ts");
const tokenFor = (sub, email) => "a." + Buffer.from(JSON.stringify({ sub, email })).toString("base64url") + ".c";

test("workspace cookie is host-only and requires a same-origin request", () => {
  assert.equal(sessions.procurementBearer("abc.def.ghi"), "abc.def.ghi");
  assert.equal(sessions.procurementBearer("abc.def"), null);
  assert.equal(sessions.procurementBearer("a".repeat(3501) + ".b.c"), null);
  assert.match(sessions.procurementCookieName(true), /^__Host-/);
  assert.deepEqual(sessions.procurementCookieOptions(true), { httpOnly: true, secure: true, sameSite: "strict", path: "/" });
  const request = (origin, site = "same-origin") => new Request("http://localhost:3000/api/test", {
    headers: { host: "app.example", origin, "sec-fetch-site": site },
  });
  assert.equal(sessions.sameProcurementOrigin(request("https://app.example")), true);
  assert.equal(sessions.sameProcurementOrigin(request("https://evil.example")), false);
  assert.equal(sessions.sameProcurementOrigin(request("https://app.example", "cross-site")), false);
  assert.equal(sessions.sameProcurementOrigin(new Request("https://app.example")), false);
});

test("analysis preferences are scoped to the account and cannot supply arbitrary paths", () => {
  const value = encodeURIComponent(JSON.stringify({ user: "one", id: "analysis-123" }));
  assert.equal(preferences.parseProcurementPreference(value, "one"), "analysis-123");
  assert.equal(preferences.parseProcurementPreference(value, "two"), "");
  assert.equal(preferences.parseProcurementPreference(JSON.stringify({ user: "one", id: "../admin" }), "one"), "");
});

test("SSR calls the existing authorized endpoint and returns no bearer to the client", async () => {
  let seen;
  const loader = load("../src/lib/procurementSsrLoader.ts", {
    "@/lib/procurementPreference": preferences,
    "@/lib/workspaceReadProxy": { workspaceRead: async (request, path) => {
      seen = { authorization: request.headers.get("authorization"), path };
      return Response.json({ ok: true, analysis_id: "analysis-123", summary: { parts: [{ mpn: "PART" }] } });
    } },
  });
  const token = tokenFor("one", "one@example.com");
  const preference = encodeURIComponent(JSON.stringify({ user: "one", id: "analysis-123" }));
  const result = await loader.loadProcurementSsr(token, "", preference);
  assert.equal(seen.authorization, "Bearer " + token);
  assert.equal(seen.path, "/tools/procurement/workspace?view=summary&analysis_id=analysis-123");
  assert.equal(result.displaySession.access_token, "");
  assert.equal(result.displaySession.user_id, "one");
  assert.equal(result.fingerprint.length, 64);
  assert.doesNotMatch(JSON.stringify(result), new RegExp(token.replaceAll(".", "\\.")));
  await loader.loadProcurementSsr(token, "explicit", preference);
  assert.match(seen.path, /analysis_id=explicit$/);
});

test("denied, incomplete and failed reads never produce SSR data", async () => {
  for (const read of [
    async () => new Response("denied", { status: 403 }),
    async () => Response.json({ ok: true, summary: { requires_full: true } }),
    async () => { throw Error("offline"); },
  ]) {
    const { loadProcurementSsr } = load("../src/lib/procurementSsrLoader.ts", {
      "@/lib/procurementPreference": preferences, "@/lib/workspaceReadProxy": { workspaceRead: read },
    });
    assert.equal(await loadProcurementSsr(tokenFor("one", "one@example.com"), ""), null);
  }
});

test("main page supplies authorized data to the interactive client and falls back without a cookie", async () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  let cookie = "abc.def.ghi";
  let calls = 0;
  const page = load("../src/app/procurement/page.tsx", {
    "next/headers": { cookies: async () => ({ get: name => name.includes("procurement") && !name.includes("analysis") && cookie ? { value: cookie } : undefined }) },
    "@/lib/procurementSsrSession": sessions,
    "@/lib/procurementPreference": preferences,
    "@/lib/procurementSsrLoader": { loadProcurementSsr: async () => { calls++; return { data: { summary: { parts: [] } }, fingerprint: "hash", displaySession: {} }; } },
    "./ProcurementPageClient": { __esModule: true, default: props => React.createElement("div", null, props.initial ? props.initial.fingerprint : "fallback") },
  }).default;
  assert.match(renderToStaticMarkup(await page({ searchParams: Promise.resolve({}) })), /hash/);
  cookie = "";
  assert.match(renderToStaticMarkup(await page({ searchParams: Promise.resolve({}) })), /fallback/);
  assert.equal(calls, 1);
});

test("session endpoint rejects unverified requests and clears both cookies", async () => {
  const cookies = [];
  const NextResponse = { json(body, init = {}) {
    const response = Response.json(body, init);
    response.cookies = { set: (...args) => cookies.push(args) };
    return response;
  } };
  let calls = 0, accepted = false;
  const route = load("../src/app/api/procurement-ssr-session/route.ts", {
    "next/server": { NextResponse }, "@/lib/procurementSsrSession": sessions,
    "@/lib/workspaceReadProxy": { workspaceRead: async () => {
      calls++;
      return Response.json(accepted ? { ok: true, user_id: "user" } : {}, { status: accepted ? 200 : 401 });
    } },
  });
  const request = origin => new Request("https://app.example/api/test", {
    method: "POST", headers: { host: "app.example", origin, authorization: "Bearer abc.def.ghi", "sec-fetch-site": "same-origin" },
  });
  assert.equal((await route.POST(request("https://evil.example"))).status, 403);
  assert.equal(calls, 0);
  assert.equal((await route.POST(request("https://app.example"))).status, 401);
  assert.equal(cookies.length, 0);
  accepted = true;
  assert.equal((await route.POST(request("https://app.example"))).status, 200);
  assert.equal(cookies[0][1], "abc.def.ghi");
  assert.equal(cookies[0][2].httpOnly, true);
  assert.equal((await route.DELETE(request("https://app.example"))).status, 200);
  assert.equal(cookies.at(-1)[2].maxAge, 0);
  assert.equal(cookies.at(-2)[2].maxAge, 0);
});

test("the main interactive summary renders its first 25 rows before hydration", () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const summary = load("../src/components/ProcurementSummary.tsx", {
    "@/lib/workbenchEvidence": { formatPlanMoney: String },
    "@/lib/display": { userFacingLabel: (value, fallback) => value || fallback },
  });
  const client = load("../src/app/procurement/ProcurementPageClient.tsx", {
    "next/navigation": { useRouter: () => ({}), useSearchParams: () => new URLSearchParams() },
    "@/components/Shell": { Shell: ({ children }) => React.createElement("main", null, children) },
    "@/components/ProcurementSummary": summary,
    "@/components/GapBanner": { EvidenceNotice: () => null, LoadingCard: () => null },
    "@/components/PageHeader": { PageHeader: () => null, PrimaryLink: () => null, SecondaryLink: () => null },
    "@/lib/api": {}, "@/lib/procurementNavigation": {}, "@/lib/session": { useRequireSession: () => null },
    "@/components/WorkspaceSessionProvider": { useWorkspaceSession: () => ({ initialized: false }) },
    "@/lib/procurementSsrClient": {}, "@/lib/workspaceReady": {}, "@/lib/releaseTiming": { useReleaseTiming: () => {} },
    "@/lib/routes": { PAGE_META: { procurement: {} } },
  }).default;
  const parts = Array.from({ length: 30 }, (_, i) => ({ mpn: "PART-" + i, quantity: 1 }));
  const html = renderToStaticMarkup(React.createElement(client, { initial: {
    data: { ok: true, analysis_id: "analysis", reports: [], summary: { parts, plans: {} } },
    displaySession: { access_token: "", email: "test@example.com", workspace: "Workspace", plan: "Loading", mode: "session" },
    fingerprint: "hash", needsCookie: false,
  } }));
  assert.match(html, /PART-24/);
  assert.doesNotMatch(html, /PART-25/);
  assert.match(html, /View offers \/ Record quote/);
  assert.match(html, /Next/);
});
