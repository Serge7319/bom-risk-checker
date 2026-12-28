"use client";

import { useEffect, useState } from "react";
import { monitoringDailyParts, type MonitoringDailyPart } from "@/lib/api";

export function MonitoringDailyPartsDialog({ token, analysisId, onClose }: {
  token: string; analysisId: string; onClose: () => void;
}) {
  const [parts, setParts] = useState<MonitoringDailyPart[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    monitoringDailyParts(token, analysisId).then(result => { if (active) setParts(result.parts); })
      .catch(() => { if (active) setError("Could not load daily monitoring settings."); });
    return () => { active = false; };
  }, [token, analysisId]);
  async function update(part: MonitoringDailyPart, enabled: boolean) {
    setBusy(true); setError("");
    try {
      const result = await monitoringDailyParts(token, analysisId, { part_number: part.part_number, enabled });
      setParts(result.parts);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not save the setting."); }
    finally { setBusy(false); }
  }
  return <div className="cv-modal-backdrop cv-monitoring-dialog-backdrop" onMouseDown={event => {
    if (event.target === event.currentTarget) onClose();
  }}>
    <section className="cv-modal-card cv-monitoring-dialog" role="dialog" aria-modal="true" aria-label="Daily critical parts">
      <div className="cv-modal-heading"><div><h2>Daily critical parts</h2>
        <p>Flag high-risk or obsolete parts for daily checks. Other parts are checked weekly.</p></div>
        <button className="cv-button" type="button" onClick={onClose} aria-label="Close">×</button></div>
      {error && <p role="alert" className="cv-error">{error}</p>}
      {!parts && !error && <p role="status">Loading parts…</p>}
      {parts?.length === 0 && <p>No high-risk or obsolete parts are recorded in this report.</p>}
      <div className="cv-monitoring-setting-list">{parts?.map(part =>
        <label className="cv-monitoring-setting" key={part.part_number}><strong>{part.label}</strong>
          <input type="checkbox" checked={part.daily} disabled={busy} onChange={event => void update(part, event.target.checked)} />
        </label>)}</div>
    </section>
  </div>;
}
