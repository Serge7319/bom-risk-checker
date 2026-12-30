"""Compact dashboard projection of a saved, decision-annotated report.

Full evidence is available from the ordinary report endpoint on demand.
"""
from __future__ import annotations

_TOP = frozenset({
    "id", "analysis_id", "filename", "created_at", "updated_at", "total_parts",
    "health_score", "health_status", "assessment_coverage", "needs_verification_count",
    "high_risk_count", "medium_risk_count", "low_risk_count", "mode", "project_id",
    "project_name", "bom_id", "bom_name", "display_name", "revision", "persisted",
    "has_hierarchy", "top_rolled_risk", "derived_from_analysis_id", "applied_decision_ids",
    "used_decision_ids", "summary_message", "evidence_summary", "supplier_pipeline",
    "primary_recovery", "alternate_discovery", "internal_test_fixture", "is_test_fixture",
})
_PART = frozenset({
    "MPN", "mpn", "Manufacturer Part Number", "BOM Manufacturer", "bom_manufacturer",
    "Manufacturer", "manufacturer", "Risk Level", "risk_level", "risk_level_display",
    "Risk", "Risk Score", "risk_score", "decision_risk", "risk_reasons", "Risk Reasons",
    "Lifecycle", "lifecycle", "RoHS Status", "rohs_status", "REACH Status",
    "reach_status", "PFAS Status", "pfas_status", "evidence_class", "evidence_source",
    "Unit Price", "unit_price", "Best Price", "best_price", "Unit Price Currency",
    "unit_price_currency", "Currency", "currency", "Effective Quantity", "effective_quantity",
    "Quantity", "quantity", "Lead Time Weeks", "lead_time_weeks", "Total Market Stock",
    "Stock", "stock", "total_market_stock",
})
_OFFER = frozenset({"source", "supplier", "distributor", "mpn", "manufacturer_part_number",
                    "stock", "quantity_available"})


def dashboard_preview(report: dict) -> dict:
    result = {key: value for key, value in report.items() if key in _TOP}
    result["hierarchy"] = {"has_hierarchy": bool(report.get("has_hierarchy") or
                           (report.get("hierarchy") or {}).get("has_hierarchy"))}
    parts = []
    for source in report.get("parts") or []:
        if not isinstance(source, dict):
            continue
        part = {key: value for key, value in source.items() if key in _PART}
        evidence = source.get("evidence")
        if isinstance(evidence, dict):
            fields = evidence.get("fields") or {}
            part["evidence"] = {
                "evidence_class": evidence.get("evidence_class"),
                "fields": {key: {"current": value.get("current"),
                                  "evidence_class": value.get("evidence_class")}
                           for key, value in fields.items() if isinstance(value, dict)}
                if isinstance(fields, dict) else {},
            }
        compliance = source.get("compliance_evidence")
        if isinstance(compliance, dict):
            # The dashboard accepts string status values only.
            part["compliance_evidence"] = {key: value for key, value in compliance.items()
                                           if key in {"rohs", "reach", "pfas"} and isinstance(value, str)}
        for key in ("Stock Evidence", "stock_evidence", "Supplier Offers", "supplier_offers"):
            if isinstance(source.get(key), list):
                part[key] = [{k: v for k, v in row.items() if k in _OFFER}
                             for row in source[key] if isinstance(row, dict)]
        parts.append(part)
    result["parts"] = parts
    result["dashboard_preview"] = True
    return result
