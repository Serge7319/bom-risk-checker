const { test } = require("node:test");
const assert = require("node:assert/strict");
const { reconcileAnnualInvoiceReportCredit: reconcile } = require("../supabase/functions/stripe-webhook/report_fee_credit.ts");
const user = "11111111-1111-4111-8111-111111111111";
function fixture() {
  const calls = [];
  const invoice = { id: "in_123", billing_reason: "subscription_update", currency: "usd", amount_paid: 29000,
    subscription: "sub_1", customer: "cus_1", payment_intent: "pi_1", status_transitions: { paid_at: 1798146000 },
    lines: { data: [{ proration: true, amount: 29000, period: { start: 100, end: 31536100 }, price: { id: "price_annual" } }] } };
  const stripe = {
    subscriptions: { retrieve: async () => ({ customer: "cus_1", metadata: { user_id: user } }) },
    creditNotes: { list: async () => ({ data: [], has_more: false }),
      create: async (...args) => { calls.push(["note", ...args]); return { status: "issued" }; } },
  };
  const db = { rpc: async (name, args) => { calls.push([name, args]); return { data: name.includes("reserve") ? "credit_1" : true, error: null }; } };
  return { calls, invoice, stripe, db };
}
test("credits a paid annual portal switch and records the credit", async () => {
  const f = fixture();
  await reconcile({ type: "invoice.paid", data: { object: f.invoice } }, f.stripe, f.db, new Set(["price_annual"]));
  assert.equal(f.calls[0][0], "cadivor_reserve_invoice_report_credit");
  assert.equal(f.calls[1][0], "note");
  assert.equal(f.calls[1][1].amount, 4900);
  assert.equal(f.calls[1][1].refund_amount, 4900);
  assert.equal(f.calls[2][0], "cadivor_finish_report_fee_credit");
});
test("skips checkout invoices, monthly charges and mismatched customers", async () => {
  const f = fixture();
  f.invoice.billing_reason = "subscription_create";
  await reconcile({ type: "invoice.paid", data: { object: f.invoice } }, f.stripe, f.db, new Set(["price_annual"]));
  f.invoice.billing_reason = "subscription_update";
  await reconcile({ type: "invoice.paid", data: { object: f.invoice } }, f.stripe, f.db, new Set(["other"]));
  f.stripe.subscriptions.retrieve = async () => ({ customer: "cus_other", metadata: { user_id: user } });
  await reconcile({ type: "invoice.paid", data: { object: f.invoice } }, f.stripe, f.db, new Set(["price_annual"]));
  assert.equal(f.calls.length, 0);
});
test("reconciles an existing credit note without issuing another", async () => {
  const f = fixture();
  f.stripe.creditNotes.list = async () => ({ has_more: false, data: [{ status: "issued", metadata: { cadivor_report_credit_id: "credit_1" } }] });
  await reconcile({ type: "invoice.paid", data: { object: f.invoice } }, f.stripe, f.db, new Set(["price_annual"]));
  assert.equal(f.calls.length, 2);
  assert.equal(f.calls[1][0], "cadivor_finish_report_fee_credit");
});
