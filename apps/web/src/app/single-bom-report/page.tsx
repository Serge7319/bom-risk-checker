"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { EmptyState } from "@/components/EmptyState";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import {
  beginOneTimeReportCheckout,
  fetchOneTimeReportStatus,
  refundFailedOneTimeReport,
  type OneTimeReportStatus,
} from "@/lib/api";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";
import { trackMarketingEvent, trackMarketingEventOnce } from "@/lib/marketingAnalytics";

function formatPrice(value: OneTimeReportStatus["price"]): string {
  if (!value || !Number.isFinite(value.amount)) return "Price unavailable";
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: value.currency || "USD",
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  }).format(value.amount / 100);
}

function dateLabel(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

export default function SingleBomReportPage() {
  const session = useRequireSession();
  const [status, setStatus] = useState<OneTimeReportStatus | null>(null);
  const [busy, setBusy] = useState(true);
  const [checkoutBusy, setCheckoutBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    if (!session) return;
    setError("");
    try {
      setStatus(await fetchOneTimeReportStatus(session.access_token));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Purchase status could not load.");
    } finally {
      setBusy(false);
    }
  }, [session]);

  useEffect(() => {
    if (!session) return;
    const checkout = new URLSearchParams(window.location.search).get("checkout");
    if (checkout === "success") {
      setNotice("Checkout returned. Your credit appears after Stripe confirms payment through its signed webhook.");
    } else if (checkout === "cancel") {
      setNotice("Checkout was canceled. No report credit was used.");
    }
    void refresh();
  }, [session, refresh]);

  useEffect(() => {
    if (!session || typeof window === "undefined") return;
    if (new URLSearchParams(window.location.search).get("checkout") !== "success") return;
    let active = true;
    void fetchOneTimeReportStatus(session.access_token).then((result) => {
      if (!active || !result.orders?.some((order) => order.status === "paid")) return;
      trackMarketingEventOnce(
        "one_time_report_purchased",
        `one_time_report_purchased:${session.user_id || ""}`,
        { intent: "one-time-report" },
        "/single-bom-report",
      );
    }).catch(() => undefined);
    return () => { active = false; };
  }, [session]);

  async function onPurchase(tier: "standard" | "large" = "standard") {
    if (!session) return;
    setCheckoutBusy(true);
    setError("");
    trackMarketingEvent("upgrade_clicked", { intent: "one-time-report" }, "/single-bom-report");
    try {
      const result = await beginOneTimeReportCheckout(session.access_token, tier);
      const checkoutUrl = result.checkout?.url;
      if (result.checkout?.state === "processing") {
        setNotice("Stripe is confirming your checkout. Refresh status in a moment.");
        await refresh();
        return;
      }
      if (!checkoutUrl) throw new Error(result.detail || "Secure checkout could not be started.");
      trackMarketingEvent("checkout_started", { intent: "one-time-report" }, "/single-bom-report");
      window.location.assign(checkoutUrl);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Secure checkout could not be started.");
    } finally {
      setCheckoutBusy(false);
    }
  }

  async function onRefund(orderId: string) {
    if (!session || !window.confirm("Request a full refund for this failed report?")) return;
    setCheckoutBusy(true);
    setError("");
    try {
      await refundFailedOneTimeReport(session.access_token, orderId);
      setNotice("Your full refund was submitted to Stripe.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refund could not be submitted.");
    } finally { setCheckoutBusy(false); }
  }

  if (!session) return null;

  const orders = status?.orders || [];
  const existingCheckout = status?.checkout?.state === "open" && status.checkout.url;

  return (
    <Shell session={session}>
      <PageHeader
        meta={PAGE_META.single_bom_report}
        actions={
          <>
            <PrimaryLink href="/bom-analyzer">BOM Analyzer</PrimaryLink>
            <SecondaryLink href="/settings">Settings</SecondaryLink>
          </>
        }
      />

      {busy ? <LoadingCard label="Checking one-time report status…" /> : null}
      {error ? <div className="cv-error" role="alert">{error}</div> : null}
      {notice ? <div className="cv-notice" role="status">{notice}</div> : null}

      {!busy && status ? (
        <>
          <section className="cv-card pad" style={{ marginBottom: 14 }}>
            <div className="cv-section-heading" style={{ marginTop: 0 }}>
              <div>
                <div className="cv-eyebrow">ONE-TIME PURCHASE</div>
                <h2 className="cv-card-title">One-Time BOM Report</h2>
                <p className="cv-card-subtitle">
                  Full supplier lifecycle, stock, lead-time and compliance analysis, side-by-side alternate comparisons, Engineering Decision Records and PDF/Excel exports.
                </p>
              </div>
              <strong style={{ fontSize: 24, whiteSpace: "nowrap" }}>{formatPrice(status.price)}</strong>
            </div>
            <ul className="cv-bom-checklist" style={{ marginTop: 18 }}>
              <li><span className="cv-bom-check-icon">✓</span><span><strong>Up to {status.max_components} unique manufacturer part numbers</strong><small>Counted by manufacturer and MPN. Duplicate rows and board quantities do not count.</small></span></li>
              <li><span className="cv-bom-check-icon">✓</span><span><strong>One-time payment</strong><small>Ongoing scheduled monitoring is excluded.</small></span></li>
              <li><span className="cv-bom-check-icon">✓</span><span><strong>Credit and refund</strong><small>Credit your $49 report fee toward any annual subscription within 30 days. Full refund if your report fails to run.</small></span></li>
            </ul>

            <div className="cv-header-actions" style={{ justifyContent: "flex-start", marginTop: 18 }}>
              {status.available_credit ? (
                <PrimaryLink href="/bom-analyzer">Analyze a BOM with your report credit</PrimaryLink>
              ) : existingCheckout ? (
                <a className="cv-button primary" href={status.checkout?.url || ""}>Continue secure checkout</a>
              ) : (
                <button
                  type="button"
                  className="cv-button primary"
                  disabled={!status.enabled || checkoutBusy || status.analysis_in_progress}
                  onClick={() => void onPurchase()}
                >
                  {checkoutBusy ? "Preparing checkout…" : `Purchase one-time report · ${formatPrice(status.price)}`}
                </button>
              )}
              <button type="button" className="cv-button" onClick={() => void refresh()} disabled={busy}>
                Refresh status
              </button>
            </div>

            {status.upgrade_available ? (
              <div style={{ marginTop: 14 }}>
                {status.large_enabled ? (
                  <button type="button" className="cv-button" disabled={checkoutBusy} onClick={() => void onPurchase("large")}>
                    Upgrade to Large BOM · $200 after $49 credit
                  </button>
                ) : <p className="cv-small-note">Large BOM reports up to 1,000 unique MPNs are coming soon. Your $49 credit remains available.</p>}
              </div>
            ) : null}
            {status.large_enabled && !status.upgrade_available && !existingCheckout && !status.available_credit ? (
              <button type="button" className="cv-button" style={{ marginTop: 14 }} disabled={!status.enabled || checkoutBusy}
                onClick={() => void onPurchase("large")}>Purchase Large BOM Report · {formatPrice(status.large_price)}</button>
            ) : null}
            {!status.enabled ? (
              <p className="cv-small-note" style={{ marginTop: 12 }}>New one-time purchases are temporarily unavailable. Previously purchased reports remain available below.</p>
            ) : null}
            {status.analysis_in_progress && !status.available_credit ? (
              <p className="cv-small-note" style={{ marginTop: 12 }}>A paid report analysis is already in progress for this account. Finish that analysis before starting another.</p>
            ) : null}
          </section>

          <section className="cv-card pad">
            <h2 className="cv-card-title">Purchase history</h2>
            <p className="cv-card-subtitle">Payment status is confirmed by Stripe’s signed webhook, not by the return page.</p>
            {orders.length ? (
              <div className="cv-table-wrap" style={{ marginTop: 12 }}>
                <table className="cv-table">
                  <thead><tr><th>Date</th><th>Status</th><th>Report</th><th>Actions</th></tr></thead>
                  <tbody>
                    {orders.map((order) => (
                      <tr key={order.id}>
                        <td>{dateLabel(order.created_at)}</td>
                        <td>{order.status.replaceAll("_", " ")}</td>
                        <td>{order.status === "consumed" && order.analysis_id ? <Link href={`/reports/${order.analysis_id}`}>Open saved report</Link> : "—"}</td>
                        <td>{order.status === "paid" && order.failed ? <button type="button" className="cv-button small" disabled={checkoutBusy} onClick={() => void onRefund(order.id)}>Request full refund</button> : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState icon="report" title="No one-time report purchases yet" body="A purchase credit will appear here after Stripe confirms payment." />
            )}
          </section>
          {orders.some((order) => order.status === "paid") ? (
            <section className="cv-card pad" style={{ marginTop: 14 }}>
              <div className="cv-eyebrow">KEEP THIS BOM IN VIEW</div>
              <h2 className="cv-card-title" style={{ marginTop: 6 }}>Continue with ongoing monitoring</h2>
              <p className="cv-card-subtitle" style={{ marginTop: 7 }}>
                A one-time report is a single purchase. Compare subscription plans if you want to keep selected parts under monitoring; available monitoring and refresh depend on plan limits and service readiness.
              </p>
              <Link className="cv-button primary" style={{ marginTop: 14 }} href="/settings?tab=billing">
                Explore subscription plans
              </Link>
            </section>
          ) : null}
        </>
      ) : null}
    </Shell>
  );
}
