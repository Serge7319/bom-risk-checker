"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { Shell } from "@/components/Shell";
import { PageHeader } from "@/components/PageHeader";
import { DecisionRecordModal } from "@/components/DecisionRecordModal";
import { WorkspacePageSkeleton } from "@/components/WorkspacePageSkeleton";
import { Icon, type IconName } from "@/components/Icons";
import { listDecisionRecords, type DecisionRecord } from "@/lib/api";
import { decisionAppearance, engineerVerified } from "@/lib/decisionPresentation";
import { decisionBOMSearchHref, decisionMetrics, displayRationale, formatDelta, netDecisionImpact, type DecisionFilter } from "@/lib/decisionDirectory";
import { formatLeadWeeks } from "@/lib/workbenchEvidence";
import { useRequireSession } from "@/lib/session";
import styles from "./decisions.module.css";

const filters: { key: DecisionFilter; label: string }[] = [
  { key: "all", label: "All" }, { key: "approved", label: "Approved Alternates" },
  { key: "hold", label: "Holds" }, { key: "override", label: "Overrides" },
];
const projectOf = (record: DecisionRecord) => record.project_name?.trim() || "";
const toneOf = (record: DecisionRecord) => record.decision === "reject_alternate"
  ? "neutral" : decisionAppearance(record.decision, record.decision_label).tone;

function leadValue(weeks: number) {
  return formatLeadWeeks(weeks).replace(/ weeks$/, "");
}

function recordedDate(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("en-US");
}

function MetricCard({ label, value, note, icon, tone }: {
  label: string; value: string; note: string; icon: IconName; tone: string;
}) {
  return <div className={`${styles.metric} ${styles[tone]}`}>
    <div><span className={styles.metricLabel}>{label}</span><strong>{value}</strong><small>{note}</small></div>
    <span className={styles.metricIcon}><Icon name={icon} /></span>
  </div>;
}

function DecisionCard({ record, onView }: { record: DecisionRecord; onView: () => void }) {
  const [expanded, setExpanded] = useState(false);
  const appearance = decisionAppearance(record.decision, record.decision_label);
  const { delta, stock, lead, baselineLead, compliance } = decisionMetrics(record);
  const rationale = displayRationale(record.rationale);
  const revision = record.revision ? (/^rev(?:ision)?\s/i.test(record.revision) ? record.revision : `Rev ${record.revision}`) : "";
  return <article className={styles.card}>
    <div className={styles.metadata}>{[projectOf(record) || "Workspace decision", record.bom_name, revision, recordedDate(record.created_at)].filter(Boolean).join(" · ")}</div>
    <div className={styles.cardHeading}>
      <h2><span className={styles.original}>{record.part_a}</span>{record.part_b && record.part_b !== record.part_a ? <> <span className={styles.arrow}>→</span> <span className={appearance.tone === "approved" ? styles.target : ""}>{record.part_b}</span></> : null}</h2>
      <div className={styles.statusPills}>
        <span className={`cv-decision-pill is-${appearance.tone} ${appearance.tone === "approved" ? styles.approved : ""}`}>{appearance.label}</span>
        {engineerVerified(record) && <span className={styles.verified}>Engineer Verified</span>}
      </div>
    </div>
    <div className={styles.chips} aria-label="Comparison metrics">
      {delta && <span className={`${styles.chip} ${delta.amount < -0.0000001 ? styles.greenChip : ""}`}>
        {formatDelta(delta)}/ea{delta.percent !== null ? ` (${delta.percent > 0 ? "+" : delta.percent < 0 ? "−" : ""}${Math.abs(delta.percent).toFixed(1)}%)` : ""}
      </span>}
      {stock !== null && <span className={styles.chip}>{stock.toLocaleString("en-US")} reported in stock</span>}
      {lead !== null && <span className={styles.chip}><Icon name="clock" /> {baselineLead !== null ? `${leadValue(baselineLead)} → ` : ""}{leadValue(lead)} wks lead</span>}
      {compliance.length > 0 && <span className={styles.chip}>{compliance.join(" · ")}</span>}
      {!delta && stock === null && lead === null && !compliance.length && <span className={styles.noMetrics}>Comparison metrics not recorded</span>}
    </div>
    {rationale ? <div className={styles.rationale}>
      <p className={expanded ? "" : styles.clamped}>{rationale}</p>
      {rationale.length > 110 && <button type="button" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>{expanded ? "Read less" : "Read more"}</button>}
    </div> : null}
    <div className={styles.actions}>
      <button type="button" className="cv-button" onClick={onView}><Icon name="file" /> View Decision Record</button>
      {record.analysis_id?.trim() && <Link className="cv-button" href={`/reports/${encodeURIComponent(record.analysis_id.trim())}?panel=decisions`}>Open BOM Decisions →</Link>}
    </div>
    {!record.analysis_id?.trim() && <div className={styles.unlinked}>
      <strong>No linked BOM</strong>
      <p>This record is read-only. Find a saved BOM containing {record.part_a || "this part"} to record a new engineering decision.</p>
      <Link href={decisionBOMSearchHref(record.part_a)}>Find saved BOM →</Link>
    </div>}
  </article>;
}

