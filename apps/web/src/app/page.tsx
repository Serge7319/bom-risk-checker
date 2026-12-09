"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { KpiCard } from "@/components/KpiCard";
import { LoadingCard } from "@/components/GapBanner";
import { MonitoringSettingsDialog } from "@/components/MonitoringSettingsDialog";
import { PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import { Shell } from "@/components/Shell";
import { fetchMonitoring, fetchWorkspaceHome } from "@/lib/api";
import { cleanUserText, evidenceSourceLabel, userFacingLabel } from "@/lib/display";
import { useRequireSession } from "@/lib/session";

type HomePayload = {
  ok: boolean;
  gap?: string;
  metrics: Record<string, number>;
  projects: Array<Record<string, unknown>>;
  recent_analyses: Array<Record<string, unknown>>;
  priority_risks: Array<Record<string, unknown>>;
  priority_severity_counts?: Record<string, number>;
  next_actions: Array<Record<string, unknown>>;
};

type MonitoringPayload = Record<string, unknown>;

function prioritySeverityClass(value: unknown) {
  const level = String(value || "").toLowerCase();
  if (level.includes("critical")) return "critical";
  if (level.includes("high")) return "high";
  if (level.includes("medium")) return "medium";
  if (level.includes("low")) return "low";
  return "needs_verification";
}

function displayName(email: string) {
  const part = email.split("@")[0]?.split(/[._-]/).filter(Boolean)[0] || "there";
  return part.charAt(0).toUpperCase() + part.slice(1);
}

function reportHref(analysisId: string) {
  return `/reports/${encodeURIComponent(analysisId)}`;
}

export default function HomePage() {
  const session = useRequireSession();
  const [data, setData] = useState<HomePayload | null>(null);
  const [monitoring, setMonitoring] = useState<MonitoringPayload | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [monitoringBusy, setMonitoringBusy] = useState(true);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const closeSettings = useCallback(() => setSettingsOpen(false), []);
  const accessToken = session?.access_token;

  useEffect(() => {
    if (!accessToken) return;
    let active = true;
    setBusy(true);
    setError("");
    fetchWorkspaceHome(accessToken)
      .then((payload) => {
        if (active) setData(payload);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Workspace data could not be loaded.");
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => { active = false; };
  }, [accessToken]);

  const latestAnalysis = data?.recent_analyses?.[0];
  const latestAnalysisId = String(latestAnalysis?.id || latestAnalysis?.analysis_id || "");

  useEffect(() => {
    if (!accessToken || !data) return;
    let active = true;
    setMonitoringBusy(true);
    fetchMonitoring(accessToken, latestAnalysisId || undefined)
      .then((payload) => {
        if (active) setMonitoring(payload);
      })
      .catch(() => {
        if (active) setMonitoring(null);
      })
      .finally(() => {
        if (active) setMonitoringBusy(false);
      });
    return () => { active = false; };
  }, [accessToken, data, latestAnalysisId]);

  if (!session) return null;

  const metrics = data?.metrics || {};
  const priorityRisks = data?.priority_risks || [];
  const recentAnalyses = data?.recent_analyses || [];
  const monitorMetrics = (monitoring?.metrics || {}) as Record<string, number>;
  const preferences = (monitoring?.preferences || {}) as Record<string, unknown>;
  const scheduler = (monitoring?.scheduler || {}) as Record<string, unknown>;
  const schedulerReady = scheduler.status === "ready";
  const trackedParts = Number(monitorMetrics.monitored_parts || 0);
  const alertCount = Number(monitorMetrics.active_alerts || 0);
  const lifecycleCount = Number(monitorMetrics.lifecycle_changes || 0);
  const priorityTotal = Number(metrics.priority_items ?? priorityRisks.length);
  const analysisId = String(monitoring?.analysis_id || latestAnalysisId);
  const monitoringHref = analysisId
    ? `/monitoring?analysis_id=${encodeURIComponent(analysisId)}`
    : "/monitoring";

  return (
    <Shell session={session}>
      <header className="cv-home-dashboard-heading">
        <div>
          <div className="cv-eyebrow">Workspace overview</div>
          <h1>Good afternoon, {displayName(session.email)}.</h1>
          <p>Your BOM reviews, engineering decisions, and monitoring signals in one place.</p>
        </div>
        <div className="cv-header-actions">
          <SecondaryLink href="/reports">Saved reports</SecondaryLink>
          <PrimaryLink href="/bom-analyzer">New BOM analysis</PrimaryLink>
        </div>
      </header>

      {busy ? <LoadingCard label="Loading your workspace…" /> : null}
      {error ? <div className="cv-error" role="alert">{error}</div> : null}

      {!busy && data ? (
        <>
          <div className="cv-home-dashboard-kpis" aria-label="Workspace summary">
            <Link className="cv-home-dashboard-kpi" href="/reports" aria-label={`${Number(metrics.saved_boms || 0)} saved BOMs`}>
              <KpiCard layout="dashboard" icon="layers" iconTone="blue" label="Saved BOMs" value={Number(metrics.saved_boms || 0)} status={{ label: "Workspace", tone: "blue" }} detail={`${Number(metrics.active_projects || 0)} active projects`} />
            </Link>
            <Link className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${trackedParts} tracked components`}>
              <KpiCard layout="dashboard" icon="chip" iconTone="green" label="Tracked components" value={monitoringBusy ? "…" : trackedParts} status={{ label: analysisId ? "Latest analysis" : "No saved analysis", tone: analysisId ? "blue" : "gray" }} detail={analysisId ? "Available to monitor" : "Analyze a BOM to get started"} />
            </Link>
            <Link className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${alertCount} monitoring alerts to review`}>
              <KpiCard layout="dashboard" icon="risk" iconTone="amber" label="Alerts to review" value={monitoringBusy ? "…" : alertCount} status={{ label: alertCount ? "Needs attention" : "No active alerts", tone: alertCount ? "amber" : "green" }} detail="Signals in the latest analysis" />
            </Link>
            <Link className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${lifecycleCount} lifecycle flags`}>
              <KpiCard layout="dashboard" icon="flag" iconTone="purple" label="Lifecycle flags" value={monitoringBusy ? "…" : lifecycleCount} status={{ label: lifecycleCount ? "Changes detected" : "No changes", tone: lifecycleCount ? "amber" : "green" }} detail="Signals in the latest analysis" />
            </Link>
          </div>

          <div className="cv-home-dashboard-primary-grid">
            <section className="cv-card pad cv-home-dashboard-alerts" aria-labelledby="home-attention-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Review queue</span><h2 id="home-attention-title">Needs attention</h2><p>Evidence-linked BOM findings that may need engineering review.</p></div>
                <Link className="cv-button small" href="/priority-queue">View full queue <span aria-hidden="true">→</span></Link>
              </div>
              {priorityRisks.length ? (
                <div className="cv-home-attention-table-wrap">
                  <table className="cv-home-attention-table">
                    <thead><tr><th>Component</th><th>Issue</th><th>Severity</th><th>Action</th></tr></thead>
                    <tbody>
                  {priorityRisks.slice(0, 4).map((item, index) => {
                    const level = String(item.risk_level || "Needs verification");
                    const id = String(item.analysis_id || "");
                    const mpn = String(item.mpn || "Component");
                    return (
                      <tr className={`cv-home-risk-row cv-home-risk-row--${prioritySeverityClass(level)}`} key={`${id}-${String(item.mpn || index)}`}>
                        <td><strong>{id ? <Link href={reportHref(id)}>{mpn}</Link> : mpn}</strong><small>{[userFacingLabel(item.project_name, ""), userFacingLabel(item.bom_name, "")].filter(Boolean).join(" · ") || evidenceSourceLabel(item.evidence_source)}</small></td>
                        <td className="cv-home-risk-issue">{item.why ? cleanUserText(item.why) : userFacingLabel(item.bom_name, "BOM finding")}</td>
                        <td><span className={`cv-home-severity-chip ${prioritySeverityClass(level)}`}>{level}</span></td>
                        <td>{id ? <Link className="cv-home-review-action" href={reportHref(id)}>Review <span aria-hidden="true">→</span></Link> : <span className="cv-badge gray">No report</span>}</td>
                      </tr>
                    );
                  })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="cv-home-queue-empty">
                  <span className="cv-home-empty-mark" aria-hidden="true">✓</span>
                  <div><strong>{Number(metrics.saved_analyses || 0) ? "No priority findings" : "Your review queue is ready"}</strong><p>{Number(metrics.saved_analyses || 0) ? "No high or medium priority findings are waiting in saved analyses." : "Analyze a BOM to see evidence-linked items that may need review."}</p></div>
                  {!Number(metrics.saved_analyses || 0) ? <PrimaryLink href="/bom-analyzer">Analyze a BOM</PrimaryLink> : null}
                </div>
              )}
              <div className="cv-home-queue-footer"><span>{priorityTotal} active {priorityTotal === 1 ? "signal" : "signals"} across this workspace</span><Link href="/engineering-decisions">Engineering decisions →</Link></div>
            </section>

            <section className="cv-card pad cv-home-dashboard-monitoring" aria-labelledby="home-monitoring-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Supplier and lifecycle signals</span><h2 id="home-monitoring-title">Monitoring</h2></div>
                <span className={`cv-badge ${schedulerReady ? "green" : "gray"}`}>{schedulerReady ? "Scheduled checks ready" : "Setup status"}</span>
              </div>
              <p className="cv-card-subtitle">{schedulerReady ? "Scheduled checks run for opted-in workspaces." : "Review supplier checks and alert delivery preferences for your workspace."}</p>
              <div className="cv-home-monitoring-summary">
                <div><span>Latest BOM</span><strong>{latestAnalysis ? userFacingLabel(latestAnalysis.bom_name || latestAnalysis.project_name || latestAnalysis.filename, "Saved analysis") : "No analysis yet"}</strong></div>
                <div><span>Last refresh</span><strong>{String((monitoring?.freshness as Record<string, unknown> | undefined)?.last_refresh_at || "Not refreshed")}</strong></div>
              </div>
              <div className="cv-home-monitoring-status">
                <span className={`cv-status-dot ${preferences.supplier_checks ? "is-on" : ""}`} aria-hidden="true" />
                <span>Automatic supplier checks</span><strong>{preferences.supplier_checks ? (schedulerReady ? "On" : "Opted in · awaiting setup") : "Off"}</strong>
              </div>
              <div className="cv-home-monitoring-actions">
                <button className="cv-button primary" type="button" onClick={() => setSettingsOpen(true)}>Monitoring settings</button>
                <Link className="cv-button" href={monitoringHref}>Open Monitoring</Link>
              </div>
            </section>
          </div>

          <div className="cv-home-dashboard-secondary-grid">
            <section className="cv-card pad cv-home-dashboard-recent" aria-labelledby="home-recent-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Saved work</span><h2 id="home-recent-title">Recent BOM reviews</h2><p>Open a saved analysis to continue reviewing its evidence.</p></div>
                <Link className="cv-button small" href="/reports">All reports <span aria-hidden="true">→</span></Link>
              </div>
              {recentAnalyses.length ? (
                <div className="cv-table-wrap cv-home-recent-table-wrap">
                  <table className="cv-table cv-home-recent-table">
                    <thead><tr><th>Project</th><th>BOM</th><th>Parts</th><th>Health</th><th>Report</th></tr></thead>
                    <tbody>
                      {recentAnalyses.slice(0, 5).map((analysis, index) => {
                        const id = String(analysis.id || analysis.analysis_id || "");
                        const score = analysis.health_score == null ? null : Math.round(Number(analysis.health_score));
                        const healthTone = score == null ? "gray" : score >= 80 ? "green" : score >= 60 ? "amber" : "red";
                        return (
                          <tr key={id || index}>
                            <td><strong>{userFacingLabel(analysis.project_name, "—")}</strong></td>
                            <td><strong>{userFacingLabel(analysis.bom_name || analysis.filename, "Saved BOM")}</strong><small>{analysis.revision ? `rev ${cleanUserText(analysis.revision)}` : ""}</small></td>
                            <td>{String(analysis.total_parts ?? "—")}</td>
                            <td>{score == null || !Number.isFinite(score) ? <span className="cv-home-health-chip is-gray">—</span> : <span className={`cv-home-health-chip is-${healthTone}`}>{score}<small>/100</small></span>}</td>
                            <td>{id ? <Link className="cv-home-report-action" href={reportHref(id)}>View report <span aria-hidden="true">→</span></Link> : "—"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : <div className="cv-empty" style={{ border: 0, padding: 0 }}>No saved analyses yet. <Link href="/bom-analyzer">Analyze a BOM</Link> to create the first review.</div>}
            </section>

            <section className="cv-card pad cv-home-workspace-pulse" aria-labelledby="home-pulse-title">
              <div className="cv-home-section-heading"><div><span className="cv-eyebrow">Workspace pulse</span><h2 id="home-pulse-title">Current review state</h2><p>Counts reflect saved workspace records.</p></div></div>
              <Link href="/engineering-decisions" className="cv-home-pulse-row"><span className="cv-home-pulse-icon is-blue" aria-hidden="true">✓</span><span><strong>Awaiting approvals</strong><small>Decision records assigned for review</small></span><b>{Number(metrics.awaiting_approvals || 0)}</b></Link>
              <Link href="/priority-queue" className="cv-home-pulse-row"><span className="cv-home-pulse-icon is-amber" aria-hidden="true">!</span><span><strong>Open blockers</strong><small>High-severity items not yet resolved</small></span><b>{Number(metrics.open_blockers || 0)}</b></Link>
              <Link href="/reports" className="cv-home-pulse-row"><span className="cv-home-pulse-icon" aria-hidden="true">▤</span><span><strong>Saved analyses</strong><small>Reports available to reopen</small></span><b>{Number(metrics.saved_analyses || 0)}</b></Link>
            </section>
          </div>

          <section className="cv-home-get-started" aria-labelledby="home-start-title">
            <div className="cv-home-get-started-heading"><div><span className="cv-eyebrow">Keep work moving</span><h2 id="home-start-title">Your engineering workflow</h2></div><span className="cv-home-workspace-count">{Number(metrics.saved_analyses || 0)} saved analyses</span></div>
            <div className="cv-home-workflow-steps">
              <Link href="/bom-analyzer" className="cv-home-workflow-step"><span>01</span><div><strong>Analyze a BOM</strong><small>Review supplier, lifecycle, and risk evidence.</small></div><b aria-hidden="true">→</b></Link>
              <Link href={latestAnalysisId ? reportHref(latestAnalysisId) : "/reports"} className="cv-home-workflow-step"><span>02</span><div><strong>Review the evidence</strong><small>Open a saved analysis and follow its findings.</small></div><b aria-hidden="true">→</b></Link>
              <button type="button" className="cv-home-workflow-step" onClick={() => setSettingsOpen(true)}><span>03</span><div><strong>Set up monitoring</strong><small>Choose how Cadivor checks and reports changes.</small></div><b aria-hidden="true">→</b></button>
            </div>
          </section>
        </>
      ) : null}

      <MonitoringSettingsDialog
        open={settingsOpen}
        session={session}
        analysisId={analysisId || undefined}
        onClose={closeSettings}
        onSaved={() => {
          if (accessToken) void fetchMonitoring(accessToken, analysisId || undefined).then(setMonitoring).catch(() => undefined);
        }}
      />
    </Shell>
  );
}
