import { serve } from "https://deno.land/std@0.224.0/http/server.ts";
import Stripe from "https://esm.sh/stripe@16.12.0?target=deno";
import { createClient } from "https://esm.sh/@supabase/supabase-js@2.45.4";

// New sales require the server-provisioned catalog. Existing orders retain their price IDs.
const REPORT_LIMIT = 100;
const LARGE_LIMIT = 1000;
const SMALL_LOOKUP = "cadivor_one_time_bom_49_v1";
const LARGE_LOOKUP = "cadivor_one_time_bom_249_v1";

const stripeSecret = Deno.env.get("STRIPE_SECRET_KEY");
const supabaseUrl = Deno.env.get("SUPABASE_URL");
const serviceRoleKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
if (!stripeSecret || !supabaseUrl || !serviceRoleKey) {
  throw new Error("One-time report backend configuration is incomplete.");
}

const stripe = new Stripe(stripeSecret, { apiVersion: "2024-06-20" });
const supabase = createClient(supabaseUrl, serviceRoleKey, {
  auth: { persistSession: false, autoRefreshToken: false },
});

type Action = "status" | "checkout" | "reserve" | "release" | "consume" | "admin_provision" | "refund";

function response(body: unknown, status = 200, origin = "") {
  const allowed = new Set([
    "https://app.cadivor.com",
    "https://cadivor.com",
    "https://www.cadivor.com",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
  ]);
  const corsOrigin = allowed.has(origin) ? origin : "https://app.cadivor.com";
  return Response.json(body, {
    status,
    headers: {
      "Access-Control-Allow-Origin": corsOrigin,
      "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Cache-Control": "no-store",
      "Vary": "Origin",
    },
  });
}

