import { readFileSync } from "node:fs";
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { homeBootstrapScript, takeHomeBootstrap, takeHomeSummaryBootstrap } from "../src/lib/homeBootstrap.ts";

const token = (sub = "user-a", exp = Math.floor(Date.now() / 1000) + 3600) =>
  "header." + Buffer.from(JSON.stringify({ sub, exp })).toString("base64url") + ".signature";
function run(session, pathname = "/", result = { ok: true }) {
  const calls = [];
  const window = {};
  const script = homeBootstrapScript("https://api.cadivor.com", false);
  vm.runInNewContext(script, {
    location: { pathname }, window, Date, atob, performance: { mark() {} },
    localStorage: { getItem: () => session ? JSON.stringify(session) : null },
    fetch: (...args) => { calls.push(args); return Promise.resolve(result); },
  });
  return { calls, window };
}

test("only starts a scoped request for a fresh matching Home session", async () => {
  const access_token = token();
  const { calls, window } = run({ user_id: "user-a", access_token });
  assert.equal(calls.length, 2);
  assert.equal(calls[0][0], "/api/home-dashboard");
  assert.equal(calls[1][0], "/api/home-dashboard?view=summary");
  assert.equal(calls[0][1].headers.Authorization, "Bearer " + access_token);
  assert.equal(calls[0][1].redirect, "error");
  assert.equal((await window.__cadivorHomeBootstrap.response).ok, true);
  for (const [session, path] of [
    [null, "/"], [{ access_token }, "/reports"],
    [{ user_id: "user-b", access_token }, "/"],
    [{ access_token: token("user-a", 1) }, "/"],
    [{ access_token: "not-a-jwt" }, "/"],
  ]) assert.equal(run(session, path).calls.length, 0);
});

test("failed requests fall back and insecure endpoints are disabled", async () => {
  const { window } = run({ access_token: token() }, "/", { ok: false });
  assert.equal(await window.__cadivorHomeBootstrap.response, null);
  assert.equal(homeBootstrapScript("http://api.example.com", false), "");
  assert.equal(homeBootstrapScript("http://localhost:8000", false), "");
  assert.ok(homeBootstrapScript("http://localhost:8000", true));
  assert.ok(!homeBootstrapScript("https://api.example.com/</script>", false).includes("</script>"));
});

test("bootstrap is single-use, expires and cannot cross accounts", async () => {
  const response = Promise.resolve({ ok: true });
  globalThis.window = { __cadivorHomeBootstrap: { token: "a", startedAt: Date.now(), response } };
  try {
    assert.equal(takeHomeBootstrap("a"), response);
    assert.equal(takeHomeBootstrap("a"), null);
    window.__cadivorHomeBootstrap = { token: "a", startedAt: Date.now(), response };
    assert.equal(takeHomeBootstrap("b"), null);
    window.__cadivorHomeBootstrap = { token: "a", startedAt: Date.now() - 16000, response };
    assert.equal(takeHomeBootstrap("a"), null);

  } finally { delete globalThis.window; }
});


test("async bootstrap matches the inline fallback and starts only once", () => {
  const staticScript = readFileSync(new URL("../public/cadivor-home-bootstrap-v2.js", import.meta.url), "utf8");
  assert.equal(staticScript.trim(), homeBootstrapScript("https://api.cadivor.com", false).trim());
  const calls = [];
  const window = {};
  const context = {
    location: { pathname: "/" }, window, Date, atob, performance: { mark() {} },
    localStorage: { getItem: () => JSON.stringify({ access_token: token() }) },
    fetch: (...args) => { calls.push(args); return Promise.resolve({ ok: true }); },
  };
  vm.runInNewContext(staticScript, context);
  delete window.__cadivorHomeBootstrap; // The consumer may run before the async script.
  vm.runInNewContext(homeBootstrapScript("https://api.cadivor.com", false), context);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls.map(call => call[0]), ["/api/home-dashboard", "/api/home-dashboard?view=summary"]);
});

test("summary bootstrap is scoped and consumed independently", () => {
  const response = Promise.resolve({ ok: true });
  globalThis.window = { __cadivorHomeSummaryBootstrap: { token: "a", startedAt: Date.now(), response } };
  try {
    assert.equal(takeHomeSummaryBootstrap("a"), response);
    assert.equal(takeHomeSummaryBootstrap("a"), null);
    window.__cadivorHomeSummaryBootstrap = { token: "a", startedAt: Date.now(), response };
    assert.equal(takeHomeSummaryBootstrap("b"), null);
  } finally { delete globalThis.window; }
});
