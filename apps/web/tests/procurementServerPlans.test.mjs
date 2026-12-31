import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { buildBuyingPlan, restoreCatalogPlan } from "../src/lib/buyingStrategies.ts";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const offer = (supplier, price, lead, extra = {}) => ({
  supplier, offered_mpn: "A", offered_manufacturer: "Maker", currency: "USD", unit_price: price,
  stock: 100, stock_verified: true, price_verified: true, lead_time_weeks: lead,
  lead_time_verified: true, ...extra,
});
test("saved server selections agree with the interactive planner", () => {
  const parts = [
    { mpn: "A", manufacturer: "Maker", quantity: 3, lifecycle: "Active", supplier_offers: [
      offer("DigiKey", 5, 8, { pack_quantity: 5, price_breaks: [
        { quantity: 1, unit_price: 5 }, { quantity: 5, unit_price: 2 },
      ] }), offer("Mouser", 3, 1),
    ] },
    { mpn: "B", manufacturer: "Maker", quantity: 1, lifecycle: "Active", supplier_offers: [
      offer("Newark", 4, 3, { offered_mpn: "B", currency: "EUR" }),
      offer("Mouser", 2, 7, { offered_mpn: "B" }),
      offer("DigiKey", 1, 1, { offered_mpn: "B", stock_verified: false, evidence_class: "saved" }),
    ] },
    { mpn: "C", manufacturer: "Maker", quantity: 1, lifecycle: "Obsolete",
      supplier_offers: [offer("Mouser", 1, 1, { offered_mpn: "C" })] },
  ];
  const py = spawnSync("python", ["-c", "import json,sys; from apps.api.procurement_planning import _options,catalog_default_plans; p=json.load(sys.stdin); print(json.dumps({'options':[_options(x) for x in p], 'plans':catalog_default_plans(p)}))"],
    { cwd: root, input: JSON.stringify(parts), encoding: "utf8" });
  assert.equal(py.status, 0, py.stderr);
  const { options, plans } = JSON.parse(py.stdout);
  const lines = parts.map((p, i) => ({ key: p.mpn, eligible: p.lifecycle === "Active", options: options[i] }));
  for (const strategy of ["low-cost", "fastest", "resilient"]) {
    const expected = buildBuyingPlan(lines, strategy);
    const restored = restoreCatalogPlan(lines, strategy, plans[strategy]);
    assert.ok(restored);
    assert.deepEqual(restored, expected);
    const stale = structuredClone(plans[strategy]);
    stale[0].currency = "XXX";
    assert.equal(restoreCatalogPlan(lines, strategy, stale), null);
  }
});