async function trustedBackend(req: Request, body: string): Promise<boolean> {
  const match = /^(\d{10})\.([0-9a-f]{64})$/.exec(req.headers.get("x-cadivor-internal") || "");
  if (!match || Math.abs(Date.now() / 1000 - Number(match[1])) > 60) return false;
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", encoder.encode(serviceRoleKey!),
    { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  const signature = Uint8Array.from(match[2].match(/../g)!, hex => parseInt(hex, 16));
  return await crypto.subtle.verify("HMAC", key, signature, encoder.encode(`${match[1]}.${body}`));
}

function salesEnabled(): boolean {
  const flag = String(Deno.env.get("CADIVOR_ONE_TIME_BOM_REPORT_ENABLED") || "").trim().toLowerCase();
  return !["0", "false", "no", "off"].includes(flag);
}

async function verifiedUser(req: Request) {
  const authorization = req.headers.get("authorization") || "";
  const token = authorization.replace(/^Bearer\s+/i, "").trim();
  if (!token) return { user: null, status: 401 } as const;
  const { data, error } = await supabase.auth.getUser(token);
  if (error || !data.user?.id) return { user: null, status: 401 } as const;
  const emailConfirmed = Boolean(data.user.email_confirmed_at || data.user.confirmed_at);
  if (!emailConfirmed || !data.user.email) return { user: null, status: 403 } as const;
  return { user: data.user, status: 200 } as const;
}

function largeEnabled(): boolean {
  return String(Deno.env.get("FEATURE_LARGE_ONE_TIME_TIER") || "false").toLowerCase() === "true";
}

async function catalog() {
  const { data, error } = await supabase.from("cadivor_one_time_price_catalog")
    .select("small_price_id,large_price_id,credit_coupon_id").eq("singleton", true).maybeSingle();
  if (error) throw new Error("Price catalog unavailable.");
  return data;
}

async function verifiedPrice(tier: "standard" | "large") {
  const configured = await catalog();
  if (!configured) throw new Error("Report pricing has not been provisioned.");
  const price = await stripe.prices.retrieve(tier === "large" ? configured.large_price_id : configured.small_price_id);
  if (!price.active || price.recurring || price.currency !== "usd" ||
      price.unit_amount !== (tier === "large" ? 24900 : 4900)) {
    throw new Error("Report price is not active or valid.");
  }
  return price;
}

async function provisionPrices(userId: string, token: string) {
  // The token has already been validated with getUser. Require an AAL2 super-admin.
  let claims: Record<string, unknown> = {};
  try {
    const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    claims = JSON.parse(atob(payload.padEnd(Math.ceil(payload.length / 4) * 4, "=")));
  } catch { /* fail closed */ }
  const { data: role, error: roleError } = await supabase.from("cadivor_platform_roles")
    .select("user_id").eq("user_id", userId).eq("role", "super_admin").maybeSingle();
  if (roleError || !role || claims.aal !== "aal2") return { status: 403, body: { detail: "Super-admin MFA is required." } };
  const existing = await catalog();
  if (existing) {
    await verifiedPrice("standard"); await verifiedPrice("large");
    return { status: 200, body: { ok: true, provisioned: true } };
  }
  const findPrice = async (lookup: string) => (await stripe.prices.list({ lookup_keys: [lookup], limit: 1 })).data[0];
  let small = await findPrice(SMALL_LOOKUP);
  let large = await findPrice(LARGE_LOOKUP);
  const product = await stripe.products.create({
    id: "prod_cadivor_one_time_bom_v1", name: "One-Time BOM Report",
    metadata: { cadivor_product: "single_bom_report" },
  }, { idempotencyKey: "cadivor_bom_product_v1" }).catch(async (err) => {
    if (err?.code !== "resource_already_exists") throw err;
    return await stripe.products.retrieve("prod_cadivor_one_time_bom_v1");
  });
  if (!small) small = await stripe.prices.create({
    product: product.id, currency: "usd", unit_amount: 4900, lookup_key: SMALL_LOOKUP,
    nickname: "One-Time BOM Report · 100 unique MPNs",
  }, { idempotencyKey: [SMALL_LOOKUP, "create"].join("_") });
  if (!large) large = await stripe.prices.create({
    product: product.id, currency: "usd", unit_amount: 24900, lookup_key: LARGE_LOOKUP,
    nickname: "Large BOM Report · 1,000 unique MPNs",
  }, { idempotencyKey: [LARGE_LOOKUP, "create"].join("_") });
  if (!small.active || !large.active || small.currency !== "usd" || large.currency !== "usd" ||
      small.unit_amount !== 4900 || large.unit_amount !== 24900 || small.recurring || large.recurring) {
    throw new Error("Existing Stripe prices do not match the requested catalog.");
  }
  const couponId = "cadivor_report_fee_49_v1";
  let coupon: Stripe.Coupon;
  try { coupon = await stripe.coupons.retrieve(couponId); }
  catch (err) {
    if ((err as { code?: string }).code !== "resource_missing") throw err;
    coupon = await stripe.coupons.create({ id: couponId, name: "Cadivor report fee credit",
      amount_off: 4900, currency: "usd", duration: "once" }, { idempotencyKey: [couponId, "create"].join("_") });
  }
  if (!coupon.valid || coupon.amount_off !== 4900 || coupon.currency !== "usd" || coupon.duration !== "once") {
    throw new Error("Report credit coupon is invalid.");
  }
  const { error } = await supabase.from("cadivor_one_time_price_catalog").upsert({
    singleton: true, small_price_id: small.id, large_price_id: large.id, credit_coupon_id: coupon.id,
    updated_at: new Date().toISOString(),
  });
  if (error) throw new Error("Could not save Stripe price catalog.");
  return { status: 200, body: { ok: true, provisioned: true } };
}

async function finishUnlinkedCredit(id: string, userId: string) {
  const { error, data } = await supabase.rpc("cadivor_finish_report_fee_credit", {
    p_credit_id: id, p_user_id: userId, p_session_id: null, p_redeem: false,
  });
  if (error || data !== true) throw new Error("Could not release report fee credit.");
}

function marketingAttribution(user: { user_metadata?: unknown }): Record<string, string> {
  const metadata = user.user_metadata && typeof user.user_metadata === "object"
    ? user.user_metadata as Record<string, unknown>
    : {};
  const supplied = metadata.cadivor_marketing_attribution && typeof metadata.cadivor_marketing_attribution === "object"
    ? metadata.cadivor_marketing_attribution as Record<string, unknown>
    : {};
  const result: Record<string, string> = {};
  for (const key of ["utm_source", "utm_medium", "utm_campaign", "utm_content"]) {
    const value = typeof supplied[key] === "string" ? supplied[key].trim().slice(0, 80) : "";
    if (value && !value.includes("@") && /^[\w .:+~/=-]{1,80}$/u.test(value)) result[key] = value;
  }
  return result;
}

async function existingCheckout(userId: string) {
  const { data, error } = await supabase
    .from("cadivor_one_time_bom_orders")
    .select("id,stripe_session_id")
    .eq("user_id", userId)
    .eq("status", "pending")
    .order("created_at", { ascending: false })
    .limit(10);
  if (error) throw new Error("One-time report order history is unavailable.");
  for (const order of data || []) {
    if (!order.stripe_session_id) continue;
    try {
      const session = await stripe.checkout.sessions.retrieve(order.stripe_session_id);
      if (session.status === "open" && session.url) {
        return { state: "open", url: session.url };
      }
      if (session.status === "expired") {
        await supabase
          .from("cadivor_one_time_bom_orders")
          .update({ status: "expired" })
          .eq("id", order.id)
          .eq("user_id", userId)
          .eq("status", "pending");
      } else {
        return { state: "processing", url: "" };
      }
    } catch {
      return { state: "processing", url: "" };
    }
  }
  return null;
}

async function statusFor(userId: string) {
  const configured = await catalog();
  const { data, error } = await supabase
    .from("cadivor_one_time_bom_orders")
    .select("id,status,created_at,paid_at,reserved_at,analysis_id,tier,last_failed_at")
    .eq("user_id", userId)
    .in("status", ["pending", "paid", "reserved", "consumed", "refunded"])
    .order("created_at", { ascending: false })
    .limit(10);
  if (error) throw new Error("One-time report order history is unavailable.");
  const orders = (data || []).map((order) => ({
    id: order.id,
    status: order.status,
    created_at: order.created_at,
    paid_at: order.paid_at,
    analysis_id: order.analysis_id,
    tier: order.tier,
    failed: Boolean(order.last_failed_at),
  }));
  const availableCredit = orders.some((order) => order.status === "paid");
  const upgradeCredit = configured && (data || []).some((o) => o.status === "paid" && o.tier === "standard");
  const inProgress = orders.some((order) => order.status === "reserved");
  const openCheckout = await existingCheckout(userId);
  return {
    ok: true,
    enabled: salesEnabled() && Boolean(configured),
    price: { amount: 4900, currency: "USD" },
    large_enabled: largeEnabled() && Boolean(configured),
    large_price: { amount: 24900, currency: "USD" },
    pricing_ready: Boolean(configured),
    available_credit: availableCredit,
    upgrade_available: Boolean(upgradeCredit),
    analysis_in_progress: inProgress,
    checkout: openCheckout,
    orders,
    max_components: REPORT_LIMIT,
  };
}

async function beginCheckout(user: { id: string; email: string; user_metadata?: unknown }, tier: "standard" | "large") {
  if (!salesEnabled()) return { status: 409, body: { ok: false, code: "checkout_disabled", detail: "One-time reports are temporarily unavailable." } };
  if (tier === "large" && !largeEnabled()) return { status: 409, body: { ok: false, detail: "Large BOM sales are not enabled." } };
  const open = await existingCheckout(user.id);
  if (open) return { status: 409, body: { ok: false, detail: "Complete or cancel your existing checkout first." } };

  const price = await verifiedPrice(tier);
  const configured = await catalog();
  let creditId: string | null = null;
  if (tier === "large") {
    const { data, error } = await supabase.rpc("cadivor_reserve_report_fee_credit", { p_user_id: user.id, p_kind: "large" });
    if (error) throw new Error("Could not reserve report fee credit.");
    creditId = data || null;
  }
  const { data: created, error: insertError } = await supabase
    .from("cadivor_one_time_bom_orders")
    .insert({ user_id: user.id, price_id: price.id, tier })
    .select("id")
    .single();
  if (insertError || !created?.id) {
    if (creditId) await finishUnlinkedCredit(creditId, user.id);
    throw new Error("Could not create a secure one-time report order.");
  }

  let session: Stripe.Checkout.Session | null = null;
  let creditAttached = false;
  try {
    const origin = "https://app.cadivor.com";
    session = await stripe.checkout.sessions.create(
      {
        mode: "payment",
        customer_email: user.email,
        customer_creation: "always",
        line_items: [{ price: price.id, quantity: 1 }],
        ...(creditId && configured ? { discounts: [{ coupon: configured.credit_coupon_id }] } : {}),
        success_url: `${origin}/single-bom-report?checkout=success`,
        cancel_url: `${origin}/single-bom-report?checkout=cancel`,
        client_reference_id: created.id,
        metadata: {
          cadivor_product: "single_bom_report",
          cadivor_order_id: created.id,
          ...(creditId ? { cadivor_report_credit_id: creditId } : {}),
          user_id: user.id,
          ...marketingAttribution(user),
        },
      },
      { idempotencyKey: `cadivor_single_bom_${created.id}` },
    );
    if (!session.id || !session.url) throw new Error("Stripe did not return a usable Checkout session.");
    if (creditId) {
      const { data: attached, error } = await supabase.from("cadivor_report_fee_credits")
        .update({ checkout_session_id: session.id }).eq("id", creditId).eq("user_id", user.id)
        .eq("state", "reserved").is("checkout_session_id", null).select("id");
      if (error || !attached?.length) throw new Error("Could not attach report fee credit.");
      creditAttached = true;
    }
    const { data: linked, error: linkError } = await supabase
      .from("cadivor_one_time_bom_orders")
      .update({ stripe_session_id: session.id })
      .eq("id", created.id)
      .eq("user_id", user.id)
      .eq("status", "pending")
      .select("id");
    if (linkError || !linked?.length) throw new Error("Checkout could not be linked to its order.");
    return { status: 200, body: { ok: true, checkout: { state: "open", url: session.url } } };
  } catch {
    let expired = !session?.id;
    if (session?.id) {
      try { await stripe.checkout.sessions.expire(session.id); expired = true; } catch { /* retain reservation until webhook */ }
    }
    if (creditId && expired) {
      const { error } = await supabase.rpc("cadivor_finish_report_fee_credit", {
        p_credit_id: creditId, p_user_id: user.id, p_session_id: creditAttached ? session?.id : null, p_redeem: false,
      });
      if (error && !session?.id) await finishUnlinkedCredit(creditId, user.id);
    }
    await supabase
      .from("cadivor_one_time_bom_orders")
      .update({ status: "expired" })
      .eq("id", created.id)
      .eq("user_id", user.id)
      .eq("status", "pending");
    throw new Error("Could not prepare secure checkout. No payment was taken. Please retry shortly.");
  }
}

function isUuid(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value);
}

