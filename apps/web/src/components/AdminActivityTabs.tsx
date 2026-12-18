"use client";

import { useEffect, useState, type ReactNode } from "react";
import { fetchAdminHistory, fetchAdminReport } from "@/lib/api";
import type { AdminHistory, HistoryBom } from "@/lib/adminIntelligence";

const tabs = ["Overview & Account Telemetry", "BOMs & Free Audits", "Navigation & Feature Usage", "Decisions & Exports"];

function date(value?: string | null) {
  return value ? new Date(value).toLocaleString() : "Not recorded";
}

export function AdminActivityTabs({ token, userId, children }: {
  token: string; userId: string; children: ReactNode;
}) {
  const [tab, setTab] = useState(0);
  const [history, setHistory] = useState<AdminHistory | null>(null);
  const [error, setError] = useState("");
  const [report, setReport] = useState<Record<string, unknown> | null>(null);
  const [reportError, setReportError] = useState("");
  const [loadingReport, setLoadingReport] = useState("");
  useEffect(() => {
    let active = true;
    setHistory(null); setError(""); setReport(null); setTab(0);
    void fetchAdminHistory(token, userId).then(result => {
      if (active) setHistory(result.history);
    }).catch(cause => {
      if (active) setError(cause instanceof Error ? cause.message : "History is unavailable.");
    });
    return () => { active = false; };
  }, [token, userId]);

  async function inspect(bom: HistoryBom) {
    setLoadingReport(bom.id); setReportError(""); setReport(null);
    try { setReport((await fetchAdminReport(token, userId, bom)).report); }
    catch (cause) { setReportError(cause instanceof Error ? cause.message : "Report unavailable."); }
    finally { setLoadingReport(""); }
  }
  const parts = report && (Array.isArray(report.parts) ? report.parts :
    Array.isArray(report.results) ? report.results : []);
  return <div style={{ marginTop: 16 }}>
    <div role="tablist" aria-label="User activity" style={{ display: "flex", flexWrap: "wrap", gap: 6, borderBottom: "1px solid #dce4ef", paddingBottom: 10 }}>
      {tabs.map((label, index) => <button key={label} type="button" role="tab"
        aria-selected={tab === index} className={`cv-button${tab === index ? " primary" : ""}`}
        onClick={() => { setTab(index); setReport(null); setReportError(""); }}>{label}</button>)}
    </div>
    {error && <p className="cv-error" role="alert">{error}</p>}
    {!history && !error && <p role="status">Loading activity history…</p>}
    <div role="tabpanel" style={{ paddingTop: 14 }}>
      {tab === 0 && <>
        {history && <dl style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(180px,1fr))", gap: 12 }}>
          {[
            ["Company domain", history.overview.company_domain],
            ["Acquisition source", history.overview.source],
            ["API credits consumed", history.overview.credits],
            ["Supplier lookups recorded", history.overview.supplier_lookups],
            ["Last recorded activity", date(history.overview.last_active_at)],
          ].map(([label, value]) => <div key={label} className="cv-card pad"><dt>{label}</dt><dd>{String(value ?? "Not recorded")}</dd></div>)}
        </dl>}
        {children}
      </>}
      {tab === 1 && history && <>
        {history.boms.length === 0 && <p>No attributed BOMs or free audits were found.</p>}
        {history.boms.map(bom => <article className="cv-card pad" key={`${bom.kind}-${bom.id}`} style={{ marginBottom: 10 }}>
          <strong>{bom.project_name || bom.filename || "Unnamed BOM"}</strong>
          <p>{bom.kind === "free_audit" ? "Free audit" : "Saved analysis"} · {bom.filename || "Filename unavailable"}</p>
          <p>{bom.total_parts ?? "—"} components · {date(bom.created_at)} · Health {bom.health_score ?? "unavailable"} · {bom.high_risk_count ?? "—"} high risk</p>
          <button type="button" className="cv-button" disabled={!bom.available || Boolean(loadingReport)}
            onClick={() => void inspect(bom)}>{loadingReport === bom.id ? "Loading…" : "View BOM / Report (Admin Read-Only)"}</button>
          {!bom.available && <p className="cv-small-note">Report details have expired.</p>}
        </article>)}
        {reportError && <p className="cv-error" role="alert">{reportError}</p>}
        {report && <section className="cv-card pad" aria-label="Read-only report">
          <button type="button" className="cv-button" onClick={() => setReport(null)}>Close report</button>
          <h3>Report inspection</h3>
          <p>{String(report.filename || "")}</p>
          {(parts || []).map((part: unknown, index: number) => <details key={index} style={{ padding: 8, borderBottom: "1px solid #dce4ef" }}>
            <summary>{String((part as Record<string, unknown>).MPN || (part as Record<string, unknown>).mpn || `Component ${index + 1}`)}</summary>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(part, null, 2)}</pre>
          </details>)}
        </section>}
      </>}
      {tab === 2 && history && <>
        {!history.events.length && <p>No activity has been recorded.</p>}
        {Object.entries(history.events.reduce<Record<string, number>>((sessions, event) => {
          if (event.session_id && event.duration_ms) sessions[event.session_id] = (sessions[event.session_id] || 0) + event.duration_ms;
          return sessions;
        }, {})).map(([id, duration]) => <p key={id} className="cv-small-note">
          Session {id.slice(0, 8)} · {Math.round(duration / 1000)}s active
        </p>)}
        {history.events.map(event => <article key={event.id} className="cv-card pad" style={{ marginBottom: 8 }}>
          <strong>{event.event_type.replaceAll("_", " ")}</strong> {event.page || ""}
          <div>{date(event.created_at)}{event.duration_ms ? ` · ${Math.round(event.duration_ms / 1000)}s` : ""}</div>
          {typeof event.metadata.parts === "number" && <div>{event.metadata.parts} components</div>}
        </article>)}
      </>}
      {tab === 3 && history && <>
        {!history.decisions.length && !history.events.some(e => ["report_exported", "alternates_compared"].includes(e.event_type)) && <p>No decisions or exports recorded.</p>}
        {history.decisions.map(d => <article className="cv-card pad" key={d.id}>
          <strong>Engineering decision · {d.part_a || "Component"}</strong>
          <p>{d.decision || "Decision"} · {date(d.created_at)}</p>
          {d.record && <details><summary>Decision details</summary>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(d.record, null, 2)}</pre>
          </details>}
        </article>)}
        {history.events.filter(e => ["report_exported", "alternates_compared"].includes(e.event_type)).map(e =>
          <article className="cv-card pad" key={e.id}><strong>{e.event_type.replaceAll("_", " ")}</strong>
            <p>{String(e.metadata.format || "")} · {date(e.created_at)}</p></article>)}
      </>}
    </div>
  </div>;
}
