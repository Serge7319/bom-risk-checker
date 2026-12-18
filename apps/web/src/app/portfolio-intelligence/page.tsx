"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { Shell } from "@/components/Shell";
import { PageHeader } from "@/components/PageHeader";
import { compareBomParts, fetchPortfolioSummary, fetchPortfolioDetails, fetchPortfolioCandidates, recordDecision, type PortfolioCandidate } from "@/lib/api";
import { cachedQuery, watchWorkspaceQuery } from "@/lib/queryCache";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";
import { useReleaseTiming } from "@/lib/releaseTiming";
import type { PortfolioPart, PortfolioProject, PortfolioSummary } from "@/lib/portfolioTypes";
import styles from "./portfolio.module.css";

type Panel = "summary" | "risk" | "blockers" | "lifecycle" | "sourcing" | "shared" | "decisions" | "alerts" | "projects" | "compare";
type Tab = "active" | "shared" | "history";
const titles: Record<Panel, string> = {
  summary: "Portfolio executive summary", risk: "Portfolio risks", blockers: "Cross-project component resolution",
  lifecycle: "Portfolio lifecycle audit", sourcing: "Supply & lead-time bottlenecks", shared: "Shared component leverage",
  decisions: "Portfolio governance", alerts: "Portfolio alert feed", projects: "Active projects", compare: "Compare projects",
};
const count = (n: number | null | undefined) => n == null ? "—" : n.toLocaleString();
const dollars = (n: number | null | undefined) => n == null ? "Not reported" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(n);
const weeks = (n: number | null | undefined) => n == null ? "—" : Math.round(n * 10) / 10 + " wks";
const obj = (v: unknown): Record<string, unknown> => v && typeof v === "object" ? v as Record<string, unknown> : {};