async function reserveCredit(userId: string, analysisId: unknown, uniqueCount: unknown) {
  if (!isUuid(analysisId)) return { status: 400, body: { ok: false, detail: "Analysis id must be a UUID." } };
  if (typeof uniqueCount !== "number" || !Number.isSafeInteger(uniqueCount) || Number(uniqueCount) < 1 || Number(uniqueCount) > LARGE_LIMIT) {
    return { status: 400, body: { ok: false, detail: "Invalid unique MPN count." } };
  }
  const { data, error } = await supabase.rpc("cadivor_reserve_one_time_bom_order_v3", {
    p_user_id: userId, p_analysis_id: analysisId, p_unique_count: uniqueCount,
  });
  if (error) throw new Error("Could not reserve report credit.");
  if (!data?.order_id) return { status: 402, body: { ok: false, code: "payment_not_confirmed", detail: "No suitable paid report credit is available." } };
  const { data: attached, error: attachError } = await supabase.rpc("cadivor_attach_one_time_bom_analysis", {
    p_user_id: userId, p_order_id: data.order_id, p_analysis_id: analysisId,
  });
  if (attachError || attached !== true) {
    await supabase.rpc("cadivor_release_one_time_bom_order", { p_user_id: userId, p_order_id: data.order_id });
    return { status: 409, body: { ok: false, detail: "The paid report could not be reserved." } };
  }
  return { status: 200, body: { ok: true, order_id: data.order_id, tier: data.tier } };
}

