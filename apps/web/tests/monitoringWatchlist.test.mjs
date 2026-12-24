import test from "node:test";
import assert from "node:assert/strict";
import { formatLastChecked } from "../src/lib/monitoringWatchlist.ts";

test("last checked distinguishes missing, recent and older checks", () => {
  const now = Date.parse("2026-12-24T12:00:00Z");
  assert.equal(formatLastChecked(null, now), "Never");
  assert.equal(formatLastChecked("invalid", now), "Never");
  assert.equal(formatLastChecked("2026-12-24T12:00:00Z", now), "Just now");
  assert.equal(formatLastChecked("2026-12-24T10:00:00Z", now), "2h ago");
  assert.equal(formatLastChecked("2026-12-22T12:00:00Z", now), "2d ago");
});
