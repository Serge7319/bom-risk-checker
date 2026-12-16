import test from "node:test";
import assert from "node:assert/strict";
import { buildBuyingPlan } from "../src/lib/buyingStrategies.ts";

const offer = (supplier, price, lead, extra = {}) => ({
  supplier, currency: "USD", extendedPrice: price, purchaseQuantity: 10,
  stock: 100, stockVerified: true, verified: true, leadTimeWeeks: lead,
  leadTimeVerified: true, ...extra,
});
const lines = [
  { key: "A", eligible: true, options: [offer("DigiKey", 10, 8), offer("Mouser", 12, 2)] },
  { key: "B", eligible: true, options: [offer("Newark", 9, 4), offer("Mouser", 11, 3)] },
];

test("cost, delivery and consolidation produce different baskets", () => {
  assert.equal(buildBuyingPlan(lines, "low-cost").totals.USD, 19);
  const fast = buildBuyingPlan(lines, "fastest");
  assert.equal(fast.maxLead, 3);
  assert.equal(fast.suppliers, 1);
  const single = buildBuyingPlan(lines, "single-po");
  assert.equal(single.suppliers, 1);
  assert.equal(single.totals.USD, 23);
});
test("unknown or insufficient stock cannot make a line ready", () => {
  const plan = buildBuyingPlan([{ key: "A", eligible: true, options: [
    offer("DigiKey", 1, 1, { stock: 2 }), offer("Mouser", 1, 1, { stockVerified: false }),
  ] }, { key: "B", eligible: false, options: [offer("Newark", 1, 1)] }], "low-cost");
  assert.equal(plan.ready, 0);
});
test("unknown lead times remain unknown and currencies are not mixed", () => {
  const plan = buildBuyingPlan([{ key: "A", eligible: true, options: [
    offer("DigiKey", 5, null, { leadTimeVerified: false }),
  ] }, { key: "B", eligible: true, options: [offer("Newark", 8, 1, { currency: "EUR" })] }], "fastest");
  assert.equal(plan.ready, 2);
  assert.equal(plan.leadComplete, false);
  assert.equal(plan.totals.USD, 5);
  assert.equal(plan.totals.EUR, 8);
});

test("an obsolete original becomes ready through a stocked approved EDR alternate", () => {
  const alternate = offer("DigiKey", 12, 2, {
    isApprovedAlternate: true, approvedAlternateMpn: "ALT-1", approvedDecisionId: "edr-1",
  });
  for (const strategy of ["low-cost", "fastest", "resilient", "single-po"]) {
    const plan = buildBuyingPlan([{ key: "OBSOLETE-1", eligible: false, options: [
      offer("Mouser", 1, 1), alternate,
    ] }], strategy);
    assert.equal(plan.ready, 1);
    assert.equal(plan.offers.get("OBSOLETE-1").approvedAlternateMpn, "ALT-1");
    assert.equal(plan.totals.USD, 12);
  }
});

test("risk override permits the original only with usable stock and price", () => {
  const original = offer("DigiKey", 10, 2);
  assert.equal(buildBuyingPlan([{ key: "A", eligible: false, options: [original] }], "resilient").ready, 0);
  assert.equal(buildBuyingPlan([{ key: "A", eligible: false, riskOverride: true, options: [original] }], "resilient").ready, 1);
  assert.equal(buildBuyingPlan([{ key: "A", eligible: false, riskOverride: true,
    options: [{ ...original, stockVerified: false }] }], "resilient").ready, 0);
  assert.equal(buildBuyingPlan([{ key: "A", eligible: false,
    options: [{ ...original, isApprovedAlternate: true, approvedAlternateMpn: "ALT" }] }], "resilient").ready, 0);
});
