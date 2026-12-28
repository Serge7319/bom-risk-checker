"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { PageHeader } from "@/components/PageHeader";
import { Icon, type IconName } from "@/components/Icons";
import { ComponentQualificationWorkflow } from "@/components/ComponentQualificationWorkflow";
import { WorkspacePageSkeleton } from "@/components/WorkspacePageSkeleton";
import { MonitoringDailyPartsDialog } from "@/components/MonitoringDailyPartsDialog";
import { MonitoringSettingsDialog } from "@/components/MonitoringSettingsDialog";
import { useRequireSession } from "@/lib/session";
import { fetchMonitoringCommandCenter, fetchReport, refreshLiveMonitoring, setMonitoringWatch, notifyMonitoringAlert, previewMonitoringSupplier, type LiveSupplierPreview,
  type MonitoringCommandCenter, type MonitoringWatch, type MonitoringChange } from "@/lib/api";
import { useReleaseTiming } from "@/lib/releaseTiming";
import { formatLastChecked } from "@/lib/monitoringWatchlist";
import styles from "./monitoring.module.css";

function Metric({ label, value, detail, icon, tone, children }: {
  label: string; value: string; detail: string; icon: IconName; tone: "blue" | "green" | "amber"; children?: React.ReactNode;
}) {
  return <article className="cv-command-metric">
    <div className="cv-metric-heading"><span>{label}</span><span className={`cv-metric-icon ${tone}`}><Icon name={icon} /></span></div>
    <strong className={`cv-command-value-${tone}`}>{value}</strong><p>{detail}</p>{children}
  </article>;
}

