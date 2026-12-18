"use client";

import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { getDecisionCandidates, type DecisionRecord } from "@/lib/api";
import { engineerVerified } from "@/lib/decisionPresentation";
import styles from "./DecisionRecordModal.module.css";

export function DecisionRecordModal({ record, onClose }: { record: DecisionRecord; onClose: () => void }) {
  const dialog = useRef<HTMLElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    document.body.classList.add(styles.printMode);
    dialog.current?.querySelector<HTMLButtonElement>("button")?.focus();
    function keydown(event: KeyboardEvent) {
      if (event.key === "Escape") { event.stopPropagation(); closeRef.current(); }
      if (event.key !== "Tab" || !dialog.current) return;
      const items = Array.from(dialog.current.querySelectorAll<HTMLElement>("button:not([disabled]), a[href], summary"));
      if (!items.length) return;
      if (event.shiftKey && document.activeElement === items[0]) { event.preventDefault(); items.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === items.at(-1)) { event.preventDefault(); items[0].focus(); }
    }
    document.addEventListener("keydown", keydown, true);
    return () => {
      document.removeEventListener("keydown", keydown, true);
      document.body.style.overflow = overflow;
      document.body.classList.remove(styles.printMode);
      previous?.focus();
    };
  }, []);
  const snapshot = record.comparison_snapshot || {};
  const alternatives = getDecisionCandidates(record);
  const evidence = record.verification_evidence || record.engineering_verification?.evidence;
  return createPortal(
    <div className={styles.overlay} onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section ref={dialog} className={styles.dialog} role="dialog" aria-modal="true" aria-labelledby="decision-record-title">
        <div className={styles.actions}>
          <button type="button" onClick={onClose} aria-label="Close decision record">Close ×</button>
          <button type="button" onClick={() => window.print()}>Download PDF / Print</button>
        </div>
        <article className={`${styles.printArea} cv-internal-decision-print`}>
          <p className={styles.kicker}>CADIVOR · READ-ONLY SNAPSHOT</p>
          <h2 id="decision-record-title">Engineering Decision Record</h2>
          <p>{record.project_name || "Workspace decision"}{record.bom_name ? ` · ${record.bom_name}` : ""}{record.revision ? ` · Revision ${record.revision}` : ""}</p>
          {engineerVerified(record) ? <span className={styles.verified}>Engineer Verified</span> : null}
          <dl className={styles.grid}>
            {[
              ["Decision", record.decision_label || record.decision],
              ["Reviewer", record.reviewer],
              ["Current part", [record.part_a, record.manufacturer_a].filter(Boolean).join(" · ")],
              ["Replacement alternatives", alternatives.map(c => [c.mpn, c.manufacturer].filter(Boolean).join(" · ")).join("; ")],
              ["Residual risk", record.residual_risk || "Not assessed"],
              ["Recorded", record.created_at ? new Date(record.created_at).toLocaleString() : "Not recorded"],
            ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value || "—"}</dd></div>)}
          </dl>
          <h3>Rationale</h3><p>{record.rationale || "No rationale was included."}</p>
          {record.validation_checks?.length ? <><h3>Review checks</h3><ul>{record.validation_checks.map(check => <li key={check}>{check.replaceAll("_", " ")}</li>)}</ul></> : null}
          {evidence ? <><h3>Verification evidence</h3><p>{/^https:\/\//i.test(evidence) ? <a href={evidence} target="_blank" rel="noreferrer">Open evidence link</a> : evidence}</p></> : null}
          {snapshot.engineering_synthesis ? <><h3>Engineering synthesis</h3><p>{String(snapshot.engineering_synthesis)}</p></> : null}
          {snapshot.finding ? <><h3>Comparison finding</h3><p>{String(snapshot.finding)}</p></> : null}
          {record.follow_up_action ? <><h3>Follow-up</h3><p>{[record.follow_up_action, record.follow_up_owner, record.follow_up_due_date].filter(Boolean).join(" · ")}</p></> : null}
          <details><summary>Automated supplier qualification</summary><p>{record.qualification_status || "Not recorded"}</p><p>{record.qualification_note || "No automated qualification note."}</p></details>
          <p className={styles.kicker}>This snapshot records the reviewer’s decision. Supplier evidence and engineering approval remain separate.</p>
        </article>
      </section>
    </div>, document.body,
  );
}
