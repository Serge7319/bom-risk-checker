import type Stripe from "https://esm.sh/stripe@16.12.0?target=deno";

type Database = {
  rpc: (name: string, args: Record<string, unknown>) => PromiseLike<{ data: unknown; error: unknown }>;
};

// Checkout already applies the coupon for new annual subscriptions. Portal
// changes and annual renewals receive a credit note on their paid invoice.
export async function reconcileAnnualInvoiceReportCredit(
  event: Stripe.Event, stripe: Stripe, db: Database, annualPrices: Set<string>,
) {
  if (event.type !== "invoice.paid") return;
  const invoice = event.data.object as Stripe.Invoice;
  if (!["subscription_update", "subscription_cycle"].includes(invoice.billing_reason || "") ||
      invoice.currency !== "usd" || invoice.amount_paid < 4900 || invoice.paid_out_of_band) return;
  const subscriptionId = typeof invoice.subscription === "string" ? invoice.subscription : invoice.subscription?.id;
  const customerId = typeof invoice.customer === "string" ? invoice.customer : invoice.customer?.id;
  if (!subscriptionId || !customerId || !invoice.id || !invoice.status_transitions?.paid_at) return;
  // Require a full-year price line. Short prorations and add-ons do not qualify.
  const annualLine = invoice.lines.data.some(line =>
    (!line.proration || line.period.end - line.period.start >= 330 * 86400) &&
    line.amount > 0 && Boolean(line.price?.id && annualPrices.has(line.price.id)));
  if (!annualLine) return;
  const subscription = await stripe.subscriptions.retrieve(subscriptionId);
  const subscriptionCustomer = typeof subscription.customer === "string" ? subscription.customer : subscription.customer.id;
  const userId = String(subscription.metadata?.user_id || "");
  if (subscriptionCustomer !== customerId || !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(userId)) return;
  const { data: creditId, error } = await db.rpc("cadivor_reserve_invoice_report_credit", {
    p_user_id: userId, p_invoice_id: invoice.id,
    p_paid_at: new Date(invoice.status_transitions.paid_at * 1000).toISOString(),
  });
  if (error) throw new Error("Annual report fee credit could not be reserved.");
  if (typeof creditId !== "string") return;
  // Check the invoice for a prior credit note as well as using Stripe's
  // idempotency key, which can expire before a webhook is replayed.
  const notes = await stripe.creditNotes.list({ invoice: invoice.id, limit: 100 });
  if (notes.has_more) throw new Error("Annual invoice credit notes require review.");
  const prior = notes.data.find(note => note.metadata?.cadivor_report_credit_id === creditId);
  if (prior && prior.status !== "issued") throw new Error("Annual report credit note was voided.");
  if (!prior) {
    const paymentIntent = typeof invoice.payment_intent === "string" ? invoice.payment_intent : invoice.payment_intent?.id;
    await stripe.creditNotes.create({
      invoice: invoice.id, amount: 4900, reason: "order_change",
      ...(paymentIntent ? { refund_amount: 4900 } : { credit_amount: 4900 }),
      metadata: { cadivor_report_credit_id: creditId },
    }, { idempotencyKey: `cadivor_annual_invoice_${invoice.id}` });
  }
  const finished = await db.rpc("cadivor_finish_report_fee_credit", {
    p_credit_id: creditId, p_user_id: userId, p_session_id: invoice.id, p_redeem: true,
  });
  if (finished.error || finished.data !== true) throw new Error("Annual report credit reconciliation failed.");
}
