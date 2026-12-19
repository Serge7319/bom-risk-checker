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

test("compares exact baskets and counts only selected supplier lines", async () => {
  const { buyingVendorSplit, compareBuyingPlans, hasAlternateExecutableOffers, formatBuyingPlanDelta } =
    await import("../src/lib/buyingStrategies.ts");
  const limited = [
    { key: "A", eligible: true, options: [offer("Digi-Key", 10, 8)] },
    { key: "B", eligible: true, options: [offer("Mouser", 9, 4)] },
    { key: "C", eligible: false, options: [offer("Newark", 1, 1)] },
  ];
  const baseline = buildBuyingPlan(limited, "low-cost");
  const fast = buildBuyingPlan(limited, "fastest");
  assert.deepEqual(buyingVendorSplit(baseline), ["1 DigiKey", "1 Mouser"]);
  assert.equal(compareBuyingPlans(fast, baseline).sameBasket, true);
  assert.equal(hasAlternateExecutableOffers(limited, baseline), false);
  assert.equal(formatBuyingPlanDelta(compareBuyingPlans(fast, baseline)), "$0.00 · 0 wks lead time");
});

test("reports cost and max-lead deltas and detects distinct offers at the same vendor", async () => {
  const { compareBuyingPlans, hasAlternateExecutableOffers, formatBuyingPlanDelta } =
    await import("../src/lib/buyingStrategies.ts");
  const rows = [{ key: "A", eligible: true, options: [offer("DigiKey", 10, 4), offer("DigiKey", 10.04, 2)] }];
  const baseline = buildBuyingPlan(rows, "low-cost");
  const fast = buildBuyingPlan(rows, "fastest");
  const delta = compareBuyingPlans(fast, baseline);
  assert.equal(delta.sameBasket, false);
  assert.equal(formatBuyingPlanDelta(delta), "+$0.04 · -2 wks lead time");
  assert.equal(hasAlternateExecutableOffers(rows, baseline), true);
});

test("does not claim a basket or lead delta when coverage or evidence differs", async () => {
  const { compareBuyingPlans, formatBuyingPlanDelta } = await import("../src/lib/buyingStrategies.ts");
  const baseline = buildBuyingPlan([{ key: "A", eligible: true, options: [offer("DigiKey", 10, 4)] }], "low-cost");
  const other = buildBuyingPlan([{ key: "B", eligible: true, options: [offer("DigiKey", 10, 4)] }], "fastest");
  assert.equal(compareBuyingPlans(other, baseline).sameBasket, false);
  assert.equal(compareBuyingPlans(other, baseline).costDeltas, null);
  const unknown = buildBuyingPlan([{ key: "A", eligible: true, options: [offer("DigiKey", 10, null, { leadTimeVerified: false })] }], "fastest");
  assert.match(formatBuyingPlanDelta(compareBuyingPlans(unknown, baseline)), /Lead-time delta unverified/);
  const euro = buildBuyingPlan([{ key: "A", eligible: true, options: [offer("DigiKey", 10, 4, { currency: "EUR" })] }], "fastest");
  assert.equal(compareBuyingPlans(euro, baseline).costDeltas, null);
  const empty = buildBuyingPlan([], "low-cost");
  assert.equal(compareBuyingPlans(empty, empty).sameBasket, false);
});

test("vendor switches identify distinct distributors across spellings", async () => {
  const { vendorSwitch } = await import("../src/lib/buyingStrategies.ts");
  assert.equal(vendorSwitch("Digi-Key Electronics", "DigiKey"), null);
  assert.equal(vendorSwitch(null, "Mouser"), null);
  assert.deepEqual(vendorSwitch("DigiKey", "Mouser Electronics"), { from: "DigiKey", to: "Mouser" });
});
