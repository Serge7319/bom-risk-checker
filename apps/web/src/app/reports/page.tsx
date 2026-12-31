"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Shell } from "@/components/Shell";
import { Icon, type IconName } from "@/components/Icons";
import { lazy } from "react";
const ReportsPublicAudit = lazy(() => import("@/components/ReportsPublicAudit").then(m => ({ default: m.ReportsPublicAudit })));
import { LoadingCard } from "@/components/GapBanner";
import { useRequireSession } from "@/lib/session";
import { useReleaseTiming } from "@/lib/releaseTiming";
import { invalidateWorkspaceQueries, invalidateWorkspaceQuery } from "@/lib/queryCache";
import { useWorkspaceQuery, workspaceQueryKey } from "@/components/WorkspaceQueryProvider";
import { useQueryClient } from "@tanstack/react-query";
import { WorkspacePageSkeleton } from "@/components/WorkspacePageSkeleton";
import { deleteProject, deleteReport, fetchReportDirectory, moveBom, renameBom, renameProject,
  renameReportDisplay, type DirectoryRun } from "@/lib/api";
import { formatDirectoryCost, formatDirectoryDate, reportUpdatedAt, groupDirectory, currentExportableRunIds, matchesDirectory, riskStatus, runTitle } from "@/lib/reportDirectory";

type Save = (name: string) => Promise<void>;

