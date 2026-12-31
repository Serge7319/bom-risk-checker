"use client";

import { useMemo, useState } from "react";
import type { ProcurementSummary as Summary } from "@/lib/api";
import { formatPlanMoney } from "@/lib/workbenchEvidence";
import { userFacingLabel } from "@/lib/display";

type Props = {
  summary: Summary;
  reports: Array<Record<string, unknown>>;
  analysisId: string;
  loading: boolean;
  onAnalysis: (id: string) => void;
  onOpen: (action?: { part?: Record<string, unknown>; strategy?: string; builds?: string }) => void;
};

export function ProcurementSummary({ summary, reports, analysisId, loading, onAnalysis, onOpen }: Props) {
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const parts = summary.parts || [];
  const filtered = useMemo(() => {
    const query = filter.trim().toLowerCase();
    return query ? parts.filter(p => [p.mpn, p.manufacturer, p.category, p.lifecycle]
      .some(v => String(v || "").toLowerCase().includes(query))) : parts;
  }, [parts, filter]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / 25));
  const current = Math.min(page, pageCount - 1);
  const labels = [["low-cost", "Low-Cost Plan"], ["fastest", "Fastest-Delivery Plan"], ["resilient", "Supply-Resilient Plan"]];
  return <>
    <div className="cv-cost-toolbar cv-card pad" aria-label="Procurement controls">
      <label className="cv-field"><span>BOM Analysis</span>
        <select aria-label="Sourcing BOM context" value={analysisId} onChange={e => { setPage(0); onAnalysis(e.target.value); }}>
          <option value="">Select a saved analysis</option>
          {reports.map(row => <option key={String(row.id)} value={String(row.id)}>
            {[row.project_name, row.bom_name || row.filename, row.revision && `rev ${row.revision}`].filter(Boolean).join(" · ") || "Saved analysis"}
          </option>)}
        </select>
      </label>
      <label className="cv-field"><span>Order Quantity (Builds)</span>
        <input aria-label="Order quantity in builds" type="number" min="1" step="1" defaultValue="1"
          onBlur={e => { if (Number(e.target.value) > 1) onOpen({ builds: e.target.value }); }} />
      </label>
      <button className="cv-button primary" disabled={loading} onClick={() => onOpen()}>
        {loading ? "Loading workspace…" : "Open full buying workspace"}
      </button>
    </div>
    <section className="cv-card pad cv-buying-strategies">
      <div className="cv-cost-workbench-head"><div><h2>Compare 3 Buying Plans</h2>
        <p>Compare eligible saved offers for 1 build. Totals cover ready lines only.</p></div></div>
      <div className="cv-buying-strategy-grid">{labels.map(([key, label]) => {
        const plan = summary.plans?.[key];
        const total = Object.entries(plan?.totals || {}).map(([currency, value]) => formatPlanMoney(value, currency)).join(" + ");
        return <article className="cv-cost-kpi cv-plan-card" key={key}>
          <span className="cv-cost-kpi-label">{label}</span>
          <strong className="cv-cost-kpi-value">{total || "No priced lines"}</strong>
          <p>{plan?.ready || 0} of {parts.length} lines ready · {plan?.suppliers || 0} suppliers</p>
          <button className="cv-button small secondary" disabled={loading} onClick={() => onOpen({ strategy: key })}>Review plan</button>
        </article>;
      })}</div>
    </section>
    <section className="cv-card pad">
      <div className="cv-cost-workbench-head"><h2>Procurement lines</h2>
        <input className="cv-procurement-filter" aria-label="Filter procurement lines" placeholder="Filter MPN, manufacturer, or category"
          value={filter} onChange={e => { setFilter(e.target.value); setPage(0); }} />
      </div>
      <div className="cv-cost-table-wrap"><table className="cv-cost-table">
        <thead><tr><th>Part</th><th>Quantity</th><th>Lifecycle</th><th>Lowest-cost source</th><th>Actions</th></tr></thead>
        <tbody>{filtered.slice(current * 25, (current + 1) * 25).map((part, i) => {
          const offer = part.offer as Record<string, unknown> | null;
          return <tr key={String(part.mpn) + ":" + String(part.manufacturer) + ":" + i}>
            <td><strong>{userFacingLabel(part.mpn, "Unknown part")}</strong><small>{userFacingLabel(part.manufacturer, "")}</small></td>
            <td>{String(part.quantity ?? "—")}</td><td>{userFacingLabel(part.lifecycle, "Unknown")}</td>
            <td>{offer ? <>{String(offer.supplier)} · {formatPlanMoney(Number(offer.extendedPrice), String(offer.currency))}</> : "Needs confirmation"}</td>
            <td><button className="cv-button small secondary" disabled={loading} onClick={() => onOpen({ part })}>View offers / Record quote</button></td>
          </tr>;
        })}</tbody>
      </table></div>
      {pageCount > 1 && <nav aria-label="Procurement line pages" className="cv-cost-workbench-actions">
        <button className="cv-button small secondary" disabled={!current} onClick={() => setPage(current - 1)}>Previous</button>
        <span>Page {current + 1} of {pageCount}</span>
        <button className="cv-button small secondary" disabled={current >= pageCount - 1} onClick={() => setPage(current + 1)}>Next</button>
      </nav>}
    </section>
  </>;
}
