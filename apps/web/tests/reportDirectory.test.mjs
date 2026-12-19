import test from "node:test";
import assert from "node:assert/strict";
import { groupDirectory, matchesDirectory, riskStatus, formatDirectoryCost, runTitle } from "../src/lib/reportDirectory.ts";

const run = (extra = {}) => ({ id: "a", project_id: "p", project_name: "Project", bom_id: "b",
  bom_name: "Board", revision: "A", created_at: "2026-01-01", total_parts: 2,
  priced_lines: 1, total_cost: 0.14, ...extra });

test("directory chooses the latest revision even when an older revision was rerun", () => {
  const groups = groupDirectory([
    run({ id: "old-rerun", revision_created_at: "2026-01-01", created_at: "2026-04-01" }),
    run({ id: "new", revision: "B", revision_created_at: "2026-02-01", created_at: "2026-02-01" }),
    run({ id: "other", project_id: "q" }),
  ]);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].latest.id, "new");
  assert.equal(groups[0].runs.length, 2);
});

test("search, risk, display names and partial cents remain explicit", () => {
  const r = run({ mpns: ["ABC-123"], high_risk_count: 2, display_name: "Review A" });
  assert.equal(matchesDirectory(r, "abc-123"), true);
  assert.equal(matchesDirectory(r, "absent"), false);
  assert.equal(riskStatus(r), "High risk");
  assert.equal(riskStatus(run()), "Needs verification");
  assert.equal(runTitle(r), "Review A");
  assert.equal(formatDirectoryCost(r), "$0.14");
  assert.equal(formatDirectoryCost(run({ total_cost: null })), "—");
});

test("export-ready filtering includes unscored exportable runs and excludes empty reports", async () => {
  const { isExportableReport } = await import("../src/lib/reportDirectory.ts");
  const runs = [run({ exportable: true, health_score: null }), run({ exportable: true }), run({ exportable: false })];
  assert.equal(runs.filter(isExportableReport).length, 2);
});

test("ready summary and filter use the same latest exportable run per BOM", async () => {
  const { currentExportableRunIds } = await import("../src/lib/reportDirectory.ts");
  const runs = [
    run({ id: "new", exportable: true, created_at: "2026-02-01" }),
    run({ id: "old", exportable: true, created_at: "2026-01-01" }),
    run({ id: "other", bom_id: "other", exportable: false }),
  ];
  const ids = currentExportableRunIds(runs);
  assert.deepEqual([...ids], ["new"]);
  assert.equal(runs.filter(r => ids.has(r.id)).length, ids.size);
});