async function releaseCredit(userId: string, orderId: unknown) {
  if (!isUuid(orderId)) return { status: 400, body: { ok: false, detail: "Order id must be a UUID." } };
  const { data, error } = await supabase.rpc("cadivor_release_one_time_bom_order", {
    p_user_id: userId, p_order_id: orderId,
  });
  if (!error && data === true) {
    await supabase.from("cadivor_one_time_bom_orders").update({ last_failed_at: new Date().toISOString() })
      .eq("id", orderId).eq("user_id", userId).eq("status", "paid");
  }
  return error || data !== true
    ? { status: 409, body: { ok: false, detail: "The report reservation could not be released." } }
    : { status: 200, body: { ok: true } };
}

async function consumeCredit(userId: string, orderId: unknown, analysisId: unknown) {
  if (!isUuid(orderId) || !isUuid(analysisId)) {
    return { status: 400, body: { ok: false, detail: "Order and analysis ids must be UUIDs." } };
  }
  // The Next API calls this only after its workspace-scoped report save
  // succeeds. The user JWT limits the operation to the caller's own order.
  const { data, error } = await supabase
    .from("cadivor_one_time_bom_orders")
    .update({ status: "consumed", analysis_id: analysisId, consumed_at: new Date().toISOString() })
    .eq("id", orderId)
    .eq("user_id", userId)
    .eq("status", "reserved")
    .eq("analysis_id", analysisId)
    .select("id");
  if (error) return { status: 503, body: { ok: false, detail: "The saved report needs payment reconciliation." } };
  if (data?.length) return { status: 200, body: { ok: true } };
  const { data: prior, error: priorError } = await supabase
    .from("cadivor_one_time_bom_orders")
    .select("id")
    .eq("id", orderId)
    .eq("user_id", userId)
    .eq("status", "consumed")
    .eq("analysis_id", analysisId)
    .limit(1);
  return !priorError && prior?.length
    ? { status: 200, body: { ok: true, duplicate: true } }
    : { status: 409, body: { ok: false, detail: "The paid report reservation does not match this analysis." } };
}

