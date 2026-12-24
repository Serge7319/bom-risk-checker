import test from "node:test";
import assert from "node:assert/strict";
import { formatLeadWeeks } from "../src/lib/workbenchEvidence.ts";
import { decisionBOMSearchHref, decisionMetrics, displayRationale, formatDelta, netDecisionImpact } from "../src/lib/decisionDirectory.ts";

test("unlinked decisions search Reports by the original MPN", () => {
  assert.equal(decisionBOMSearchHref(" LM358N "), "/reports?search=LM358N");
  assert.equal(decisionBOMSearchHref("A/B + C"), "/reports?search=A%2FB%20%2B%20C");
  assert.equal(decisionBOMSearchHref(null), "/reports");
});

const side = (price, currency = "USD") => ({
  supplier_data_verified: true, unit_price: price, unit_price_currency: currency,
});
const record = (a = side(5), b = side(1.45), extra = {}) => ({
  decision: "approve_alternate", part_b: "NEW", comparison_snapshot: {
    supplier_evidence: { part_a: a, part_b: b },
  }, ...extra,
});

test("metrics use verified comparable evidence and preserve lead and compliance", () => {
  const metrics = decisionMetrics(record({ ...side(5), lead_time_weeks: 28 }, {
    ...side(1.45), total_market_stock: 204892, lead_time_evidence: [{ weeks: 4 }],
    compliance_evidence: { rohs: { reported_value: "Compliant" }, reach: { reported_value: "Compliant" } },
  }));
  assert.equal(formatDelta(metrics.delta), "-$3.55");
  assert.ok(Math.abs(metrics.delta.percent + 71) < 0.001);
  assert.equal(metrics.stock, 204892);
  assert.equal(metrics.lead, 4);
  assert.equal(metrics.baselineLead, 28);
  assert.deepEqual(metrics.compliance, ["RoHS ✓", "REACH ✓"]);
});

test("unverified, mixed-currency and unavailable quantity prices do not create deltas", () => {
  assert.equal(decisionMetrics(record(side(5), { unit_price: 1, currency: "USD" })).delta, null);
  assert.equal(decisionMetrics(record(side(5), side(1, "EUR"))).delta, null);
  assert.equal(decisionMetrics(record(side(5), {
    ...side(1), supplier_offers: [{ unit_price: 1, currency: "USD", price_break_quantity: 100 }],
  })).delta, null);
});

test("select primary candidate and total approvals separately by currency", () => {
  const primary = record().comparison_snapshot;
  const other = record(side(10), side(2)).comparison_snapshot;
  const multi = record(undefined, undefined, { comparison_snapshot: {
    candidate_snapshots: [{ ...other, part_b: "BACKUP" }, { ...primary, part_b: "NEW" }],
  } });
  const result = netDecisionImpact([multi, record(side(5, "EUR"), side(3, "EUR")), record(undefined, undefined, { decision: "hold_for_review" })]);
  assert.equal(result.comparable, 2);
  assert.deepEqual(result.totals.map(formatDelta), ["-$3.55", "-EUR 2.00"]);
});

test("hide only the known generated evidence dump and retain reviewer text", () => {
  assert.equal(displayRationale("Compared NEW with original OLD using power parameters. Current evidence reports match; confirm datasheet, footprint, and system compatibility before release."), "");
  assert.equal(displayRationale("Reviewed the footprint. Approved for the next build."), "Reviewed the footprint. Approved for the next build.");
});


test("compliance labels are concise and preserve unknown or conflicting evidence", () => {
  const metrics = decisionMetrics(record(side(5), {
    ...side(1), compliance_evidence: {
      rohs: { reported_value: "Supplier reports RoHS compliant" },
      reach: { reported_value: "Supplier reports REACH unaffected", partial: true },
    },
  }));
  assert.deepEqual(metrics.compliance, ["RoHS ✓", "REACH Unknown"]);
  assert.deepEqual(decisionMetrics(record(side(5), {
    ...side(1), compliance_evidence: {
      rohs: { reported_value: "Compliant" }, reach: { reported_value: "Supplier reports REACH unaffected" },
    },
  })).compliance, ["RoHS ✓", "REACH ✓"]);
  assert.deepEqual(decisionMetrics(record(side(5), {
    ...side(1), compliance_evidence: { rohs: { reported_value: "Compliant" } },
  })).compliance, ["RoHS ✓", "REACH Unknown"]);
  assert.equal(displayRationale("Review the decision record for comparison evidence."), "");
});

test("lead time formatter rounds saved week values to one decimal", () => {
  assert.equal(formatLeadWeeks(62.142857142857146), "62.1 weeks");
  assert.equal(formatLeadWeeks(30), "30 weeks");
});


test("currency deltas display two decimal places without negative zero", () => {
  assert.equal(formatDelta({ amount: 1.01 - 1.02, currency: "USD", percent: null }), "-$0.01");
  assert.equal(formatDelta({ amount: 0.01, currency: "USD", percent: null }), "+$0.01");
  assert.equal(formatDelta({ amount: -0.001, currency: "USD", percent: null }), "$0.00");
  assert.equal(formatDelta({ amount: 0, currency: "USD", percent: null }), "$0.00");
});
