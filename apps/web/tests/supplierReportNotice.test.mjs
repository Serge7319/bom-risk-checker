import test from "node:test";
import assert from "node:assert/strict";
import { supplierReportNotice } from "../src/lib/supplierReportNotice.ts";

const now = Date.parse("2026-12-30T12:00:00Z");
test("historical deferrals never imply an active cooldown", () => {
  assert.deepEqual(supplierReportNotice("2026-12-30T11:00:00Z", 12, now), { kind: "incomplete", until: null });
  assert.deepEqual(supplierReportNotice(undefined, 1, now), { kind: "incomplete", until: null });
  assert.equal(supplierReportNotice("invalid", 0, now), null);
});
test("only a current explicit cooldown shows the paused state", () => {
  assert.deepEqual(supplierReportNotice("2026-12-30T13:00:00Z", 0, now),
    { kind: "cooldown", until: Date.parse("2026-12-30T13:00:00Z") });
  assert.equal(supplierReportNotice("2026-12-30T12:00:00Z", 0, now), null);
});
