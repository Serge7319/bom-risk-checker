import test from "node:test";
import assert from "node:assert/strict";
import { approvedEdrOffers, hasScopedRiskOverride } from "../src/lib/edrBuyingEvidence.ts";
import { buildBuyingPlan } from "../src/lib/buyingStrategies.ts";

const now = Date.parse("2026-12-16T12:00:00Z");
const scope = { analysisId: "analysis-1", revision: "A", mpn: "OLD-1", manufacturer: "Maker A" };
const approval = {
  id: "edr-1", analysis_id: "analysis-1", revision: "A", part_a: "OLD-1", manufacturer_a: "Maker A",
  part_b: "ALT-1", manufacturer_b: "Maker B", decision: "approve_alternate",
  reviewer: "Engineer", created_at: "2026-12-16T11:00:00Z",
  validation_checks: ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"],
  comparison_snapshot: { supplier_evidence: { part_b: {
    supplier_data_verified: true, identity_status: "verified", lifecycle_status: "Active", manufacturer: "Maker B",
    supplier_offers: [{ mpn: "ALT-1", distributor: "DigiKey", unit_price: 0.5, currency: "USD",
      price_break_quantity: 10, stock: 200, lead_time_weeks: 1,
      product_url: "https://www.digikey.com/product/123", retrieved_at: "2026-12-16T10:00:00Z" }],
  } } },
};

test("scoped approved alternate resolves an obsolete line in all plans", () => {
  const offers = approvedEdrOffers([approval], scope, 100, now);
  assert.equal(offers.length, 1);
  assert.equal(offers[0].approvedAlternateMpn, "ALT-1");
  for (const strategy of ["low-cost", "fastest", "resilient"]) {
    const plan = buildBuyingPlan([{ key: "OLD-1", eligible: false, options: offers }], strategy);
    assert.equal(plan.ready, 1);
    assert.equal(plan.totals.USD, 50);
  }
});
test("other revisions, stale offers, insufficient stock and later rejections cannot qualify", () => {
  assert.equal(approvedEdrOffers([approval], { ...scope, revision: "B" }, 100, now).length, 0);
  assert.equal(approvedEdrOffers([approval], { ...scope, analysisId: "other" }, 100, now).length, 0);
  assert.equal(approvedEdrOffers([approval], scope, 201, now).length, 0);
  assert.equal(approvedEdrOffers([approval], scope, 100, now + 86400000).length, 0);
  const rejected = { ...approval, id: "edr-2", decision: "reject_alternate", created_at: "2026-12-16T11:30:00Z" };
  assert.equal(approvedEdrOffers([approval, rejected], scope, 100, now).length, 0);
});
test("risk acceptance must be explicit and scoped to the original", () => {
  const risk = { ...approval, id: "risk-1", part_b: "OLD-1", decision: "accept_residual_risk",
    rationale: "Controlled build", residual_risk: "medium" };
  assert.equal(hasScopedRiskOverride([risk], scope), true);
  assert.equal(hasScopedRiskOverride([risk], { ...scope, revision: "B" }), false);
  assert.equal(hasScopedRiskOverride([{ ...risk, residual_risk: "unknown" }], scope), false);
  assert.equal(hasScopedRiskOverride([{ ...risk, decision: "hold_for_review", created_at: "2026-12-16T11:30:00Z" }, risk], scope), false);
});

test("freshly retrieved evidence replaces the saved snapshot", () => {
  const evidence = approval.comparison_snapshot.supplier_evidence.part_b;
  const stale = { ...approval, comparison_snapshot: { supplier_evidence: { part_b: {
    ...evidence, supplier_offers: [{ ...evidence.supplier_offers[0], retrieved_at: "2026-01-01T00:00:00Z" }],
  } } } };
  assert.equal(approvedEdrOffers([stale], scope, 100, now).length, 0);
  assert.equal(approvedEdrOffers([stale], scope, 100, now, { "edr-1": { "ALT-1": evidence } }).length, 1);
  assert.equal(approvedEdrOffers([approval], scope, 100, now, {}).length, 0);
});
