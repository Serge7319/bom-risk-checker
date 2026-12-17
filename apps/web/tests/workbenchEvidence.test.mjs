import test from "node:test";
import assert from "node:assert/strict";
import { bestBlockerMitigation, formatLeadWeeks, formatPlanMoney, offerEvidenceState, verifiedScenarioCapacity, mitigationRationale, rankSupplyDiscovery, mitigationGapReason } from "../src/lib/workbenchEvidence.ts";

const offer = { exact: true, price: 12.68, currency: "USD", priceVerified: true,
  stock: 500, stockVerified: true, purchaseQuantity: 100, expired: false };

test("unresolved mitigations explain supplier and qualification gaps", () => {
  assert.match(mitigationGapReason({ supplier_diagnostics: [{ supplier: "DigiKey", reason: "rate_limited" }] }), /DigiKey 429/);
  assert.match(mitigationGapReason({ candidate_diagnostics: [{ reason: "stock_verified; qualification_required" }] }), /fit needs verification/);
  assert.match(mitigationGapReason({}), /No qualifying stocked alternate/);
});

test("only verified sufficient stock can be executable", () => {
  assert.equal(offerEvidenceState(offer), "executable");
  assert.equal(offerEvidenceState({ ...offer, price: 8.15, stock: null }), "quote-only");
  assert.equal(offerEvidenceState({ ...offer, stock: 0 }), "unavailable");
  assert.equal(offerEvidenceState({ ...offer, stock: 99 }), "quote-only");
  assert.equal(offerEvidenceState({ ...offer, stockVerified: false }), "quote-only");
  assert.equal(offerEvidenceState({ ...offer, expired: true }), "quote-only");
  assert.equal(offerEvidenceState({ ...offer, exact: false }), "quote-only");
});
test("whole-BOM capacity is limited by every line and unresolved evidence", () => {
  const line = { available: 1000, quantityPerBuild: 2, verified: true, lifecycleRisk: false, replacement: false };
  assert.equal(verifiedScenarioCapacity([line, { ...line, available: 36 }], 500), 18);
  assert.equal(verifiedScenarioCapacity([line, { ...line, verified: false }], 500), 0);
  assert.equal(verifiedScenarioCapacity([line, { ...line, lifecycleRisk: true }], 500), 0);
  assert.equal(verifiedScenarioCapacity([line, { ...line, lifecycleRisk: true, replacement: true }], 500), 500);
});
test("partial mitigation never claims the target is supported", () => {
  const rationale = mitigationRationale({ mpn: "ALT", original: "ORIG", target: 500,
    supported: 18, stock: 18, required: 500, scenario: "primary outage", manual: false });
  assert.match(rationale, /18 of 500 builds/);
  assert.match(rationale, /482 units short/);
  assert.match(rationale, /does not approve/);
});
test("formatting rounds display values", () => {
  assert.equal(formatLeadWeeks(260 / 7), "37.1 weeks");
  assert.equal(formatLeadWeeks(null), "Not reported");
  assert.equal(formatPlanMoney(5547.459, "USD"), "USD 5,547.46");
});
test("discovery prioritizes blockers, skips covered approvals and caps searches", () => {
  const line = { stock: 0, quantityPerBuild: 2, required: 100, lifecycleRisk: false,
    needsDiscovery: true, hasSufficientApprovedAlternate: false };
  const result = rankSupplyDiscovery([
    { ...line, key: "partial", stock: 30 }, { ...line, key: "blocked" },
    { ...line, key: "approved", hasSufficientApprovedAlternate: true },
    { ...line, key: "covered", needsDiscovery: false },
  ], 1);
  assert.deepEqual(result.map(item => item.key), ["blocked"]);
});

test("discovery covers the whole BOM and resumes unsearched lines first", () => {
  const line = { stock: 0, quantityPerBuild: 1, required: 100, lifecycleRisk: false,
    needsDiscovery: true, hasSufficientApprovedAlternate: false };
  const lines = Array.from({ length: 100 }, (_, index) => ({ ...line, key: String(index),
    discoveryAttemptedAt: index < 15 ? "2026-12-17T10:00:00Z" : "" }));
  const ranked = rankSupplyDiscovery(lines);
  assert.equal(ranked.length, 100);
  assert.ok(!ranked[0].discoveryAttemptedAt);
  assert.ok(ranked[99].discoveryAttemptedAt);
});

test("auto-selection retains useful partial mitigations without requiring full coverage", () => {
  const options = [{ stock: 20, leadWeeks: 2, unitPrice: 1 }, { stock: 40, leadWeeks: 4, unitPrice: 2 }];
  assert.equal(bestBlockerMitigation(options, 2, 100, 0, false).stock, 40);
  assert.equal(bestBlockerMitigation(options, 2, 100, 50, false), undefined);
  assert.equal(bestBlockerMitigation(options, 2, 100, 50, true).stock, 40);
});
