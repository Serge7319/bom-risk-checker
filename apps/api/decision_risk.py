"""Revision-scoped, decision-derived risk presentation. Source evidence stays intact."""
from __future__ import annotations

from typing import Any


def risk_level_key(value: Any) -> str:
    """Normalize display labels for counts and export filters."""
    level = str(value or "").strip().casefold()
    return {"mitigated (low)": "low", "high (edr)": "high", "medium (edr)": "medium"}.get(level, level)


def _mpn(value: Any) -> str:
    return str(value or "").strip().casefold()


def apply_decision_risk(report: dict, records: list[dict], analysis_id: str) -> dict:
    """Overlay the latest disposition per original MPN, without mutating the source BOM.

    An approval without a numeric residual score is displayed as Mitigated.
    Explicit residual ratings take precedence over the approval default.
    """
    latest = {}
    for record in sorted((r for r in records if isinstance(r, dict)),
                         key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")), reverse=True):
        if str(record.get("analysis_id") or "") != str(analysis_id):
            continue
        key = _mpn(record.get("part_a"))
        if key:
            latest.setdefault(key, record)

    result = dict(report)
    parts = []
    counts = {"high": 0, "medium": 0, "low": 0, "unassessed": 0}
    for source in report.get("parts") or []:
        if not isinstance(source, dict):
            continue
        row = dict(source)
        record = latest.get(_mpn(row.get("MPN") or row.get("mpn") or row.get("Part Number")))
        if record:
            kind = str(record.get("decision") or record.get("decision_type") or "").lower()
            residual = str(record.get("residual_risk") or "").strip().lower()
            eligible = kind in {"approve_alternate", "override_safe", "accept_residual_risk", "retain_current_part"}
            level = residual if eligible and residual in {"low", "medium", "high"} else (
                "low" if kind in {"approve_alternate", "override_safe"} else "")
            if level:
                row["source_risk_level"] = row.get("Risk Level") or row.get("risk_level")
                row["source_risk_score"] = row.get("Risk Score", row.get("risk_score"))
                row["decision_risk"] = {"level": level, "decision_id": record.get("id") or record.get("decision_id"),
                                        "decision": kind, "alternate_mpn": record.get("part_b") if kind == "approve_alternate" else None}
                display = "Mitigated (Low)" if level == "low" else level.title() + " (EDR)"
                row.update({"Risk Level": display, "risk_level": display, "risk_level_display": display,
                            "Risk Score": None, "risk_score": None})
                reason = "Engineering decision records " + level + " residual risk"
                if kind == "approve_alternate":
                    reason += " for approved alternate " + str(record.get("part_b") or "") + "; source BOM remains unchanged"
                row["Risk Reasons"] = reason
                row["risk_reasons"] = [reason]
        level = str(row.get("Risk Level") or row.get("risk_level") or "").casefold()
        bucket = (row.get("decision_risk") or {}).get("level") or (
            "high" if level in {"high", "critical"} else "medium" if level == "medium" else
            "low" if level in {"low", "healthy"} else "unassessed")
        counts[bucket] += 1
        parts.append(row)
    result.update(parts=parts, high_risk_count=counts["high"], medium_risk_count=counts["medium"],
                  low_risk_count=counts["low"], needs_verification_count=counts["unassessed"])
    return result


def annotate_with_decisions(report: dict, store: Any, workspace_id: str, analysis_id: str) -> dict:
    from apps.api.evidence_contract import annotate_report_parts
    annotated = annotate_report_parts(report)
    records = store.list_decision_records(workspace_id=workspace_id, analysis_id=analysis_id)
    return apply_decision_risk(annotated, records, analysis_id)
