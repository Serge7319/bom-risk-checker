import test from "node:test";
import assert from "node:assert/strict";
import { cachedQuery, cachedRequest, invalidateWorkspaceQueries, QUERY_STALE_MS } from "../src/lib/queryCache.ts";

test("workspace queries deduplicate, retain stale data and isolate sessions", async () => {
  invalidateWorkspaceQueries();
  let calls = 0;
  let resolve;
  const fetcher = () => { calls++; return new Promise(r => { resolve = r; }); };
  const first = cachedRequest("user-a", "/reports", fetcher);
  const second = cachedRequest("user-a", "/reports", fetcher);
  assert.equal(calls, 1);
  resolve({ reports: [1] });
  await Promise.all([first, second]);
  assert.deepEqual(await cachedRequest("user-a", "/reports", fetcher), { reports: [1] });
  assert.equal(calls, 1);
  const now = Date.now;
  Date.now = () => now() + QUERY_STALE_MS + 1;
  try {
    assert.deepEqual(cachedQuery("user-a", "/reports"), { reports: [1] });
    const refresh = cachedRequest("user-a", "/reports", fetcher);
    assert.equal(calls, 2);
    assert.deepEqual(cachedQuery("user-a", "/reports"), { reports: [1] });
    resolve({ reports: [2] });
    await refresh;
  } finally { Date.now = now; }
  assert.equal(cachedQuery("user-b", "/reports"), undefined);
});

test("invalidated in-flight requests cannot repopulate the cache", async () => {
  let resolve;
  const pending = cachedRequest("user-b", "/reports", () => new Promise(r => { resolve = r; }));
  invalidateWorkspaceQueries();
  resolve("old");
  await pending;
  assert.equal(cachedQuery("user-b", "/reports"), undefined);
});
