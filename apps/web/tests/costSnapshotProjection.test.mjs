import test from "node:test";
import assert from "node:assert/strict";
import { projectSavedCost } from "../src/lib/costSnapshotProjection.ts";

const row = {
  "Part Number": "ABC", Manufacturer: "Maker", "Price Source": "DigiKey",
  "Price Evidence": "Supplier Snapshot", "Quantity per Build": 2, "Unit Price": 1,
  Currency: "USD", "All Verified Offers": [
    { distributor: "DigiKey", currency: "USD", unit_price: 1, price_break_quantity: 1 },
    { distributor: "DigiKey", currency: "USD", unit_price: 0.8, price_break_quantity: 200 },
  ],
};
test("projects applicable tiers and validates the recorded baseline", () => {
  assert.equal(projectSavedCost([row], 100, 50, 100, "USD"), 160);
  assert.equal(projectSavedCost([row], 100, 50, 99, "USD"), null);
});
test("counts duplicate MPN demand and pack surplus once", () => {
  const packed = { ...row, "Quantity per Build": 1, "All Verified Offers": [
    { distributor: "DigiKey", currency: "USD", unit_price: 1, price_break_quantity: 1, pack_quantity: 10 },
  ] };
  assert.equal(projectSavedCost([packed, packed], 6, 3, 10, "USD"), 20);
});
test("does not project unverified or mixed-currency quotes", () => {
  assert.equal(projectSavedCost([{ ...row, "Price Evidence": "User-entered price" }], 100, 50, 100, "USD"), null);
  assert.equal(projectSavedCost([row], 100, 50, 100, "EUR"), null);
});
test("projects the priced subset while unpriced lines await repricing", () => {
  const unpriced = { ...row, "Part Number": "OTHER", "Unit Price": null, Currency: "" };
  assert.equal(projectSavedCost([row, unpriced], 100, 50, 100, "USD"), 160);
});