serve(async (req) => {
  const origin = req.headers.get("origin") || "";
  if (req.method === "OPTIONS") return response({}, 200, origin);
  if (req.method !== "POST") return response({ detail: "Method not allowed." }, 405, origin);

  const auth = await verifiedUser(req);
  if (!auth.user) {
    return response({ detail: auth.status === 403 ? "Verify your email before purchasing a report." : "Unauthorized." }, auth.status, origin);
  }
  let body: { action?: Action; [key: string]: unknown };
  const rawBody = await req.text();
  try {
    body = JSON.parse(rawBody);
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("Invalid body.");
  } catch {
    return response({ detail: "Invalid JSON." }, 400, origin);
  }

  try {
    if (["reserve", "release", "consume", "refund"].includes(String(body.action)) &&
        !(await trustedBackend(req, rawBody))) return response({ detail: "Backend authorization required." }, 403, origin);
    if (body.action === "admin_provision") {
      const token = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "").trim();
      const result = await provisionPrices(auth.user.id, token);
      return response(result.body, result.status, origin);
    }
    if (body.action === "status") return response(await statusFor(auth.user.id), 200, origin);
    if (body.action === "checkout") {
      if (body.tier !== undefined && body.tier !== "standard" && body.tier !== "large") return response({ detail: "Invalid report tier." }, 400, origin);
      const result = await beginCheckout({
        id: auth.user.id,
        email: auth.user.email!,
        user_metadata: auth.user.user_metadata,
      }, body.tier === "large" ? "large" : "standard");
      return response(result.body, result.status, origin);
    }
    if (body.action === "reserve") {
      const result = await reserveCredit(auth.user.id, body.analysis_id, body.unique_count);
      return response(result.body, result.status, origin);
    }
    if (body.action === "refund") {
      if (!isUuid(body.order_id)) return response({ detail: "Invalid order id." }, 400, origin);
      const { data: intent, error } = await supabase.rpc("cadivor_claim_failed_report_refund", {
        p_user_id: auth.user.id, p_order_id: body.order_id,
      });
      if (error || !intent) return response({ detail: "This report is not eligible for a refund." }, 409, origin);
      const refund = await stripe.refunds.create({ payment_intent: intent }, { idempotencyKey: `cadivor_report_refund_${body.order_id}` });
      if (!["pending", "succeeded", "requires_action"].includes(refund.status || "")) throw new Error("Refund was not accepted.");
      const { error: updateError } = await supabase.from("cadivor_one_time_bom_orders")
        .update({ status: "refunded" }).eq("id", body.order_id).eq("user_id", auth.user.id).eq("status", "paid");
      if (updateError) throw new Error("Refund reconciliation is pending.");
      return response({ ok: true }, 200, origin);
    }
    if (body.action === "release") {
      const result = await releaseCredit(auth.user.id, body.order_id);
      return response(result.body, result.status, origin);
    }
    if (body.action === "consume") {
      const result = await consumeCredit(auth.user.id, body.order_id, body.analysis_id);
      return response(result.body, result.status, origin);
    }
    return response({ detail: "Unknown one-time report action." }, 400, origin);
  } catch (error) {
    console.error("One-time report action failed", {
      action: String(body.action || "unknown"),
      errorType: error instanceof Error ? error.name : "unknown",
    });
    return response({ ok: false, detail: "One-time report service is temporarily unavailable." }, 503, origin);
  }
});