export default function DecisionsPage() {
  const session = useRequireSession();
  const [records, setRecords] = useState<DecisionRecord[]>([]);
  const [selected, setSelected] = useState<DecisionRecord | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<DecisionFilter>("all");
  const [project, setProject] = useState("");
  const token = session?.access_token;
  useEffect(() => {
    if (!token) return;
    let active = true;
    setLoading(true);
    listDecisionRecords(token).then(result => { if (active) { setRecords(result.records || []); setError(""); } })
      .catch(() => { if (active) setError("Decision records could not be loaded. Please try again."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [token]);
  const summary = useMemo(() => {
    const counts = { all: records.length, approved: 0, hold: 0, override: 0 };
    for (const record of records) {
      const tone = toneOf(record);
      if (tone === "approved" || tone === "hold" || tone === "override") counts[tone]++;
    }
    return { counts, impact: netDecisionImpact(records), projects: Array.from(new Set(records.map(projectOf).filter(Boolean))).sort() };
  }, [records]);
  const visible = useMemo(() => {
    const search = query.trim().toLowerCase();
    return records.filter(record => (filter === "all" || toneOf(record) === filter)
      && (!project || projectOf(record) === project)
      && (!search || [record.part_a, record.part_b, record.project_name, record.bom_name, record.reviewer,
        ...(record.decision_candidate_mpns || [])].some(value => String(value || "").toLowerCase().includes(search))));
  }, [records, query, filter, project]);
  if (!session) return <WorkspacePageSkeleton title="Engineering Decisions" />;
  const { counts, impact } = summary;
  return <Shell session={session}>
    <PageHeader meta={{ title: "Engineering Decisions", eyebrow: "Decision workspace", icon: "decisions", description: "Review recorded engineering approvals and their supporting evidence." }} />
    <section className={styles.metrics} aria-label="Decision overview">
      <MetricCard label="Approved Alternates" value={loading ? "—" : String(counts.approved)} note="Recorded approvals" icon="check" tone="emerald" />
      <MetricCard label="Open Holds & Risk Overrides" value={loading ? "—" : String(counts.hold + counts.override)} note={`${counts.hold} holds · ${counts.override} overrides`} icon="risk" tone="amber" />
      <MetricCard label="Net Decision Cost Impact" value={loading || !impact.totals.length ? "—" : impact.totals.map(formatDelta).join(" · ")}
        note={`Sum of comparable unit deltas · ${impact.comparable} of ${counts.approved} approvals`} icon="cost" tone="blue" />
    </section>
    <section className={styles.filters} aria-label="Filter decisions">
      <label className={styles.search}><Icon name="search" /><input value={query} onChange={event => setQuery(event.target.value)}
        placeholder="Search MPN, alternate, or project..." aria-label="Search MPN, alternate, or project" /></label>
      <div className={styles.pills} aria-label="Decision status">
        {filters.map(item => <button type="button" key={item.key} aria-pressed={filter === item.key}
          onClick={() => setFilter(item.key)}>{item.label}{item.key === "all" ? ` (${counts.all})` : ""}</button>)}
      </div>
      <select value={project} onChange={event => setProject(event.target.value)} aria-label="Filter by project">
        <option value="">All projects</option>
        {summary.projects.map(name => <option key={name} value={name}>{name}</option>)}
      </select>
    </section>
    {loading && <p role="status">Loading decision records…</p>}
    {error && <p role="alert" className="cv-error">{error}</p>}
    {!loading && !error && !visible.length && <section className="cv-card pad">No matching decision records. <Link href="/reports">View reports</Link></section>}
    <div className={styles.grid}>
      {visible.map(record => <DecisionCard key={record.id || record.decision_id} record={record} onView={() => setSelected(record)} />)}
    </div>
    {selected && <DecisionRecordModal record={selected} onClose={() => setSelected(null)} />}
  </Shell>;
}