function InlineName({ value, onSave, label, startEditing, onEnd }: { value: string; onSave: Save; label: string; startEditing: boolean; onEnd: () => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [saving, setSaving] = useState(false);
  const finished = useRef(false);
  useEffect(() => {
    if (startEditing) { finished.current = false; setDraft(value); setEditing(true); }
  }, [startEditing, value]);
  async function finish(cancel = false) {
    if (finished.current) return;
    finished.current = true;
    const next = draft.trim();
    if (cancel || !next || next === value) { setEditing(false); onEnd(); return; }
    setSaving(true);
    try { await onSave(next); setEditing(false); onEnd(); }
    catch { setEditing(true); finished.current = false; }
    finally { setSaving(false); }
  }
  return editing ? (
    <input className="rd-inline-input" aria-label={label} autoFocus maxLength={160} value={draft}
      disabled={saving} onClick={e => e.stopPropagation()} onChange={e => setDraft(e.target.value)}
      onBlur={() => void finish()} onKeyDown={e => {
        e.stopPropagation();
        if (e.key === "Enter") { e.preventDefault(); void finish(); }
        if (e.key === "Escape") { e.preventDefault(); void finish(true); }
      }} />
  ) : (
    <button type="button" className="rd-name" title={label} onClick={e => {
      e.stopPropagation(); finished.current = false; setDraft(value); setEditing(true);
    }}>{value}<span className="rd-pencil" aria-hidden="true">✎</span></button>
  );
}

function RiskBar({ run }: { run: DirectoryRun }) {
  const high = run.high_risk_count ?? 0, medium = run.medium_risk_count ?? 0, low = run.low_risk_count ?? 0;
  const unknown = Math.max(0, (run.total_parts ?? 0) - high - medium - low);
  const status = riskStatus(run);
  const total = high + medium + low + unknown;
  return <div className="rd-risk" title={`High: ${high} · Medium: ${medium} · Low: ${low} · Unverified: ${unknown}`}>
    <div className="rd-risk-track" aria-label="Risk distribution">
      {[[low, "low"], [medium, "medium"], [high, "high"], [unknown, "unknown"]].map(([n, color]) =>
        Number(n) > 0 && <span key={String(color)} className={String(color)} style={{ flex: Number(n) }} />)}
    </div>
    <span className={`rd-badge ${status === "High risk" ? "red" : status === "Medium risk" || status === "Needs verification" ? "amber" : "green"}`}>
      {high ? `${high} High Risk` : status === "Medium risk" ? `${medium} Medium Risk` : status}
    </span>
    {!total && <span className="rd-muted">No risk data</span>}
  </div>;
}

function UpdatedDate({ timestamp }: { timestamp: number | null }) {
  return <div className="rd-updated">
    {timestamp === null ? "—" : <time dateTime={new Date(timestamp).toISOString()}>{formatDirectoryDate(timestamp)}</time>}
  </div>;
}

function downloadSummary(runs: DirectoryRun[]) {
  const cell = (v: unknown) => {
    let text = String(v ?? "");
    if (/^[=+@\-\t\r]/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
  };
  const rows = [["Project", "BOM", "Revision", "Report title", "Total cost USD", "Priced lines", "Total parts", "Risk", "Saved"],
    ...runs.map(r => [r.project_name, r.bom_name, r.revision, runTitle(r), r.total_cost, r.priced_lines, r.total_parts, riskStatus(r), r.created_at])];
  const blob = new Blob([rows.map(row => row.map(cell).join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob), a = document.createElement("a");
  a.href = url; a.download = "cadivor-project-summary.csv"; a.click(); URL.revokeObjectURL(url);
}

function Directory() {
  const session = useRequireSession();
  const searchParams = useSearchParams();
  const incomingSearch = (searchParams.get("search") || "").trim().slice(0, 160);
  const token = session?.access_token || "";
  const queryClient = useQueryClient();
  const directoryQuery = useWorkspaceQuery(session, "/report-directory", fetchReportDirectory);
  const [runs, setRuns] = useState<DirectoryRun[]>([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [mode, setMode] = useState<"projects" | "runs">(incomingSearch ? "runs" : "projects");
  const [query, setQuery] = useState(incomingSearch);
  const [projectFilter, setProjectFilter] = useState("all");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState("modified");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [menu, setMenu] = useState("");
  const [renameTarget, setRenameTarget] = useState("");
  const [auditReady, setAuditReady] = useState(false);
  useEffect(() => {
    if (busy || error || !session) return;
    let second = 0;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => setAuditReady(true));
    });
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(second); };
  }, [busy, error, session]);
  const [moveTarget, setMoveTarget] = useState("");
  const [moveProject, setMoveProject] = useState("");
  useEffect(() => {
    setQuery(incomingSearch);
    if (incomingSearch) {
      setMode("runs");
      setProjectFilter("all");
      setStatus("all");
    }
  }, [incomingSearch]);
  const request = useRef(0);
  const lastSnapshot = useRef("");
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const notify = useCallback((message: string) => {
    setToast(message);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(""), 3500);
  }, []);
  const load = useCallback(async (fresh = false) => {
    if (!token) return;
    const seq = ++request.current;
    if (fresh) invalidateWorkspaceQuery(token, "/report-directory");
    try {
      const result = await fetchReportDirectory(token);
      if (seq !== request.current) return;
      const next = result.runs || [];
      const fingerprint = JSON.stringify(next);
      if (lastSnapshot.current && lastSnapshot.current !== fingerprint) invalidateWorkspaceQueries();
      lastSnapshot.current = fingerprint;
      queryClient.setQueryData(workspaceQueryKey(session, "/report-directory"), result);
      setRuns(next); setError("");
    } catch (e) {
      if (seq === request.current) setError(e instanceof Error ? e.message : "Reports could not load.");
      throw e;
    } finally { if (seq === request.current) setBusy(false); }
  }, [token, session, queryClient]);
  useEffect(() => {
    if (!token) return;
    if (directoryQuery.data) {
      const next = directoryQuery.data.runs || [];
      lastSnapshot.current = JSON.stringify(next);
      setRuns(next);
    } else {
      setRuns([]);
    }
    setBusy(directoryQuery.isPending);
    setError(directoryQuery.error?.message || "");
  }, [token, directoryQuery.data, directoryQuery.isPending, directoryQuery.error]);
  useEffect(() => {
    if (!token) return;
    const refresh = () => { if (document.visibilityState === "visible") void load(true).catch(() => undefined); };
    const timer = window.setInterval(refresh, 30000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => { ++request.current; clearInterval(timer); window.removeEventListener("focus", refresh); document.removeEventListener("visibilitychange", refresh); };
  }, [token, load]);
  useEffect(() => {
    if (!menu) return;
    const close = (event: PointerEvent) => {
      if (!(event.target as HTMLElement).closest("[data-directory-menu]")) setMenu("");
    };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setMenu(""); };
    document.addEventListener("pointerdown", close); document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", escape); };
  }, [menu]);
  const projects = useMemo(() => groupDirectory(runs), [runs]);
  const readyRunIds = useMemo(() => currentExportableRunIds(runs), [runs]);
  const filteredRuns = useMemo(() => runs.filter(r => (projectFilter === "all" || r.project_id === projectFilter)
    && (status === "all" || (status === "Ready" ? readyRunIds.has(r.id) : riskStatus(r) === status))), [runs, projectFilter, status, readyRunIds]);
  const visibleProjects = useMemo(() => {
    const ids = new Set(filteredRuns.map(r => r.project_id));
    const result = projects.filter(p => ids.has(p.id) && p.runs.some(r => matchesDirectory(r, query)));
    return result.sort((a, b) => sort === "name" ? a.name.localeCompare(b.name) :
      sort === "risk" ? (b.latest.high_risk_count || 0) - (a.latest.high_risk_count || 0) :
      b.modifiedAt - a.modifiedAt);
  }, [projects, filteredRuns, query, sort]);
  const visibleRuns = useMemo(() => filteredRuns.filter(r => matchesDirectory(r, query)).sort((a, b) =>
    sort === "name" ? a.project_name.localeCompare(b.project_name) :
    sort === "risk" ? (b.high_risk_count || 0) - (a.high_risk_count || 0) :
    (reportUpdatedAt(b) ?? 0) - (reportUpdatedAt(a) ?? 0)), [filteredRuns, query, sort]);
  async function mutate(action: () => Promise<unknown>, message: string) {
    try { await action(); setMenu(""); notify(message); await load(true).catch(() => undefined); }
    catch (e) { notify(e instanceof Error ? e.message : "The change could not be saved."); throw e; }
  }
  function toggle(id: string) {
    setExpanded(previous => { const next = new Set(previous); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }
  function renameProjectInline(id: string): Save {
    return name => mutate(() => renameProject(token, id, name), "Saved");
  }
  function renameRunInline(id: string): Save {
    return name => mutate(() => renameReportDisplay(token, id, name), "Saved");
  }
  function menuFor(run: DirectoryRun, projectId: string, isProject: boolean) {
    const key = isProject ? `project:${projectId}` : `run:${run.id}`;
    return <div className="rd-menu-wrap" data-directory-menu onClick={e => e.stopPropagation()}>
      <button className="rd-more" type="button" aria-label="More actions" aria-expanded={menu === key}
        onClick={() => { setMenu(menu === key ? "" : key); setMoveTarget(""); }}>···</button>
      {menu === key && <div className="rd-menu">
        <button onClick={() => { setRenameTarget(isProject ? `project:${projectId}` : `run:${run.id}`); setMenu(""); if (isProject) setExpanded(prev => new Set(prev).add(projectId)); }}>
          {isProject ? "Rename Project" : "Rename revision title"}</button>
        {!isProject && <button onClick={() => { setRenameTarget(`bom:${run.bom_id}`); setMenu(""); }}>Rename BOM</button>}
        <Link href={`/bom-analyzer?source_analysis_id=${encodeURIComponent(run.id)}&reanalyze=1`}>Re-analyze BOM</Link>
        <button onClick={() => { setMoveTarget(key); setMoveProject(""); }}>{isProject ? "Move latest BOM to Project" : "Move to Project"}</button>
        <Link href={`/reports/${encodeURIComponent(run.id)}?export=1`}>Export PDF / XLSX</Link>
        <button className="rd-delete" onClick={() => {
          const what = isProject ? "this project and all its BOMs and saved reports" : "this saved report snapshot";
          if (!window.confirm(`Delete ${what}? This cannot be undone.`)) return;
          void mutate(() => isProject ? deleteProject(token, projectId) : deleteReport(token, run.id), "Deleted").catch(() => undefined);
        }}>{isProject ? "Delete project" : "Delete snapshot"}</button>
        {moveTarget === key && <div className="rd-move">
          <label>Destination project<select value={moveProject} onChange={e => setMoveProject(e.target.value)}>
            <option value="">Choose project</option>
            {projects.filter(p => p.id !== projectId).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select></label>
          <button disabled={!moveProject} onClick={() => void mutate(() => moveBom(token, run.bom_id, moveProject), "BOM moved").catch(() => undefined)}>Move BOM</button>
        </div>}
      </div>}
    </div>;
  }
  function editableName(target: string, value: string, save: Save, label: string) {
    return <InlineName key={target} value={value} label={label} onSave={save} startEditing={renameTarget === target} onEnd={() => setRenameTarget("")} />;
  }
  function actions(run: DirectoryRun, projectId: string, isProject: boolean) {
    return <div className="rd-actions" onClick={e => e.stopPropagation()}>
      <Link className="rd-open" href={`/reports/${encodeURIComponent(run.id)}`}>Open Report</Link>
      {menuFor(run, projectId, isProject)}
    </div>;
  }
  useReleaseTiming("/reports", !busy && !error);

  if (!session) return <WorkspacePageSkeleton title="Reports" />;
  const latestBoms = new Set(runs.map(r => r.bom_id)).size;
  const revisionCount = new Set(runs.map(r => `${r.bom_id}:${r.revision || r.id}`)).size;
  const ready = readyRunIds.size;
  return <Shell session={session}>
    <div className="rd-page">
      <header className="rd-header">
        <div><h1>Reports</h1><p>Saved BOM analyses, revision history, and stakeholder exports</p></div>
        <div className="rd-header-actions">
          <div className="rd-segment" aria-label="Directory view">
            <button className={mode === "projects" ? "active" : ""} aria-pressed={mode === "projects"} onClick={() => setMode("projects")}>Projects</button>
            <button className={mode === "runs" ? "active" : ""} aria-pressed={mode === "runs"} onClick={() => setMode("runs")}>All Runs</button>
          </div>
          <Link className="rd-primary" href="/bom-analyzer">+ New Analysis</Link>
        </div>
      </header>
      <section className="rd-kpis" aria-label="Directory summary">
        {([
          { label: "Active Projects", count: projects.length, unit: "Projects", icon: "layers", tone: "blue", view: "projects" },
          { label: "Saved Revisions", count: revisionCount, unit: "Revisions", icon: "branch", tone: "indigo", view: "runs" },
          { label: "Ready for Export", count: ready, unit: "Reports", icon: "download", tone: "emerald", view: "ready" },
        ] as const).map(({ label, count, unit, icon, tone, view }) => {
          const selected = view === "ready" ? status === "Ready" : status === "all" && mode === view;
          return <button type="button" className={`rd-kpi rd-kpi-action rd-kpi-${tone}${selected ? " is-selected" : ""}`} key={label}
            aria-pressed={selected} onClick={() => {
              setQuery(""); setProjectFilter("all"); setStatus(view === "ready" ? "Ready" : "all");
              setMode(view === "projects" ? "projects" : "runs");
            }}>
            <span>{label}</span><span className={`cv-metric-icon ${tone}`}><Icon name={icon as IconName} /></span>
            <strong>{count} <small>{unit}</small></strong>
          </button>;
        })}
      </section>
      <section className="rd-directory">
        <div className="rd-toolbar">
          <label className="rd-search"><Icon name="search" /><input placeholder="Search projects, BOMs, or MPNs..." value={query} onChange={e => setQuery(e.target.value)} /></label>
          <select aria-label="Filter project" value={projectFilter} onChange={e => setProjectFilter(e.target.value)}>
            <option value="all">All Projects</option>{projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          <select aria-label="Filter status" value={status} onChange={e => setStatus(e.target.value)}>
            <option value="all">Status: All</option><option value="Ready">Ready</option>{["High risk", "Medium risk", "Needs verification", "Healthy"].map(s => <option key={s}>{s}</option>)}
          </select>
          <select aria-label="Sort reports" value={sort} onChange={e => setSort(e.target.value)}>
            <option value="modified">Sort: Last modified</option><option value="name">Sort: Name</option><option value="risk">Sort: Highest risk</option>
          </select>
          <button className="rd-open" onClick={() => downloadSummary(mode === "projects" ? visibleProjects.map(p => p.latest) : visibleRuns)}>Export Summary</button>
        </div>
        {error && <p className="rd-error" role="alert">{error}</p>}
        {busy ? <LoadingCard label="Loading project directory…" /> : <>
          <div className="rd-table-head"><span>{mode === "projects" ? "Project" : "Saved run"}</span><span>{mode === "projects" ? "Latest revision" : "Revision"}</span><span>Total cost</span><span>Health & Risk</span><span>Updated</span><span>Actions</span></div>
          {mode === "projects" ? visibleProjects.map(project => {
            const run = project.latest, open = expanded.has(project.id);
            const bomGroups = new Map<string, DirectoryRun[]>();
            for (const r of project.runs) bomGroups.set(r.bom_id, [...(bomGroups.get(r.bom_id) || []), r]);
            return <div key={project.id} className="rd-project">
              <div className="rd-row" onClick={() => toggle(project.id)}>
                <div className="rd-project-name">
                  <button className="rd-expand" aria-label={open ? "Collapse project" : "Expand project"} aria-expanded={open}
                    onClick={e => { e.stopPropagation(); toggle(project.id); }}>{open ? "⌄" : "›"}</button>
                  <div>{editableName(`project:${project.id}`, project.name, renameProjectInline(project.id), "Rename project")}
                    <small>{bomGroups.size} BOM{bomGroups.size === 1 ? "" : "s"} · {project.runs.length} saved run{project.runs.length === 1 ? "" : "s"}</small></div>
                </div>
                <div><button className="rd-revision" onClick={e => { e.stopPropagation(); toggle(project.id); }}><i />Rev {run.revision || "—"} · Latest</button></div>
                <div className="rd-cost" title={`${run.priced_lines}/${run.total_parts ?? run.projected_lines} parts priced in USD`}>{formatDirectoryCost(run)}
                  {run.priced_lines < (run.total_parts || run.projected_lines) && <small>Partial · {run.priced_lines}/{run.total_parts || run.projected_lines} priced</small>}</div>
                <RiskBar run={run} /><UpdatedDate timestamp={project.modifiedAt || null} />{actions(run, project.id, true)}
              </div>
              {open && <div className="rd-history">
                {[...bomGroups.entries()].map(([bomId, entries]) => <div className="rd-bom-group" key={bomId}>
                  <div className="rd-bom-title">{editableName(`bom:${bomId}`, entries[0].bom_name, name => mutate(() => renameBom(token, bomId, name), "Saved"), "Rename BOM")}</div>
                  {entries.map((r, index) => <div className="rd-child" key={r.id}>
                    <div><span className="rd-revision">{index === 0 && <i />}Rev {r.revision || "—"}{index === 0 ? " · Latest" : ""}</span>
                      <div>{editableName(`run:${r.id}`, runTitle(r), renameRunInline(r.id), "Rename revision title")}</div>
                      <small>{new Date(r.created_at).toLocaleDateString()}</small></div>
                    <div className="rd-child-actions">
                      {entries.length > 1 && <Link href={`/reports/${encodeURIComponent(r.id)}?compare=1`}>Compare Revisions</Link>}
                      {actions(r, project.id, false)}
                    </div>
                  </div>)}
                </div>)}
              </div>}
            </div>;
          }) : visibleRuns.map(run => <div className="rd-row" key={run.id}>
            <div>{editableName(`run:${run.id}`, runTitle(run), renameRunInline(run.id), "Rename revision title")}
              <small>{run.project_name} · {new Date(run.created_at).toLocaleDateString()}</small></div>
            <div><span className="rd-revision">Rev {run.revision || "—"}</span></div>
            <div className="rd-cost" title={`${run.priced_lines} parts priced`}>{formatDirectoryCost(run)}</div>
            <RiskBar run={run} /><UpdatedDate timestamp={reportUpdatedAt(run)} />{actions(run, run.project_id, false)}
          </div>)}
          {(mode === "projects" ? visibleProjects.length : visibleRuns.length) === 0 && <div className="rd-empty">
            <strong>{latestBoms ? "No matching reports" : "No saved reports yet"}</strong>
            <p>{latestBoms ? "Try a different search or filter." : "Run a BOM analysis to add it to this directory."}</p>
            {(!latestBoms || incomingSearch) && <Link className="rd-primary" href="/bom-analyzer">New Analysis</Link>}
          </div>}
        </>}
      </section>
      {auditReady && <div className="rd-public-audit"><Suspense fallback={null}>
        <ReportsPublicAudit key={session.user_id || session.email} session={session} />
      </Suspense></div>}
      {toast && <div className="rd-toast" role="status">{toast}</div>}
    </div>
  </Shell>;
}

export default function ReportsPage() {
  return <Suspense fallback={<LoadingCard label="Loading reports…" />}><Directory /></Suspense>;
}
