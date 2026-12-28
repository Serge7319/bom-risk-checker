"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Shell } from "@/components/Shell";
import { PageHeader, SecondaryLink } from "@/components/PageHeader";
import { useRequireSession } from "@/lib/session";
import {
  clearAdminSupplierCooldown, fetchAdminSupplierHealth, updateAdminSupplierCap, provisionReportPrices,
  type SupplierHealth, type SupplierHealthProvider,
} from "@/lib/api";
import styles from "./supplier-health.module.css";

const names = { digikey: "DigiKey", mouser: "Mouser", newark: "Newark" };
const number = new Intl.NumberFormat("en-US");

function timeLabel(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unknown" : date.toLocaleString("en-US", {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
}

function remainingLabel(value: string, now: number) {
  const seconds = Math.max(0, Math.ceil((Date.parse(value) - now) / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${hours ? `${hours}h ` : ""}${minutes}m ${seconds % 60}s`;
}

function SupplierCard({ item, token, refresh, available }: {
  item: SupplierHealthProvider; token: string;
  refresh: () => Promise<void>; available: boolean;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const sync = window.setTimeout(() => setNow(Date.now()), 0);
    if (!item.retry_at || Date.parse(item.retry_at) <= Date.now()) {
      return () => window.clearTimeout(sync);
    }
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => { window.clearTimeout(sync); window.clearInterval(timer); };
  }, [item.retry_at]);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const active = Boolean(item.retry_at && Date.parse(item.retry_at) > now);
  const localActive = Boolean(item.local_until && Date.parse(item.local_until) > now);
  const cap = item.budget_daily ?? item.daily_cap;
  const admitted = item.budget_admitted ?? item.requests_today;
  const limited = cap != null && admitted >= cap;
  const reserved = !limited && item.budget_interactive != null && admitted >= item.budget_interactive;
  const pct = cap ? admitted / cap * 100 : null;
  const color = pct !== null && pct >= 90 ? "#dc2626" : pct !== null && pct >= 75 ? "#d97706" : "#2563eb";
  const totalLookups = item.cache_hits + item.cache_misses;
  const hitRate = totalLookups ? Math.round(item.cache_hits / totalLookups * 100) : null;

  async function save(event: FormEvent) {
    event.preventDefault();
    const value = draft.trim() === "" ? null : Number(draft);
    if (value !== null && (!Number.isSafeInteger(value) || value < 1)) {
      setError("Enter a positive whole number or leave blank to remove the cap.");
      return;
    }
    setBusy(true); setError(""); setMessage("");
    try {
      await updateAdminSupplierCap(token, item.provider, value);
      setEditing(false); setMessage("Daily cap saved.");
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save the daily cap.");
    } finally { setBusy(false); }
  }

  async function clear() {
    if (!window.confirm(`Clear the local backoff for ${names[item.provider]}? Provider-imposed limits remain in effect.`)) return;
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await clearAdminSupplierCooldown(token, item.provider);
      setMessage(result.cleared ? "Local cooldown cleared." : "No active local cooldown remained.");
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not clear local cooldown.");
    } finally { setBusy(false); }
  }

  return <article className={`cv-card pad ${styles.card}`}>
    <div className={styles.cardHead}>
      <h3>{names[item.provider]}</h3>
      <span className={`${styles.badge} ${active || limited || reserved ? styles.cooldown : styles.healthy}`}>
        ● {active ? "Cooldown Active" : limited ? "Daily budget reached" : reserved ? "Monitoring reserve" : "Healthy"}
      </span>
    </div>
    {active && item.retry_at && <p className={styles.metric}>
      Resets at {timeLabel(item.retry_at)} · {remainingLabel(item.retry_at, now)}
    </p>}
    <div>
      <p className={styles.metric}><strong>Requests Today</strong> · {number.format(item.requests_today)}</p>
      {pct !== null && <>
        <div className={styles.track} role="progressbar" aria-label="Daily request cap usage"
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, Math.round(pct))}>
          <div className={styles.fill} style={{ width: `${Math.min(100, pct)}%`, background: color }} />
        </div>
        <p className={styles.muted}>{number.format(admitted)} / {number.format(cap!)} admitted · {pct.toFixed(1)}% of internal budget</p>
      </>}
      <p className={styles.muted}>{number.format(item.requests_24h)} requests in the last 24h · day starts at 00:00 UTC</p>
    </div>
    {item.quota && <div>
      <p className={styles.metric}><strong>Provider quota</strong> · {number.format(item.quota.remaining)} / {number.format(item.quota.limit)} remaining</p>
      <p className={styles.muted}>{item.quota.stale || (item.quota.reset_at && Date.parse(item.quota.reset_at) <= now) ? "Stale observation" : "Last observed"} {timeLabel(item.quota.observed_at)}
        {item.quota.reset_at ? ` · Reset ${timeLabel(item.quota.reset_at)}` : ""}</p>
    </div>}
    <div className={styles.stats}>
      <p className={styles.metric}><strong>Cache Hit Rate</strong> · {hitRate === null ? "—" : `${hitRate}%`} ({number.format(item.cache_hits)} saved calls)</p>
      <p className={styles.metric}><strong>HTTP 429s</strong> · {number.format(item.http_429s)} &nbsp;|&nbsp; <strong>Deferred Calls</strong> · {number.format(item.deferred_calls)}</p>
      <p className={styles.muted}>Last 24 hours</p>
    </div>
    <div className={styles.controls}>
      {editing ? <form className={styles.form} onSubmit={save}>
        <div className="cv-field"><label htmlFor={`cap-${item.provider}`}>Daily cap</label>
          <p className={styles.muted}>Overrides can lower the server budget. Leave blank to use the server default.</p>
          <input id={`cap-${item.provider}`} type="number" min="1" step="1" value={draft}
            onChange={event => setDraft(event.target.value)} placeholder="Unconfigured" /></div>
        <button type="submit" className="cv-button primary" disabled={busy || !available}>Save</button>
        <button type="button" className="cv-button" onClick={() => setEditing(false)}>Cancel</button>
      </form> : <button type="button" className="cv-button" disabled={!available} onClick={() => {
        setDraft(cap === null ? "" : String(cap)); setEditing(true); setError(""); setMessage("");
      }}>Edit daily cap</button>}
      <button type="button" className="cv-button" disabled={busy || !available || !localActive} onClick={() => void clear()}>
        Clear Local Cooldown Override
      </button>
      <p className={styles.muted}>Clears local transport backoff only. Provider limits and request pacing remain enforced.</p>
      {error && <p className="cv-error" role="alert">{error}</p>}
      {message && <p className={styles.muted} role="status">{message}</p>}
    </div>
  </article>;
}

export default function AdminConsole() {
  const session = useRequireSession();
  const token = session?.access_token;
  const isAdmin = session?.platform_role === "admin";
  const [data, setData] = useState<SupplierHealth | null>(null);
  const [error, setError] = useState("");
  const [pricingMessage, setPricingMessage] = useState("");
  const [pricingBusy, setPricingBusy] = useState(false);
  const generation = useRef(0);

  const refresh = useCallback(async () => {
    if (!token || !isAdmin) return;
    const request = ++generation.current;
    try {
      const result = await fetchAdminSupplierHealth(token);
      if (request === generation.current) { setData(result); setError(""); }
    } catch (cause) {
      if (request === generation.current) setError(cause instanceof Error ? cause.message : "Supplier health is unavailable.");
    }
  }, [token, isAdmin]);

  useEffect(() => {
    setData(null); setError("");
    if (!token || !isAdmin) return;
    void refresh();
    const poll = window.setInterval(() => { if (!document.hidden) void refresh(); }, 30_000);
    const onVisible = () => { if (!document.hidden) void refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      ++generation.current;
      window.clearInterval(poll);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [token, isAdmin, refresh]);

  async function provisionPrices() {
    if (!token) return;
    setPricingBusy(true);
    setPricingMessage("");
    try {
      const result = await provisionReportPrices(token);
      if (!result.provisioned) throw new Error("Price provisioning did not complete.");
      setPricingMessage("Stripe report prices and credit coupon are configured.");
    } catch (cause) {
      setPricingMessage(cause instanceof Error ? cause.message : "Price provisioning failed.");
    } finally { setPricingBusy(false); }
  }

  if (!session) return null;
  return <Shell session={session}>
    <PageHeader meta={{ title: "Super-Admin Console", eyebrow: "Platform", icon: "settings",
      description: "Monitor supplier connectivity and manage platform operations." }} />
    {!isAdmin ? <p role="alert">Super-admin access is required.</p> : <>
      <section className={styles.section} aria-label="Supplier API Quota and Health">
        <div className={styles.heading}>
          <h2>Supplier API Quota &amp; Health</h2>
          <button type="button" className="cv-button" onClick={() => void refresh()}>Refresh</button>
        </div>
        <p className={styles.muted}>Updates every 30 seconds while this page is visible. Counters begin when tracking is enabled. Internal budgets reserve 10% for monitoring. Overrides can only lower the server budget.</p>
        {error && <p className="cv-error" role="alert">{error}{data ? " Showing the last successful snapshot." : ""}</p>}
        {!data && !error && <p role="status">Loading supplier health…</p>}
        {data && <>
          <div className={styles.grid}>{data.providers.map(item =>
            <SupplierCard key={item.provider} item={item} token={session.access_token} refresh={refresh} available={!error} />)}
          </div>
          <p className={styles.muted}>Snapshot {timeLabel(data.as_of)}. Saved calls count cache hits. Rolling totals use one-minute buckets. Cache hit rate includes bypassed lookups.</p>
        </>}
      </section>
      <section className="cv-card pad">
        <h2 className="cv-card-title">Platform administration</h2>
        <p className={styles.muted}>Configure the $49 report, staged $249 price, and report credit in Stripe. Large-tier sales remain controlled by the feature flag.</p>
        <button type="button" className="cv-button" disabled={pricingBusy} onClick={() => void provisionPrices()}>
          {pricingBusy ? "Configuring Stripe…" : "Provision report prices"}
        </button>
        {pricingMessage && <p role="status">{pricingMessage}</p>}
        <div className={styles.links}>
          <SecondaryLink href="/admin/users">User accounts</SecondaryLink>
          <SecondaryLink href="/admin/entitlements">Account entitlements</SecondaryLink>
          <SecondaryLink href="/admin/marketing-analytics">Growth analytics</SecondaryLink>
          <SecondaryLink href="/admin/platform">Maintenance mode</SecondaryLink>
        </div>
      </section>
    </>}
  </Shell>;
}
