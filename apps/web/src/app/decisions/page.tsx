"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { PageHeader } from "@/components/PageHeader";
import { DecisionRecordModal } from "@/components/DecisionRecordModal";
import { WorkspacePageSkeleton } from "@/components/WorkspacePageSkeleton";
import { Icon } from "@/components/Icons";
import { listDecisionRecords, type DecisionRecord } from "@/lib/api";
import { decisionAppearance, engineerVerified } from "@/lib/decisionPresentation";
import { useRequireSession } from "@/lib/session";

export default function DecisionsPage() {
  const session = useRequireSession();
  const [records, setRecords] = useState<DecisionRecord[]>([]);
  const [selected, setSelected] = useState<DecisionRecord | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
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
  if (!session) return <WorkspacePageSkeleton title="Engineering Decisions" />;
  const visible = records.filter(record => [record.part_a, record.part_b, record.project_name, record.bom_name, record.reviewer]
    .some(value => String(value || "").toLowerCase().includes(query.trim().toLowerCase())));

  return <Shell session={session}>
    <PageHeader meta={{ title: "Engineering Decisions", eyebrow: "Decision workspace", icon: "decisions", description: "Review recorded engineering approvals and their supporting evidence." }} />
    <section className="cv-card pad">
      <label className="cv-field"><span>Search decisions</span><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Search MPN, project, or reviewer" /></label>
    </section>
    {loading && <p role="status">Loading decision records…</p>}
    {error && <p role="alert" className="cv-error">{error}</p>}
    {!loading && !error && !visible.length && <section className="cv-card pad">No matching decision records. Open a saved BOM to review its decisions. <Link href="/reports">View reports</Link></section>}
    <div className="cv-decision-directory">
      {visible.map(record => {
        const appearance = decisionAppearance(record.decision, record.decision_label);
        return <article key={record.id || record.decision_id} className={`cv-card pad cv-decision-card is-${appearance.tone}`}>
        <div className="cv-decision-directory-head"><div><span className="cv-eyebrow">{record.project_name || "Workspace decision"}</span>
          <h2>{record.part_a} <span className="cv-decision-arrow">→</span> <span className="cv-decision-target">{record.part_b || "Decision"}</span></h2>
          <span className={`cv-decision-pill is-${appearance.tone}`}>{appearance.label}</span>
          <p>{[record.bom_name, record.revision, record.created_at ? new Date(record.created_at).toLocaleDateString() : ""].filter(Boolean).join(" · ")}</p>
        </div>{engineerVerified(record) && <span className="cv-cost-pill green">Engineer Verified</span>}</div>
        <p>{record.rationale}</p>
        <div className="cv-decision-directory-actions">
          <button type="button" className="cv-button" onClick={() => setSelected(record)}><Icon name="file" /> View Decision Record</button>
          {record.analysis_id && <Link className="cv-button" href={`/reports/${encodeURIComponent(record.analysis_id)}?panel=decisions`}>Open BOM decisions</Link>}
        </div>
      </article>;
      })}
    </div>
    {selected && <DecisionRecordModal record={selected} onClose={() => setSelected(null)} />}
  </Shell>;
}
