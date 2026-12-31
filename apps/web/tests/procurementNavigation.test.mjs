import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import ts from "typescript";

function loadNavigation() {
  const calls = [];
  const cache = new Map();
  const source = readFileSync(new URL("../src/lib/procurementNavigation.ts", import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const exports = {};
  const dependencies = {
    "@/lib/api": {
      listProcurementAnalyses: async token => { calls.push(["reports", token]); return { reports: [{ id: "a" }, { id: "b" }] }; },
      fetchProcurement: async (token, id) => { calls.push(["plan", token, id]); },
    },
    "@/lib/queryCache": { cachedQuery: (token, path) => cache.get(token + path) },
    "@/lib/session": { readLastAnalysis: session => ({ analysis_id: session.last }) },
  };
  runInNewContext(js, { exports, require: name => dependencies[name] });
  return { ...exports, calls, cache };
}

test("sidebar restores the last valid plan within the same session and workspace", async () => {
  const nav = loadNavigation();
  const session = { access_token: "a", workspace: "one", last: "a" };
  const reports = [{ id: "a" }, { id: "b" }];
  nav.rememberProcurementAnalysis(session, "b");
  assert.equal(nav.defaultProcurementAnalysis(session, reports), "b");
  assert.equal(nav.defaultProcurementAnalysis({ ...session, access_token: "other" }, reports), "a");
  assert.equal(nav.defaultProcurementAnalysis({ ...session, workspace: "two" }, reports), "a");
  assert.equal(nav.defaultProcurementAnalysis(session, [{ id: "a" }]), "a");
  assert.equal(nav.defaultProcurementAnalysis(session, reports, "a"), "a");
  await nav.warmDefaultProcurement(session);
  assert.deepEqual(JSON.parse(JSON.stringify(nav.calls)), [["reports", "a"], ["plan", "a", "b"]]);
});

test("cached plans are scoped to the current access token and analysis", () => {
  const nav = loadNavigation();
  nav.cache.set("a/tools/procurement?analysis_id=b", { parts: [1] });
  assert.equal(nav.cachedProcurementAnalysis({ access_token: "a" }, "b").parts[0], 1);
  assert.equal(nav.cachedProcurementAnalysis({ access_token: "other" }, "b"), undefined);
  assert.equal(nav.cachedProcurementAnalysis({ access_token: "a" }, "c"), undefined);
});
