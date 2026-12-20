"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Icon } from "@/components/Icons";
import { KpiCard } from "@/components/KpiCard";
import { LoadingCard } from "@/components/GapBanner";
import dynamic from "next/dynamic";
import { PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import { Shell } from "@/components/Shell";
import { fetchMonitoring, fetchPlanUsage, fetchWorkspaceHome, fetchWorkspaceHomeSummary } from "@/lib/api";
import { cleanUserText, userFacingLabel } from "@/lib/display";
import { useRequireSession } from "@/lib/session";
import { useHomeSummaryTiming, useReleaseTiming } from "@/lib/releaseTiming";
import { notifyHomeReady } from "@/lib/supabaseLoader";
import { useWorkspaceQuery, workspaceQueryKey } from "@/components/WorkspaceQueryProvider";
import { useQueryClient } from "@tanstack/react-query";
import { WorkspacePageSkeleton } from "@/components/WorkspacePageSkeleton";
import "./home-dashboard-fixes.css";

const MonitoringSettingsDialog = dynamic(
  () => import("@/components/MonitoringSettingsDialog").then(module => module.MonitoringSettingsDialog),
  { ssr: false },
);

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

function formatTimestamp(value: unknown, timeZone: string) {
  if (value == null || value === "") return "Not refreshed";
  const date = new Date(String(value));
  if (!Number.isFinite(date.getTime())) return "Not refreshed";
  return new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short", timeZone }).format(date);
}

function formatActivityTimestamp(value: unknown, timeZone: string) {
  if (value == null || value === "") return "";
  const date = new Date(String(value));
  if (!Number.isFinite(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone }).format(date);
}

function formatCreditMonth(value: string, withYear = false) {
  const date = new Date(`${value}-01T00:00:00Z`);
  if (!Number.isFinite(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    ...(withYear ? { year: "2-digit" as const } : {}),
    timeZone: "UTC",
  }).format(date);
}

function exportCreditUsage(history: Array<{ month: string; used: number }>) {
  const quote = (value: string | number) => `"${String(value).replace(/"/g, '""')}"`;
  const rows = [
    ["Month", "Included Ask Cadivor credits used"],
    ...history.map((point) => [formatCreditMonth(point.month, true), point.used]),
  ];
  const blob = new Blob([rows.map((row) => row.map(quote).join(",")).join("\r\n")], {
    type: "text/csv;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "cadivor-ask-cadivor-credit-usage.csv";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function HomePage() {
  const session = useRequireSession();
  useEffect(() => { performance.mark("cadivor:home-hydrated"); }, []);
  const homeQuery = useWorkspaceQuery(session, "/workspace/home?view=dashboard", fetchWorkspaceHome);
  const data = homeQuery.data as HomePayload | undefined;
  const summaryQuery = useWorkspaceQuery(data ? null : session, "/workspace/home?view=summary", fetchWorkspaceHomeSummary);
  const displayData = data || summaryQuery.data;
  const busy = homeQuery.isPending;
  const error = homeQuery.error?.message || "";
  const queryClient = useQueryClient();
  const usageQuery = useWorkspaceQuery(data ? session : null, "/plan-usage", fetchPlanUsage);
  const planUsage = usageQuery.data || null;
  const planUsageError = usageQuery.isError;
  const planUsageBusy = usageQuery.isPending;
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [creditHistoryRange, setCreditHistoryRange] = useState<"6" | "12">("12");
  const [timeZone, setTimeZone] = useState("UTC");
  const [greeting, setGreeting] = useState("Good morning");
  const closeSettings = useCallback(() => setSettingsOpen(false), []);
  const accessToken = session?.access_token;

  useEffect(() => {
    const browserTimeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    setTimeZone(browserTimeZone);
    const updateGreeting = () => {
      const hour = Number(new Intl.DateTimeFormat("en-US", {
        hour: "numeric",
        hourCycle: "h23",
        timeZone: browserTimeZone,
      }).format(new Date()));
      setGreeting(hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening");
    };
    updateGreeting();
    const interval = window.setInterval(updateGreeting, 60_000);
    return () => window.clearInterval(interval);
  }, []);

  const latestAnalysis = displayData?.recent_analyses?.[0];
  const latestAnalysisId = String(latestAnalysis?.id || latestAnalysis?.analysis_id || "");
  const monitoringPath = "/tools/monitoring" + (latestAnalysisId ? "?analysis_id=" + encodeURIComponent(latestAnalysisId) : "");
  const monitoringQuery = useWorkspaceQuery<MonitoringPayload>(data ? session : null, monitoringPath,
    token => fetchMonitoring(token, latestAnalysisId || undefined));
  const monitoring = monitoringQuery.data || null;
  const monitoringBusy = !displayData || monitoringQuery.isPending;

  useHomeSummaryTiming(Boolean(displayData));
  useReleaseTiming("/", Boolean(data) && !busy);
  useEffect(() => {
    if (!data || busy) return;
    let second = 0;
    const first = window.requestAnimationFrame(() => {
      second = window.requestAnimationFrame(notifyHomeReady);
    });
    return () => { window.cancelAnimationFrame(first); window.cancelAnimationFrame(second); };
  }, [data, busy]);

  if (!session) return <WorkspacePageSkeleton title="Home" />;

  const metrics = displayData?.metrics || {};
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
  const usage = (planUsage?.usage && typeof planUsage.usage === "object" ? planUsage.usage : {}) as Record<string, unknown>;
  const aiCredits = (usage.ai_credits && typeof usage.ai_credits === "object" ? usage.ai_credits : {}) as Record<string, unknown>;
  const creditHistory = (Array.isArray(usage.ai_credit_history) ? usage.ai_credit_history : [])
    .map((point) => {
      const row = point && typeof point === "object" ? point as Record<string, unknown> : {};
      return { month: String(row.month || ""), used: Math.max(0, Number(row.used || 0)) };
    })
    .filter((point) => /^\d{4}-\d{2}$/.test(point.month) && Number.isFinite(point.used));
  const visibleCreditHistory = creditHistory.slice(creditHistoryRange === "6" ? -6 : -12);
  const includedCreditsUsed = Math.max(0, Number(aiCredits.used || 0));
  const monthlyCreditAllowance = Math.max(0, Number(aiCredits.allowance || 0));
  const monthlyCreditsRemaining = Math.max(0, Number(aiCredits.remaining || 0));
  const prepaidCredits = Math.max(0, Number(aiCredits.topup_credits || 0));
  const creditsAreAdmin = aiCredits.is_admin === true;
  const chartMax = Math.max(4, Math.ceil(Math.max(0, ...visibleCreditHistory.map((point) => point.used)) / 4) * 4);
  const chartTicks = [chartMax, chartMax * 0.75, chartMax * 0.5, chartMax * 0.25, 0];
  const chartLeft = 48;
  const chartRight = 12;
  const chartTop = 12;
  const chartBottom = 38;
  const chartHeight = 180;
  const chartWidth = 1200;
  const plotWidth = chartWidth - chartLeft - chartRight;
  const plotHeight = chartHeight - chartTop - chartBottom;
  const analysisId = String(monitoring?.analysis_id || latestAnalysisId);
  const monitoringHref = analysisId
    ? `/monitoring?analysis_id=${encodeURIComponent(analysisId)}`
    : "/monitoring";
  const lastRefreshAt = String((monitoring?.freshness as Record<string, unknown> | undefined)?.last_refresh_at || "");
  const analysisById = new Map(recentAnalyses.map((analysis) => [String(analysis.id || analysis.analysis_id || ""), analysis]));
  const activityItems: Array<{ key: string; title: string; detail: string; href: string; timestamp: string }> = [];
  if (Number.isFinite(Date.parse(lastRefreshAt))) {
    activityItems.push({
      key: "supplier-refresh",
      title: "Supplier data refreshed",
      detail: latestAnalysis ? userFacingLabel(latestAnalysis.bom_name || latestAnalysis.project_name || latestAnalysis.filename, "Saved analysis") : "Workspace supplier check",
      href: monitoringHref,
      timestamp: lastRefreshAt,
    });
  }
  for (const analysis of recentAnalyses) {
    const timestamp = String(analysis.created_at || "");
    const id = String(analysis.id || analysis.analysis_id || "");
    if (!id || !Number.isFinite(Date.parse(timestamp))) continue;
    activityItems.push({
      key: "analysis-" + id,
      title: "BOM review saved",
      detail: [userFacingLabel(analysis.project_name, ""), userFacingLabel(analysis.bom_name || analysis.filename, "Saved BOM")].filter(Boolean).join(" · "),
      href: reportHref(id),
      timestamp,
    });
  }
  for (const [index, item] of priorityRisks.entries()) {
    const id = String(item.analysis_id || "");
    const analysis = analysisById.get(id);
    const timestamp = String(analysis?.created_at || "");
    const mpn = String(item.mpn || "Component");
    if (!id || !Number.isFinite(Date.parse(timestamp))) continue;
    activityItems.push({
      key: "finding-" + id + "-" + mpn + "-" + index,
      title: "Finding in " + mpn,
      detail: item.why ? cleanUserText(item.why) : userFacingLabel(item.bom_name, "Saved BOM finding"),
      href: reportHref(id),
      timestamp,
    });
  }
  activityItems.sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp));

  return (
    <Shell session={session}>
      <header className="cv-home-dashboard-heading">
        <div>
          <div className="cv-eyebrow">Workspace overview</div>
          <h1>{greeting}, {displayName(session.email)}.</h1>
          <p>Your BOM reviews, engineering decisions, and monitoring signals in one place.</p>
        </div>
        <div className="cv-header-actions">
          <SecondaryLink href="/reports">Saved reports</SecondaryLink>
          <PrimaryLink href="/bom-analyzer">New BOM analysis</PrimaryLink>
        </div>
      </header>

      {!displayData && busy ? <LoadingCard label="Loading your workspace…" /> : null}
      {error ? <div className="cv-error" role="alert">{error}</div> : null}

      {displayData ? (
          <div className="cv-home-dashboard-kpis" aria-label="Workspace summary">
            <Link prefetch={false} className="cv-home-dashboard-kpi" href="/reports" aria-label={`${Number(metrics.saved_boms || 0)} saved BOMs`}>
              <KpiCard layout="dashboard" icon="layers" iconTone="blue" label="Saved BOMs" value={Number(metrics.saved_boms || 0)} status={{ label: "Workspace", tone: "blue" }} detail={`${Number(metrics.active_projects || 0)} active projects`} />
            </Link>
            <Link prefetch={false} className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${trackedParts} tracked components`}>
              <KpiCard layout="dashboard" icon="chip" iconTone="green" label="Tracked components" value={monitoringBusy ? "…" : trackedParts} status={{ label: analysisId ? "Latest analysis" : "No saved analysis", tone: analysisId ? "blue" : "gray" }} detail={analysisId ? "Available to monitor" : "Analyze a BOM to get started"} />
            </Link>
            <Link prefetch={false} className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${alertCount} monitoring alerts to review`}>
              <KpiCard layout="dashboard" icon="risk" iconTone="amber" label="Alerts to review" value={monitoringBusy ? "…" : alertCount} status={{ label: monitoringBusy ? "Loading" : alertCount ? "Needs attention" : "No active alerts", tone: monitoringBusy ? "gray" : alertCount ? "amber" : "green" }} detail="Signals in the latest analysis" />
            </Link>
            <Link prefetch={false} className="cv-home-dashboard-kpi" href={monitoringHref} aria-label={`${lifecycleCount} lifecycle flags`}>
              <KpiCard layout="dashboard" icon="flag" iconTone="purple" label="Lifecycle flags" value={monitoringBusy ? "…" : lifecycleCount} status={{ label: monitoringBusy ? "Loading" : lifecycleCount ? "Changes detected" : "No changes", tone: monitoringBusy ? "gray" : lifecycleCount ? "amber" : "green" }} detail="Signals in the latest analysis" />
            </Link>
          </div>
      ) : null}

      {displayData && busy ? (
        <>
          {latestAnalysisId && (
            <section className="cv-card pad" aria-label="Latest saved BOM review">
              <div className="cv-eyebrow">Latest saved review</div>
              <h2>{userFacingLabel(latestAnalysis?.bom_name || latestAnalysis?.project_name || latestAnalysis?.filename, "Saved analysis")}</h2>
              <Link prefetch={false} className="cv-button small" href={reportHref(latestAnalysisId)}>Open saved review →</Link>
            </section>
          )}
          <LoadingCard label="Loading evidence and review queue…" />
        </>
      ) : null}
      {!busy && data ? (
        <>
          <div className="cv-home-dashboard-primary-grid">
            <section className="cv-card pad cv-home-dashboard-alerts" aria-labelledby="home-attention-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Review queue</span><h2 id="home-attention-title">Needs attention</h2><p>Evidence-linked BOM findings that may need engineering review.</p></div>
                <Link prefetch={false} className="cv-button small" href="/priority-queue">View full queue <span aria-hidden="true">→</span></Link>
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
                        <td><strong>{id ? <Link prefetch={false} href={reportHref(id)}>{mpn}</Link> : mpn}</strong></td>
                        <td className="cv-home-risk-issue">{item.why ? cleanUserText(item.why) : userFacingLabel(item.bom_name, "BOM finding")}</td>
                        <td><span className={`cv-home-severity-chip ${prioritySeverityClass(level)}`}>{level}</span></td>
                        <td>{id ? <Link prefetch={false} className="cv-home-review-action" href={reportHref(id)}>Review <span aria-hidden="true">→</span></Link> : <span className="cv-badge gray">No report</span>}</td>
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
              <div className="cv-home-queue-footer"><span>{priorityTotal} active {priorityTotal === 1 ? "signal" : "signals"} across this workspace</span><Link prefetch={false} href={latestAnalysisId ? `${reportHref(latestAnalysisId)}?panel=decisions` : "/reports"}>BOM decision records →</Link></div>
            </section>

            <section className="cv-card pad cv-home-dashboard-monitoring" aria-labelledby="home-monitoring-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Supplier and lifecycle signals</span><h2 id="home-monitoring-title">Monitoring</h2></div>
                <span className={`cv-badge ${schedulerReady ? "green" : "gray"}`}>{schedulerReady ? "Scheduled checks ready" : "Setup status"}</span>
              </div>
              <p className="cv-card-subtitle">{schedulerReady ? "Scheduled checks run for opted-in workspaces." : "Review supplier checks and alert delivery preferences for your workspace."}</p>
              <div className="cv-home-monitoring-summary">
                <div><span>Latest BOM</span><strong>{latestAnalysis ? userFacingLabel(latestAnalysis.bom_name || latestAnalysis.project_name || latestAnalysis.filename, "Saved analysis") : "No analysis yet"}</strong></div>
                <div><span>Last refresh</span><strong><time dateTime={Number.isFinite(Date.parse(lastRefreshAt)) ? lastRefreshAt : undefined}>{formatTimestamp(lastRefreshAt, timeZone)}</time></strong></div>
              </div>
              <div className="cv-home-monitoring-status">
                <span className={`cv-status-dot ${preferences.supplier_checks ? "is-on" : ""}`} aria-hidden="true" />
                <span>Automatic supplier checks</span><strong>{preferences.supplier_checks ? (schedulerReady ? "On" : "Opted in · awaiting setup") : "Off"}</strong>
              </div>
              <div className="cv-home-monitoring-actions">
                <button className="cv-button primary" type="button" onClick={() => setSettingsOpen(true)}>Monitoring settings</button>
                <Link prefetch={false} className="cv-button" href={monitoringHref}>Open Monitoring</Link>
              </div>
            </section>
          </div>

          <div className="cv-home-dashboard-secondary-grid">
            <section className="cv-card pad cv-home-dashboard-recent" aria-labelledby="home-recent-title">
              <div className="cv-home-section-heading">
                <div><span className="cv-eyebrow">Saved work</span><h2 id="home-recent-title">Recent BOM reviews</h2><p>Open a saved analysis to continue reviewing its evidence.</p></div>
                <Link prefetch={false} className="cv-button small" href="/reports">All reports <span aria-hidden="true">→</span></Link>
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
                        const healthStatus = String(analysis.health_status || "").trim();
                        const healthLabel = healthStatus || "Not scored";
                        const verificationCount = Number(analysis.needs_verification_count || 0);
                        const healthReason = healthStatus.toLowerCase().includes("verification")
                          ? verificationCount > 0
                            ? `Health score is withheld because ${verificationCount} component${verificationCount === 1 ? "" : "s"} need supplier evidence verification.`
                            : "Health score is withheld because supplier evidence is incomplete."
                          : "No health score was saved for this analysis.";
                        const projectName = userFacingLabel(analysis.project_name, "—");
                        return (
                          <tr key={id || index}>
                            <td><strong>{id ? <Link prefetch={false} className="cv-home-project-link" href={reportHref(id)}>{projectName}</Link> : projectName}</strong></td>
                            <td><strong>{userFacingLabel(analysis.bom_name || analysis.filename, "Saved BOM")}</strong><small>{analysis.revision ? `rev ${cleanUserText(analysis.revision)}` : ""}</small></td>
                            <td>{String(analysis.total_parts ?? "—")}</td>
                            <td>{score == null || !Number.isFinite(score) ? <span className="cv-home-health-chip is-gray" title={healthReason}>{healthLabel}</span> : <span className={`cv-home-health-chip is-${healthTone}`}>{score}<small>/100</small></span>}</td>
                            <td>{id ? <Link prefetch={false} className="cv-home-report-action" href={reportHref(id)}><Icon name="report" className="cv-home-report-icon" aria-hidden="true" />View report <span aria-hidden="true">→</span></Link> : "—"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : <div className="cv-empty" style={{ border: 0, padding: 0 }}>No saved analyses yet. <Link prefetch={false} href="/bom-analyzer">Analyze a BOM</Link> to create the first review.</div>}
            </section>

                        <section className="cv-card pad cv-home-workspace-activity" aria-labelledby="home-activity-title">
              <div className="cv-home-section-heading"><div><span className="cv-eyebrow">Recent updates</span><h2 id="home-activity-title">Workspace activity</h2><p>Current review state and recent saved work.</p></div></div>
              {activityItems.length ? (
                <ol className="cv-home-activity-list" aria-label="Recent workspace activity">
                  {activityItems.slice(0, 4).map((item) => (
                    <li className="cv-home-activity-item" key={item.key}>
                      <span className="cv-home-activity-dot" aria-hidden="true" />
                      <Link prefetch={false} href={item.href}>
                        <strong>{item.title}</strong>
                        <small>{item.detail}</small>
                        <time dateTime={item.timestamp}>{formatActivityTimestamp(item.timestamp, timeZone)}</time>
                      </Link>
                    </li>
                  ))}
                </ol>
              ) : <p className="cv-home-activity-empty">Save a BOM analysis or refresh supplier data to see activity here.</p>}
            </section>
          </div>

          <section className="cv-card pad cv-home-credit-usage" aria-labelledby="home-credit-usage-title">
            <div className="cv-home-credit-header">
              <div className="cv-home-credit-title">
                <span className="cv-home-credit-icon" aria-hidden="true"><Icon name="insight" /></span>
                <div>
                  <h2 id="home-credit-usage-title">Ask Cadivor credits</h2>
                  <p>Included monthly credits used by your account.</p>
                </div>
              </div>
              <div className="cv-home-credit-controls">
                <button
                  type="button"
                  className="cv-button small cv-home-credit-export"
                  onClick={() => exportCreditUsage(visibleCreditHistory)}
                  disabled={planUsageBusy || planUsageError || !visibleCreditHistory.length}
                >
                  Export usage history <Icon name="download" aria-hidden="true" />
                </button>
                <label className="cv-home-credit-range-label">
                  <span className="cv-sr-only">Credit usage period</span>
                  <select
                    className="cv-home-credit-range"
                    value={creditHistoryRange}
                    onChange={(event) => setCreditHistoryRange(event.target.value as "6" | "12")}
                  >
                    <option value="12">Last 12 months</option>
                    <option value="6">Last 6 months</option>
                  </select>
                </label>
              </div>
            </div>

            <div className="cv-home-credit-summary">
              {planUsageBusy ? (
                <span>Loading credit usage…</span>
              ) : planUsageError ? (
                <span role="status">Credit usage is temporarily unavailable. Refresh the page to try again.</span>
              ) : creditsAreAdmin ? (
                <span>Admin questions do not consume plan credits.</span>
              ) : monthlyCreditAllowance > 0 ? (
                <>
                  <strong>{includedCreditsUsed.toLocaleString()} <span>of {monthlyCreditAllowance.toLocaleString()} monthly credits used</span></strong>
                  <span>{monthlyCreditsRemaining.toLocaleString()} monthly credits remaining{prepaidCredits > 0 ? ` · ${prepaidCredits.toLocaleString()} prepaid credits` : ""}</span>
                </>
              ) : (
                <>
                  <strong>{includedCreditsUsed.toLocaleString()} <span>included credits used this month</span></strong>
                  <span>{prepaidCredits.toLocaleString()} prepaid credits available</span>
                </>
              )}
            </div>

            {!planUsageBusy && !planUsageError && visibleCreditHistory.length ? (
              <>
                <div className="cv-home-credit-legend"><span aria-hidden="true" />Included monthly credits used</div>
                <div className="cv-home-credit-chart-wrap">
                  <svg
                    className="cv-home-credit-chart"
                    viewBox={`0 0 ${chartWidth} ${chartHeight}`}
                    role="img"
                    aria-label={`Ask Cadivor included monthly credit usage over the last ${creditHistoryRange} months`}
                    preserveAspectRatio="none"
                  >
                    {chartTicks.map((tick, index) => {
                      const y = chartTop + ((chartMax - tick) / chartMax) * plotHeight;
                      return (
                        <g key={`${tick}-${index}`}>
                          <line x1={chartLeft} x2={chartWidth - chartRight} y1={y} y2={y} className="cv-home-credit-gridline" />
                          <text x={chartLeft - 10} y={y + 4} className="cv-home-credit-axis-label" textAnchor="end">{Math.round(tick)}</text>
                        </g>
                      );
                    })}
                    {visibleCreditHistory.map((point, index) => {
                      const slotWidth = plotWidth / visibleCreditHistory.length;
                      const barWidth = Math.min(30, slotWidth * 0.38);
                      const barHeight = point.used > 0 ? Math.max(2, (point.used / chartMax) * plotHeight) : 0;
                      const x = chartLeft + index * slotWidth + (slotWidth - barWidth) / 2;
                      const y = chartTop + plotHeight - barHeight;
                      const date = new Date(`${point.month}-01T00:00:00Z`);
                      const monthText = formatCreditMonth(point.month);
                      const yearText = Number.isFinite(date.getTime()) ? String(date.getUTCFullYear()) : point.month;
                      return (
                        <g key={point.month}>
                          {point.used > 0 ? (
                            <rect x={x} y={y} width={barWidth} height={barHeight} rx="4" className="cv-home-credit-bar">
                              <title>{`${monthText} ${yearText}: ${point.used.toLocaleString()} included credits used`}</title>
                            </rect>
                          ) : null}
                          <text x={chartLeft + index * slotWidth + slotWidth / 2} y={chartHeight - 9} className="cv-home-credit-month-label" textAnchor="middle">{monthText}</text>
                        </g>
                      );
                    })}
                  </svg>
                </div>
                <p className="cv-home-credit-note">Prepaid credits are shown in your balance and are not included in this monthly-plan usage chart.</p>
              </>
            ) : null}
            <Link prefetch={false} className="cv-home-credit-link" href="/ask-cadivor">Open Ask Cadivor <span aria-hidden="true">→</span></Link>
          </section>

          <section className="cv-home-get-started" aria-labelledby="home-start-title">
            <div className="cv-home-get-started-heading"><div><span className="cv-eyebrow">Your next steps</span><h2 id="home-start-title">Get started</h2></div><span className="cv-home-workspace-count">{Number(metrics.saved_analyses || 0)} saved analyses</span></div>
            <div className="cv-home-workflow-steps">
              <Link prefetch={false} href="/bom-analyzer" className="cv-home-workflow-step"><span>01</span><div><strong>Analyze a BOM</strong><small>Review supplier, lifecycle, and risk evidence.</small></div><b aria-hidden="true">→</b></Link>
              <Link prefetch={false} href={latestAnalysisId ? reportHref(latestAnalysisId) : "/reports"} className="cv-home-workflow-step"><span>02</span><div><strong>Review the evidence</strong><small>Open a saved analysis and follow its findings.</small></div><b aria-hidden="true">→</b></Link>
              <button type="button" className="cv-home-workflow-step" onClick={() => setSettingsOpen(true)}><span>03</span><div><strong>Set up monitoring</strong><small>Choose how Cadivor checks and reports changes.</small></div><b aria-hidden="true">→</b></button>
            </div>
          </section>
        </>
      ) : null}

      {settingsOpen && <MonitoringSettingsDialog
        open={settingsOpen}
        session={session}
        analysisId={analysisId || undefined}
        onClose={closeSettings}
        onSaved={() => {
          if (accessToken) void fetchMonitoring(accessToken, analysisId || undefined).then(result => queryClient.setQueryData(workspaceQueryKey(session, monitoringPath), result)).catch(() => undefined);
        }}
      />}
    </Shell>
  );
}