function Bar({ values }: { values: Array<[string, number, string]> }) {
  const total = values.reduce((n, [, value]) => n + value, 0);
  return <><div className="cv-bento-risk-bar" aria-label={values.map(([name, n]) => name + " " + n).join(", ")}>
    {values.map(([name, n, color]) => <i key={name} style={{ width: (total ? n / total * 100 : 0) + "%", background: color }} />)}
  </div><div className={styles.legend}>{values.map(([name, n, color]) =>
    <span key={name}><i style={{ background: color }} />{name} <b>{count(n)}</b></span>)}</div></>;
}
function Ring({ values, center, caption }: { values: Array<[string, number, string]>; center: string; caption: string }) {
  const total = values.reduce((n, [, value]) => n + value, 0);
  let position = 0;
  const stops = values.map(([, n, color]) => {
    const start = position; position += total ? n / total * 100 : 0;
    return color + " " + start + "% " + position + "%";
  });
  return <div className={styles.ring} style={{ background: total ? "conic-gradient(" + stops.join(",") + ")" : "#e2e8f0" }}>
    <span><b>{center}</b><small>{caption}</small></span>
  </div>;
}
function Card({ title, eyebrow, onClick, children }: { title: string; eyebrow: string; onClick: () => void; children: ReactNode }) {
  return <button type="button" className={"cv-bento-card " + styles.card} onClick={onClick}>
    <span className="cv-bento-expand" aria-hidden="true">↗</span>
    <span className="cv-bento-eyebrow">{eyebrow}</span><strong className="cv-bento-title">{title}</strong>
    <span className={styles.content}>{children}</span>
  </button>;
}
function exportPortfolio(data: PortfolioSummary) {
  const rows = [["Project", "BOM", "Revision", "Health", "Parts"], ...data.projects.map(p =>
    [p.project, p.bom_name || p.filename || "", p.revision || "", p.health_score ?? "", p.total_parts ?? ""])];
  const csv = rows.map(row => row.map(value => {
    const text = String(value);
    return '"' + ( /^[=+@\-\t\r]/.test(text) ? "'" + text : text).replaceAll('"', '""') + '"';
  }).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a"); a.href = url; a.download = "cadivor-portfolio-report.csv"; a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function ProjectTable({ rows }: { rows: PortfolioProject[] }) {
  return <div className={styles.tableWrap}><table className={styles.table}><thead><tr><th>Project</th><th>Revision</th><th>Health</th><th>Parts</th></tr></thead>
    <tbody>{rows.map(p => <tr key={p.id}><td><Link href={"/reports/" + encodeURIComponent(p.id)}>{p.project}</Link></td>
      <td>{p.revision || "—"}</td><td><span className={styles.badge}>{p.health_score == null ? "Needs verification" : Math.round(p.health_score) + "/100"}</span></td><td>{count(p.total_parts)}</td></tr>)}</tbody></table>
    {!rows.length && <p>No saved projects in this view.</p>}</div>;
}
function actionable(p: PortfolioPart) {
  return p.projects >= 2 && (p.obsolete || p.nrnd || (p.risk_score ?? 0) >= 30 ||
    p.stock === 0 || p.sources === 1 || (p.lead_weeks ?? 0) > 12);
}
function safeLink(value: string) {
  try { const u = new URL(value); return u.protocol === "https:" || u.protocol === "http:" ? u.href : undefined; }
  catch { return undefined; }
}
type PartView = "risk" | "lifecycle" | "sourcing" | "shared";
function PartTable({ rows, onSelect, kind = "shared" }: { rows: PortfolioPart[]; onSelect?: (p: PortfolioPart) => void; kind?: PartView }) {
  const headings = kind === "risk" ? ["Risk score", "Projects"] : kind === "lifecycle" ? ["Lifecycle", "Datasheet"] :
    kind === "sourcing" ? ["Available stock", "Sources", "Worst lead time"] : ["Projects", "Combined quantity", "Volume pooling"];
  return <div className={styles.tableWrap}><table className={styles.table}><thead><tr><th>Component</th>{headings.map(h => <th key={h}>{h}</th>)}<th>Action</th></tr></thead>
    <tbody>{rows.map(p => <tr key={p.mpn}><td><b>{p.mpn}</b><small>{p.manufacturer || "Manufacturer unreported"}</small></td>
      {kind === "risk" ? <><td><span className={styles.badge}>{p.risk_score == null ? "Unverified" : (p.risk_score >= 60 ? "High · " : "Medium · ") + Math.round(p.risk_score)}</span></td><td>{count(p.projects)}</td></> :
       kind === "lifecycle" ? <><td><span className={styles.badge}>{p.lifecycle_status || (p.obsolete ? "Obsolete / EOL" : p.nrnd ? "NRND" : "Unverified")}</span></td>
        <td>{p.datasheet_urls?.some(u => safeLink(u)) ? <a href={safeLink(p.datasheet_urls.find(u => Boolean(safeLink(u)))!)} target="_blank" rel="noreferrer">Datasheet ↗</a> : "Not reported"}</td></> :
       kind === "sourcing" ? <><td>{count(p.stock)}</td><td>{count(p.sources)}</td><td>{weeks(p.lead_weeks)}</td></> :
       <><td>{count(p.projects)}</td><td>{count(p.quantity)}</td><td><span className={styles.badge}>{p.pooling_opportunity ?
         "Saved tier · Save " + dollars(p.pooling_opportunity.savings) + " · " + p.pooling_opportunity.supplier : "No verified tier savings"}</span></td></>}
      <td>{onSelect && actionable(p) && <button className="cv-button small" onClick={() => onSelect(p)}>Resolve Across {p.projects} Projects</button>}</td></tr>)}</tbody></table>
    {!rows.length && <p>No matching components in the latest projects.</p>}</div>;
}

function DetailPanel({ kind, token, onSelect }: { kind: PartView | "decisions" | "alerts"; token: string; onSelect: (part: PortfolioPart) => void }) {
  const [rows, setRows] = useState<Array<Record<string, unknown>>>([]);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    let active = true;
    setBusy(true);
    fetchPortfolioDetails(token, kind, offset).then(result => {
      if (!active) return;
      setRows(previous => offset ? [...previous, ...result.rows] : result.rows);
      setMore(result.has_more); setError("");
    }).catch(e => { if (active) setError(e instanceof Error ? e.message : "Details unavailable."); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [kind, token, offset]);
  return <div>{error && <p role="alert">{error}</p>}
    {(kind === "risk" || kind === "lifecycle" || kind === "sourcing" || kind === "shared")
      ? <PartTable rows={rows as unknown as PortfolioPart[]} onSelect={onSelect} kind={kind} />
      : <div className={styles.tableWrap}><table className={styles.table}><thead><tr><th>Project</th><th>Record</th><th>Saved</th></tr></thead>
        <tbody>{rows.map(row => { const p = obj(row.payload); return <tr key={String(row.id)}><td><Link href={"/reports/" + encodeURIComponent(String(row.analysis_id))}>{String(row.project)}</Link></td>
          <td>{String(p.decision_label || p.message || p.part_a || p.alert_type || "Saved record")}</td><td>{String(row.created_at || "").slice(0, 10)}</td></tr>; })}</tbody></table></div>}
    {!busy && !rows.length && <p>No matching records.</p>}
    {more && <button className="cv-button" disabled={busy} onClick={() => setOffset(n => n + 100)}>Load more</button>}
    {busy && <p role="status">Loading details…</p>}
  </div>;
}

function Resolution({ part, token, reviewer, onDone }: { part: PortfolioPart; token: string; reviewer: string; onDone: () => void }) {
  const [suggestions, setSuggestions] = useState<PortfolioCandidate[]>([]);
  const [loadingSuggestions, setLoadingSuggestions] = useState(true);
  const [suggestionError, setSuggestionError] = useState("");
  const [suggestionAttempt, setSuggestionAttempt] = useState(0);
  const [rationale, setRationale] = useState("");
  const [alternate, setAlternate] = useState("");
  const [maker, setMaker] = useState("");
  const [comparisons, setComparisons] = useState<Array<{ id: string; comparison: Record<string, unknown> }>>([]);
  const [checks, setChecks] = useState<string[]>([]);
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState<string[]>([]);
  useEffect(() => {
    let active = true;
    setLoadingSuggestions(true); setSuggestionError("");
    const source = part.affected[0];
    if (!source) { setLoadingSuggestions(false); return; }
    fetchPortfolioCandidates(token, source.analysis_id, part.mpn).then(result => {
      if (active) setSuggestions(result.candidates);
    }).catch(e => { if (active) setSuggestionError(e instanceof Error ? e.message : "Candidate lookup unavailable."); })
      .finally(() => { if (active) setLoadingSuggestions(false); });
    return () => { active = false; };
  }, [token, part, suggestionAttempt]);
  function choose(candidate: PortfolioCandidate) {
    setAlternate(candidate.mpn); setMaker(candidate.manufacturer); setComparisons([]); setChecks([]);
    setRationale("Consider " + candidate.mpn + " for " + part.mpn + ". " + candidate.fit +
      ". Verified stock: " + count(candidate.stock) + "; RoHS: " + candidate.rohs_status +
      (candidate.price_delta == null ? "." : "; unit price delta: " + candidate.currency + " " + candidate.price_delta.toFixed(4) + ".") +
      " Confirm compatibility for each affected revision before approval.");
  }
  const required = [
    ["manufacturer_datasheet_reviewed", "Reviewed the manufacturer datasheet"],
    ["package_pinout_verified", "Verified package and pinout"],
    ["electrical_limits_verified", "Verified electrical limits"],
    ["system_firmware_assembly_verified", "Verified system, firmware and assembly compatibility"],
  ];
  async function compare() {
    setBusy(true); setError(""); setComparisons([]); setChecks([]); setSaved([]);
    try {
      const results = [];
      for (const project of part.affected) {
        const result = await compareBomParts(token, { analysis_id: project.analysis_id, part_a: part.mpn,
          manufacturer_a: part.manufacturer, candidates: [{ mpn: alternate.trim(), manufacturer: maker.trim() }] });
        const candidates = Array.isArray(result.candidates) ? result.candidates : [];
        const comparison = obj(obj(candidates[0]).comparison);
        if (!comparison.snapshot_token || comparison.analysis_id !== project.analysis_id ||
          String(comparison.part_a).toLowerCase() !== part.mpn.toLowerCase() ||
          String(comparison.part_b).toLowerCase() !== alternate.trim().toLowerCase()) {
          throw new Error("A comparison could not be verified for " + project.project + ". Review the alternate and retry.");
        }
        results.push({ id: project.analysis_id, comparison });
      }
      setComparisons(results);
    } catch (e) { setError(e instanceof Error ? e.message : "Comparison failed."); }
    finally { setBusy(false); }
  }
  async function approve() {
    setBusy(true); setError("");
    try {
      for (const item of comparisons) {
        if (saved.includes(item.id)) continue;
        await recordDecision(token, { analysis_id: item.id, part_a: part.mpn, part_b: alternate.trim(),
          manufacturer_a: part.manufacturer, manufacturer_b: maker.trim(), decision: "approve_alternate",
          reviewer, rationale: (rationale.trim() || "Cross-project alternate reviewed for " + part.mpn + ".") + " " + evidence.trim(),
          validation_checks: checks, verification_evidence: evidence.trim(), qualification_workflow: "component-qualification-v1",
          comparison_snapshot: item.comparison });
        setSaved(current => [...current, item.id]);
      }
      onDone();
    } catch (e) { setError(e instanceof Error ? e.message : "Approval could not be saved for every project."); }
    finally { setBusy(false); }
  }
  return <div className={styles.resolution}><h3>{part.mpn}</h3><p>Review the alternate separately against each affected revision. Approval records an EDR for each project.</p>
    <ul>{part.affected.map(p => <li key={p.analysis_id}>{p.project} {saved.includes(p.analysis_id) ? "· Recorded" : ""}</li>)}</ul>
    <section className={styles.suggestions}><h4>Suggested alternates</h4>
      {loadingSuggestions ? <p role="status">Checking authorized supplier evidence…</p> :
        suggestionError ? <p role="alert">{suggestionError} <button className="cv-button small" onClick={() => setSuggestionAttempt(n => n + 1)}>Retry</button></p> :
        !suggestions.length ? <p>No verified active, RoHS-compliant candidate was returned. You can enter an MPN for comparison.</p> :
        suggestions.map(c => <button type="button" key={c.mpn} className={styles.suggestion} disabled={busy || saved.length > 0} onClick={() => choose(c)}>
          <b>{c.mpn} · {c.manufacturer}</b><small>{count(c.stock)} in stock · {c.lifecycle_status} · RoHS {c.rohs_status}</small>
          <small>{c.unit_price == null ? "Price not reported" : c.currency + " " + c.unit_price.toFixed(4) + " / unit"}{c.price_delta == null ? "" : " · Δ " + c.price_delta.toFixed(4)} · {c.fit}</small>
        </button>)}
    </section>
    <label>Alternate MPN<input value={alternate} disabled={busy || saved.length > 0} onChange={e => { setAlternate(e.target.value); setComparisons([]); setChecks([]); setRationale(""); }} /></label>
    <label>Manufacturer<input value={maker} disabled={busy || saved.length > 0} onChange={e => { setMaker(e.target.value); setComparisons([]); setChecks([]); }} /></label>
    <label>Rationale<textarea value={rationale} onChange={e => setRationale(e.target.value)} /></label>
    <button className="cv-button primary" disabled={busy || !alternate.trim() || saved.length > 0} onClick={() => void compare()}>Compare across projects</button>
    {comparisons.map(c => <details key={c.id}><summary>{part.affected.find(p => p.analysis_id === c.id)?.project} · comparison</summary>
      <p>{String(c.comparison.finding || "Needs verification")}</p>
      <pre>{JSON.stringify(c.comparison.rows || [], null, 2)}</pre></details>)}
    {comparisons.length > 0 && <><h3>Engineering sign-off</h3>{required.map(([key, label]) => <label key={key} className={styles.check}>
      <input type="checkbox" checked={checks.includes(key)} onChange={e => setChecks(old => e.target.checked ? [...old, key] : old.filter(k => k !== key))} />{label}</label>)}
      <label>Evidence for all reviewed projects<textarea value={evidence} onChange={e => setEvidence(e.target.value)} /></label>
      <button className="cv-button primary" disabled={busy || checks.length !== required.length || !evidence.trim()} onClick={() => void approve()}>
        {busy ? "Recording…" : "Record approvals (" + (comparisons.length - saved.length) + ")"}</button></>}
    {error && <p role="alert" className="cv-error">{error}</p>}
  </div>;
}

export default function PortfolioPage() {
  const session = useRequireSession();
  const [data, setData] = useState<PortfolioSummary>();
  const [error, setError] = useState("");
  const [panel, setPanel] = useState<Panel | null>(null);
  const [tab, setTab] = useState<Tab>("active");
  const [hideHistory, setHideHistory] = useState(true);
  const [selected, setSelected] = useState<PortfolioPart | null>(null);
  const [refresh, setRefresh] = useState(0);
  const token = session?.access_token;
  useEffect(() => {
    if (!token) return;
    return watchWorkspaceQuery(token, "/api/portfolio/summary", fetchPortfolioSummary, setData);
  }, [token]);
  useEffect(() => {
    if (!token) return;
    let active = true;
    const cached = cachedQuery<PortfolioSummary>(token, "/api/portfolio/summary");
    if (cached) setData(cached);
    fetchPortfolioSummary(token).then(d => { if (active) { setData(d); setError(""); } })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : "Portfolio could not load."); });
    return () => { active = false; };
  }, [token, refresh]);
  useEffect(() => {
    if (!panel) return;
    const close = (e: KeyboardEvent) => { if (e.key === "Escape") { setPanel(null); setSelected(null); } };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [panel]);
  useReleaseTiming("/portfolio-intelligence", Boolean(data));

  if (!session) return null;
  const m = data?.metrics;
  const risk: Array<[string, number, string]> = [["Low", m?.low || 0, "#249673"], ["Medium", m?.medium || 0, "#d28a18"], ["High", m?.high || 0, "#c64d58"], ["Verify", (m?.unique_parts || 0) - (m?.assessed || 0), "#95a2b3"]];
  const life: Array<[string, number, string]> = [["Active", m?.active || 0, "#249673"], ["NRND", m?.nrnd || 0, "#d28a18"], ["Obsolete / EOL", m?.obsolete || 0, "#c64d58"], ["Unverified", m?.lifecycle_unknown || 0, "#95a2b3"]];
  const percent = m?.unique_parts ? Math.round(m.assessed / m.unique_parts * 100) : 0;
  const open = (p: Panel) => { setSelected(null); setPanel(p); };
  const activeTab = hideHistory ? tab : tab === "active" ? "history" : tab;
  return <Shell session={session}><div className={styles.page}>
    <PageHeader meta={PAGE_META.portfolio} />
    {error && <p role="alert" className="cv-error">{error}</p>}
    {!data && !error && <div className={styles.loading} role="status">Loading portfolio intelligence…</div>}
    {data && m && <>
      <section className={styles.grid} aria-label="Portfolio command center">
        <Card eyebrow="Executive overview" title="Portfolio health & spend" onClick={() => open("summary")}>
          <span className={styles.row}><Ring values={[["Assessed", m.assessed, "#3774d4"], ["Unverified", m.unique_parts - m.assessed, "#e2e8f0"]]} center={percent + "%"} caption="Assessed" />
            <span><small>Total active portfolio spend</small><b className={styles.big}>{dollars(data.spend.total)}</b>
              <small>{count(data.projects.length)} unique projects · {count(m.unique_parts)} unique parts</small></span></span>
          {data.spend.priced < data.spend.lines && <small>Partial recorded USD spend · {data.spend.priced}/{data.spend.lines} lines priced</small>}
        </Card>
        <Card eyebrow="Risk exposure" title="Cross-portfolio risk" onClick={() => open("risk")}>
          <Bar values={risk} /><small>Unique parts in latest active projects</small>
        </Card>
        <Card eyebrow="Action required" title="Top cross-project blockers" onClick={() => open("blockers")}>
          {data.blockers.length ? data.blockers.slice(0, 3).map(p => <span className={styles.listRow} key={p.mpn}><b>{p.mpn}</b><em>{p.projects} projects</em></span>) : <small>No verified shared blockers found</small>}
        </Card>
        <Card eyebrow="Lifecycle & obsolescence" title="Portfolio lifecycle audit" onClick={() => open("lifecycle")}>
          <span className={styles.row}><Ring values={life} center={(m.unique_parts ? Math.round(m.active / m.unique_parts * 100) : 0) + "%"} caption="Active" />
            <span className={styles.legend}>{life.map(([name, n, color]) => <span key={name}><i style={{ background: color }} />{name} <b>{count(n)}</b></span>)}</span></span>
        </Card>
        <Card eyebrow="Sourcing exposure" title="Supply & lead-time exposure" onClick={() => open("sourcing")}>
          <span className={styles.metrics}>{[["Worst lead time", weeks(m.worst_lead)], ["Zero stock", count(m.zero_stock)], ["Single source", count(m.single_source)]].map(([label, value]) =>
            <span key={label}><b>{value}</b><small>{label}</small></span>)}</span>
          <span className={styles.blocks}>{Array.from({ length: 12 }, (_, i) => <i key={i} style={{ opacity: m.unique_parts ? Math.max(.15, m.assessed / m.unique_parts) : .15 }} />)}</span>
        </Card>
        <Card eyebrow="Volume pooling" title="Shared component leverage" onClick={() => open("shared")}>
          {data.shared.length ? data.shared.slice(0, 3).map(p => <span className={styles.listRow} key={p.mpn}><b>{p.mpn}</b><em>{count(p.quantity)} qty</em></span>) : <small>No components shared across projects</small>}
          <small>Quantities across distinct latest projects</small>
        </Card>
        <Card eyebrow="Governance" title="Engineering decisions" onClick={() => open("decisions")}>
          <span className={styles.metrics}><span><b>{count(data.decisions.open)}</b><small>Open gates</small></span><span><b>{count(data.decisions.approved)}</b><small>Approved alts</small></span></span>
          <small>{count(data.decisions.recorded)} recorded decisions on latest revisions</small>
          {data.decisions.recent?.[0] && <small>{data.decisions.recent[0].decision} · {data.decisions.recent[0].part_a}</small>}
        </Card>
        <Card eyebrow="Continuous monitoring" title="Monitoring & alerts" onClick={() => open("alerts")}>
          <b>{data.monitoring.enabled_projects ? "● Monitoring enabled" : "Monitoring not enabled"}</b>
          <small>{count(data.alerts.weekly)} alerts in the last 7 days</small><span className={styles.link}>Review monitor signals →</span>
        </Card>
        <div className={"cv-bento-card " + styles.card}>
          <button className={styles.cardHead} onClick={() => open("projects")}><span className="cv-bento-expand">↗</span><span className="cv-bento-eyebrow">Portfolio actions</span><strong className="cv-bento-title">Active projects & revisions</strong></button>
          <span className={styles.content}><b>{count(data.projects.length)} active projects</b><small>Latest revisions only</small>
            <button className={styles.pill} aria-pressed={hideHistory} onClick={() => { setHideHistory(!hideHistory); setTab("active"); }}>Hide historical runs: {hideHistory ? "ON" : "OFF"}</button>
            <span className={styles.actions}><button className="cv-button small" onClick={() => open("compare")}>Compare projects</button>
              <button className="cv-button small primary" onClick={() => exportPortfolio(data)}>Export report</button></span></span>
        </div>
      </section>
      <section className={styles.section}><div className={styles.tabs} role="tablist" aria-label="Portfolio tables">
        {([["active", "Active Projects", data.projects.length], ["shared", "Shared Components", data.shared.length], ["history", "All Historical Revisions", data.history.length]] as const).map(([key, label, n]) =>
          <button key={key} role="tab" aria-selected={activeTab === key} className={styles.pill} onClick={() => { setTab(key); if (key === "active") setHideHistory(true); }}>{label} ({n})</button>)}
      </div>{activeTab === "shared" ? <DetailPanel kind="shared" token={session.access_token} onSelect={p => { setPanel("blockers"); setSelected(p); }} /> :
        <ProjectTable rows={activeTab === "history" ? data.history : data.projects} />}</section>
    </>}
    {panel && data && <div className={"cv-bento-overlay" + (panel === "blockers" ? " cv-bento-decision-overlay" : "")} onMouseDown={e => { if (e.target === e.currentTarget) setPanel(null); }}>
      <aside className={"cv-bento-drawer" + (panel === "blockers" ? " " + styles.modal : "")} role="dialog" aria-modal="true" aria-label={titles[panel]}>
        <header className="cv-bento-drawer-head"><div><span className="cv-bento-eyebrow">Portfolio Intelligence</span><h2>{titles[panel]}</h2></div>
          <button className="cv-bento-close" aria-label="Close details" onClick={() => setPanel(null)}>×</button></header>
        <div className="cv-bento-drawer-body">
          {panel === "summary" && <><p>Recorded USD spend: {dollars(data.spend.total)} · {data.spend.priced}/{data.spend.lines} priced lines. Totals reflect saved quantities and prices.</p><ProjectTable rows={data.projects} /></>}
          {(panel === "risk" || panel === "lifecycle" || panel === "sourcing" || panel === "shared" || panel === "decisions" || panel === "alerts") &&
            <DetailPanel key={panel} kind={panel} token={session.access_token} onSelect={p => { setPanel("blockers"); setSelected(p); }} />}
          {panel === "blockers" && (selected ? <Resolution key={selected.mpn} part={selected} token={session.access_token} reviewer={session.email} onDone={() => { setPanel(null); setSelected(null); setRefresh(n => n + 1); }} /> :
            <PartTable rows={data.blockers} onSelect={setSelected} />)}
          {(panel === "projects" || panel === "compare") && <ProjectTable rows={data.projects} />}
        </div>
      </aside>
    </div>}
  </div></Shell>;
}