function MonitoringWorkspace() {
  const session = useRequireSession();
  const token = session?.access_token;
  const search = useSearchParams();
  const linkedAnalysis = search.get("analysis_id") || "";
  const linkedPart = search.get("mpn") || search.get("part_number") || "";
  const linkedAlertId = search.get("alert_id") || "";
  const [data, setData] = useState<MonitoringCommandCenter | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [settings, setSettings] = useState(false);
  const [dailyAnalysis, setDailyAnalysis] = useState("");
  const [preview, setPreview] = useState<LiveSupplierPreview[] | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [working, setWorking] = useState("");
  const [progress, setProgress] = useState("");
  const [notifying, setNotifying] = useState("");
  const [showHistory, setShowHistory] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60000);
    return () => window.clearInterval(timer);
  }, []);
  const [selectedChange, setSelectedChange] = useState<MonitoringChange | null>(null);
  const [resolution, setResolution] = useState<{ part?: Record<string, unknown>; bomId?: string; error?: string } | null>(null);
  useEffect(() => {
    setSelectedChange(null);
    setResolution(null);
  }, [token]);
  useEffect(() => {
    if (!selectedChange || !token) return;
    let active = true;
    setResolution(null);
    fetchReport(selectedChange.analysis_id, token).then(report => {
      if (!active) return;
      const part = report.parts?.find(row => String(row.MPN || row.mpn || row["Manufacturer Part Number"] || "").trim().toLowerCase()
        === selectedChange.part_number.trim().toLowerCase());
      setResolution(part ? { part, bomId: String(report.bom_id || "") } : { error: "This part was not found in the saved analysis." });
    }).catch(() => { if (active) setResolution({ error: "The saved component could not be loaded." }); });
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") setSelectedChange(null); };
    document.addEventListener("keydown", close);
    return () => { active = false; document.removeEventListener("keydown", close); };
  }, [selectedChange, token]);
  const reload = useCallback(async () => {
    if (!token) return;
    try { const next = await fetchMonitoringCommandCenter(token, {
      analysisId: linkedAnalysis, partNumber: linkedPart, alertId: linkedAlertId,
    }); setData(next); setError(""); }
    catch (err) { setError(err instanceof Error ? err.message : "Monitoring could not load."); }
  }, [token, linkedAnalysis, linkedPart, linkedAlertId]);
  useEffect(() => { setData(null); setPreview(null); void reload(); }, [reload]);
  useReleaseTiming("/monitoring", Boolean(data) && !error);

  async function toggle(row: MonitoringWatch) {
    if (!token || working) return;
    setWorking(row.analysis_id); setNotice(""); setError("");
    try {
      await setMonitoringWatch(token, row.analysis_id, !row.watched);
      await reload();
      setNotice(row.watched ? "BOM removed from scheduled monitoring." : "BOM added to monitoring.");
    } catch (err) { setError(err instanceof Error ? err.message : "Watch setting could not be saved."); }
    finally { setWorking(""); }
  }
  async function notify(change: MonitoringChange) {
    if (!token || !change.alert_id || notifying) return;
    setNotifying(change.alert_id); setError(""); setNotice("");
    try {
      const result = await notifyMonitoringAlert(token, change.alert_id);
      setNotice(`Notification request: ${String(result.status || result.detail || "requested")}`);
    } catch (err) { setError(err instanceof Error ? err.message : "Notification could not be sent."); }
    finally { setNotifying(""); }
  }
  async function loadPreview() {
    if (!token || !linkedAnalysis || !linkedPart || previewBusy) return;
    setPreviewBusy(true); setPreview(null); setError("");
    try {
      const result = await previewMonitoringSupplier(token, linkedAnalysis, linkedPart);
      setPreview(result.offers);
    } catch (err) { setError(err instanceof Error ? err.message : "Live preview unavailable."); }
    finally { setPreviewBusy(false); }
  }
  async function refresh(row: MonitoringWatch, partNumber?: string) {
    if (!token || working) return;
    setWorking(row.analysis_id); setNotice(""); setError(""); setProgress("Starting supplier checks…");
    try {
      await refreshLiveMonitoring(token, { analysis_id: row.analysis_id, ...(partNumber ? { part_number: partNumber } : {}) }, p =>
        setProgress(`Checking ${p.processed} of ${p.total} parts · ${p.percent}%`));
      await reload(); setNotice("Supplier refresh completed. Email was not sent — use Notify for delivery.");
    } catch (err) { setError(err instanceof Error ? err.message : "Supplier refresh failed."); }
    finally { setWorking(""); setProgress(""); }
  }
  if (!session) return <WorkspacePageSkeleton title="Monitoring" />;
  const current = data?.watchlist.filter(row => row.is_current) || [];
  const watched = current.filter(row => row.watched);
  const bomCount = watched.length;
  const visibleWatchlist = data?.watchlist.filter(row => showHistory || row.is_current) || [];
  const parts = watched.reduce((sum, row) => sum + Number(row.total_parts || 0), 0);
  const changes = data?.changes || [];
  const scheduleActive = Boolean(data?.preferences.supplier_checks && data?.scheduler.status === "ready");
  const delivery = [data?.preferences.email_alerts && data?.email_delivery.status === "ready" ? "Email" : "",
    data?.slack.enabled ? "Slack" : ""].filter(Boolean).join(" / ");
  const reportHref = (id: string, mpn?: string) => `/reports/${encodeURIComponent(id)}${mpn ? `?resolve_mpn=${encodeURIComponent(mpn)}` : ""}`;
  return <Shell session={session}>
    <PageHeader meta={{ title: "Watchlist & Alert Command Center", eyebrow: "Monitoring", icon: "monitor",
      description: "Track supplier changes across watched BOMs and manage continuous checks." }}
      actions={<button type="button" className="cv-button" onClick={() => setSettings(true)}><Icon name="settings" /> Configure Schedule</button>} />
    {error && <p className="cv-error" role="alert">{error}</p>}
    {notice && <p className="cv-success-note" role="status">{notice}</p>}
    {working && <p className="cv-evidence-context" role="status">{progress || "Saving watchlist…"}</p>}
    {!data && !error && <p role="status">Loading watchlist and alerts…</p>}
    {data && <>
      {(linkedAnalysis || linkedPart || linkedAlertId) && <section id="linked-monitoring-alert" className="cv-card pad cv-command-section">
        <h2>Linked monitoring alert {linkedPart && `· ${linkedPart}`}</h2>
        {data.linked_alert ? <p>{data.linked_alert.alert_message || "This alert may have been resolved or updated."}</p>
          : <p>The alert could not be matched to a current record. It may have been resolved or updated.</p>}
        {linkedAnalysis && linkedPart && <button type="button" className="cv-button" onClick={() => setSelectedChange({
          analysis_id: linkedAnalysis, part_number: linkedPart, alert_type: data.linked_alert?.alert_type || "Linked alert",
          message: data.linked_alert?.alert_message || "Review the component in its saved BOM.",
          supplier: data.linked_alert?.supplier, detected_at: data.linked_alert?.created_at || "",
          alert_id: data.linked_alert?.id,
        })}>Review component</button>}
        {linkedAnalysis && linkedPart && data.watchlist.some(item => item.analysis_id === linkedAnalysis) && <button type="button" className="cv-button"
          disabled={!!working} onClick={() => {
            const row = data.watchlist.find(item => item.analysis_id === linkedAnalysis);
            if (row) void refresh(row, linkedPart);
          }}>Refresh supplier evidence</button>}
        {linkedAnalysis && linkedPart && data.watchlist.some(item => item.analysis_id === linkedAnalysis) &&
          <button type="button" className="cv-button" disabled={previewBusy} onClick={() => void loadPreview()}>
            {previewBusy ? "Checking suppliers…" : "Preview live supplier evidence"}
          </button>}
        {preview && <div className="cv-evidence-context" role="status">
          <p>Live preview only. These values are not saved.</p>
          {preview.length ? preview.map(offer => <p key={offer.source}>
            <strong>{offer.source}</strong> · {offer.lifecycle_status || "Unknown"} · Stock {offer.stock_total ?? "Unknown"}
            {" · "}{offer.unit_price == null ? "Price unknown" : `${offer.unit_price_currency || "USD"} ${offer.unit_price}`}
          </p>) : <p>No exact supplier evidence was returned.</p>}
        </div>}
        {linkedAnalysis && <Link className="cv-command-link" href={reportHref(linkedAnalysis, linkedPart)}>Open saved report</Link>}
      </section>}
      <div className="cv-command-metrics">
        <Metric label="Watched BOMs & Parts" value={`${parts} parts`} detail={`Across ${bomCount} watched BOM${bomCount === 1 ? "" : "s"}`} icon="layers" tone="blue" />
        <Metric label="Active Alerts / Changes" value={`${changes.length} signals`} detail="Recorded lifecycle, stock and price changes" icon="bell" tone={changes.length ? "amber" : "green"} />
        <Metric label="Schedule & Delivery" value={scheduleActive ? "Weekly checks active" : "Checks inactive"}
          detail={delivery ? `${delivery} delivery enabled` : "Email / Slack delivery not enabled"} icon="clock" tone={scheduleActive ? "green" : "amber"}>
          <button className={scheduleActive ? "cv-button small" : "cv-command-link"} type="button" onClick={() => setSettings(true)}>
            {scheduleActive ? "Configure Schedule" : "Enable Weekly Checks"}
          </button>
        </Metric>
      </div>
      <section className="cv-card pad cv-command-section">
        <h2 className="cv-command-heading">Recent Signal Changes</h2><p>Diffs &amp; alerts from verified supplier refreshes. Select a part to review its evidence.</p>
        {changes.length ? <div className="cv-table-wrap"><table className="cv-table"><thead><tr><th>Part</th><th>Change</th><th>Supplier</th><th>Detected</th></tr></thead>
          <tbody>{changes.map((change, index) => <tr className="cv-command-change-row" onClick={() => setSelectedChange(change)} key={`${change.analysis_id}-${change.part_number}-${change.detected_at}-${index}`}>
            <td><button type="button" className="cv-command-link" onClick={() => setSelectedChange(change)}>{change.part_number} →</button></td>
            <td><strong>{change.alert_type}</strong><br />{change.message}</td><td>{change.supplier || "—"}</td>
            <td>{change.detected_at ? new Date(change.detected_at).toLocaleString() : "—"}</td>
          </tr>)}</tbody></table></div> : <p className="cv-evidence-context">No recorded changes yet. A first refresh establishes the baseline.</p>}
      </section>
      <section className="cv-card pad cv-command-section">
        <h2 className="cv-command-heading">Monitored Watchlist</h2><p>Latest revisions are watched by default. Historical revisions are available for review.</p>
        <label className={styles.historyToggle}><input type="checkbox" checked={showHistory} onChange={event => setShowHistory(event.target.checked)} /> Show All Historical Revisions</label>
        {visibleWatchlist.length ? <div className="cv-table-wrap"><table className="cv-table"><thead><tr><th>BOM / Project</th><th>Parts</th><th>Watch status</th><th>Last checked</th><th>Actions</th></tr></thead>
          <tbody>{visibleWatchlist.map(row => <tr key={row.analysis_id}>
            <td><div className={styles.titleLine}><Link className="cv-command-link" href={reportHref(row.analysis_id)}>{row.bom_name}</Link>
              {row.revision && <span className={styles.revision}>Rev {row.revision.replace(/^rev(?:ision)?\s+/i, "")}</span>}</div><small>{row.project_name}</small></td>
            <td>{row.total_parts}</td><td><span className={`cv-watch-pill ${row.is_current && row.watched ? "active" : "inactive"}`}>
              {row.is_current && row.watched && <span className="cv-watch-dot" aria-hidden="true" />}{!row.is_current ? "Historical" : row.watched ? "Active Watch" : "Unwatched"}
            </span></td>
            <td className={styles.checked} title={row.last_checked_at || undefined}>{formatLastChecked(row.last_checked_at, now)}</td>
            <td>{row.is_current && <div className="cv-command-actions">
              {row.watched && <button type="button" className="cv-button small" disabled={!!working} onClick={() => void refresh(row)}>Refresh Now</button>}
              {row.watched && <button type="button" className="cv-button small" onClick={() => setDailyAnalysis(row.analysis_id)}>Daily critical parts</button>}
              <button type="button" className="cv-button small" disabled={!!working} aria-pressed={row.watched} onClick={() => void toggle(row)}>{row.watched ? "Unwatch" : "Watch"}</button>
            </div>}</td>
          </tr>)}</tbody></table></div> : <p className="cv-evidence-context">No saved BOM analyses yet. <Link href="/bom-analyzer">Open BOM Analyzer</Link></p>}
      </section>
    </>}
    {selectedChange && <div className="cv-bento-overlay cv-bento-risk-overlay" onMouseDown={event => { if (event.target === event.currentTarget) setSelectedChange(null); }}>
      <aside className="cv-bento-drawer cv-command-drawer" role="dialog" aria-modal="true" aria-label={`Component resolution for ${selectedChange.part_number}`}>
        <header className="cv-bento-drawer-head"><div><span className="cv-bento-eyebrow">COMPONENT RISK &amp; RESOLUTION</span>
          <h2>{selectedChange.part_number}</h2><p>{selectedChange.message}</p></div>
          <button type="button" autoFocus className="cv-bento-close" aria-label="Close component resolution" onClick={() => setSelectedChange(null)}>×</button></header>
        <div className="cv-bento-drawer-body">
          {!resolution && <p role="status">Loading component evidence…</p>}
          {resolution?.error && <p className="cv-error" role="alert">{resolution.error}</p>}
          {resolution?.part && <ComponentQualificationWorkflow part={resolution.part} analysisId={selectedChange.analysis_id}
            bomId={resolution.bomId} accessToken={session.access_token} reviewer={session.email}
            onDecisionRecorded={() => { setNotice("Engineering decision recorded."); setSelectedChange(null); }}
            onClose={() => setSelectedChange(null)} />}
          <button type="button" className="cv-button" title="Explicit email action — not run by Refresh"
            disabled={!selectedChange.alert_id || Boolean(notifying)} onClick={() => void notify(selectedChange)}>
            {selectedChange.alert_id && notifying === selectedChange.alert_id ? "Notifying…" : "Notify"}
          </button>
          <p><Link className="cv-command-link" href={reportHref(selectedChange.analysis_id, selectedChange.part_number)}>Open in saved report →</Link></p>
        </div>
      </aside>
    </div>}
    {dailyAnalysis && token && <MonitoringDailyPartsDialog token={token} analysisId={dailyAnalysis} onClose={() => setDailyAnalysis("")} />}
    <MonitoringSettingsDialog open={settings} session={session} analysisId={linkedAnalysis || undefined}
      onClose={() => setSettings(false)} onSaved={() => void reload()} />
  </Shell>;
}

export default function MonitoringPage() {
  return <Suspense fallback={<WorkspacePageSkeleton title="Monitoring" />}><MonitoringWorkspace /></Suspense>;
}
