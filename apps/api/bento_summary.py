"""Small, versioned projection of a saved report for the Bento dashboard.

Built from the same decision-annotated evidence used by the full report.
Component details remain available through the full report endpoint.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

VERSION = 1
_META = frozenset({
    "id", "analysis_id", "filename", "created_at", "updated_at", "total_parts",
    "health_score", "health_status", "assessment_coverage", "needs_verification_count",
    "high_risk_count", "medium_risk_count", "low_risk_count", "mode", "project_id",
    "project_name", "bom_id", "bom_name", "display_name", "revision", "persisted",
    "has_hierarchy", "top_rolled_risk", "derived_from_analysis_id", "applied_decision_ids",
    "used_decision_ids", "summary_message", "evidence_summary", "supplier_pipeline",
    "primary_recovery", "alternate_discovery", "internal_test_fixture", "is_test_fixture",
})


def _field(row: dict, *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return value
    return None


def _number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _verified(row: dict) -> bool:
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    if (evidence.get("evidence_class") or row.get("evidence_class") or row.get("evidence_source")) in {
        "live-authorized-supplier", "authorized-supplier"
    }:
        return True
    fields = evidence.get("fields") or {}
    return isinstance(fields, dict) and any(
        isinstance(v, dict) and v.get("current") is True and v.get("evidence_class") == "live-authorized-supplier"
        for v in fields.values()
    )


def _risk_rank(row: dict) -> int:
    level = str(_field(row, "Risk Level", "risk_level", "risk_level_display") or "").lower()
    if "high" in level or "critical" in level:
        return 4
    if "medium" in level:
        return 3
    if not level or any(x in level for x in ("verification", "unknown", "not assessed", "not scored")):
        return 2
    return 1 if "low" in level else 0


def _compliance(row: dict, topic: str) -> str:
    evidence = row.get("compliance_evidence") or {}
    if not isinstance(evidence, dict):
        evidence = {}
    value = str(_field(row, topic + " Status", topic.lower() + "_status") or evidence.get(topic.lower()) or "Unknown").lower()
    negative = re.sub(r"\bunaffected\b|\bnot\s+affected\b|\bnot\s+detected\b|\bno\s+pfas\b", "", value)
    if re.search(r"non.?compliant|not compliant|affected|detected|fail|restricted|nonconform", negative):
        return "warning"
    if re.search(r"compliant|unaffected|not affected|not detected|no.{0,12}pfas|pass|complies|no restricted substances", value):
        return "pass"
    return "unknown"


def _source_count(row: dict) -> int:
    mpn = str(_field(row, "MPN", "mpn", "Manufacturer Part Number") or "").lower()
    merged: dict[str, dict] = {}
    for key in ("Stock Evidence", "stock_evidence", "Supplier Offers", "supplier_offers"):
        values = row.get(key)
        if not isinstance(values, list):
            continue
        for item in values:
            if not isinstance(item, dict):
                continue
            source = str(_field(item, "source", "supplier", "distributor") or "").lower()
            part = str(_field(item, "mpn", "manufacturer_part_number") or mpn).lower()
            dest = merged.setdefault(source + "|" + part, {})
            dest.update({k: v for k, v in item.items() if v is not None})
    return sum(_number(_field(item, "stock", "quantity_available")) is not None for item in merged.values())


def summary_is_current(summary: dict, *, now: datetime | None = None) -> bool:
    data = summary.get("bento_summary") or {}
    if data.get("version") != VERSION:
        return False
    expires = data.get("valid_until")
    if not expires:
        return True
    try:
        return (now or datetime.now(timezone.utc)) < datetime.fromisoformat(expires)
    except (ValueError, TypeError):
        return False


def build_bento_summary(report: dict) -> dict:
    rows = [p for p in (report.get("parts") or []) if isinstance(p, dict)]
    lifecycle = dict(active=0, nrnd=0, obsolete=0, unknown=0)
    compliance = {topic: dict(pass_count=0, warning=0, unknown=0) for topic in ("RoHS", "REACH", "PFAS")}
    total = 0.0
    priced = zero_stock = single_source = 0
    currencies: set[str] = set()
    longest = None
    bars = []
    next_change = None
    for row in rows:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        fields = evidence.get("fields") or {}
        for field in fields.values() if isinstance(fields, dict) else ():
            if not isinstance(field, dict) or not field.get("retrieved_at"):
                continue
            try:
                retrieved = datetime.fromisoformat(str(field["retrieved_at"]).replace("Z", "+00:00"))
                if retrieved.tzinfo is None:
                    continue
                limit = _number(field.get("freshness_limit_seconds"))
                change = retrieved + timedelta(seconds=limit + 1) if field.get("current") is True and limit else None
                if field.get("freshness") == "invalid-future-timestamp":
                    change = retrieved
                if change is not None and (next_change is None or change < next_change):
                    next_change = change
            except (ValueError, OverflowError):
                continue
        level = str(_field(row, "Lifecycle", "lifecycle") or "").lower()
        if not level or re.search(r"unknown|unverified|not reported", level):
            lifecycle["unknown"] += 1
        elif re.search(r"obsolete|eol|end.of.life|discontinued", level):
            lifecycle["obsolete"] += 1
        elif re.search(r"nrnd|not recommended", level):
            lifecycle["nrnd"] += 1
        elif re.search(r"active|production", level):
            lifecycle["active"] += 1
        else:
            lifecycle["unknown"] += 1
        for topic, counts in compliance.items():
            category = _compliance(row, topic)
            counts["pass_count" if category == "pass" else category] += 1
        price = _number(_field(row, "Unit Price", "unit_price", "Best Price", "best_price"))
        qty = _number(_field(row, "Effective Quantity", "effective_quantity", "Quantity", "quantity"))
        currency = str(_field(row, "Unit Price Currency", "unit_price_currency", "Currency", "currency") or "USD").upper()
        if price is not None and price > 0 and qty is not None and _verified(row):
            total += price * qty
            priced += 1
            currencies.add(currency if re.fullmatch(r"[A-Z]{3}", currency) else "Mixed")
        lead = _number(_field(row, "Lead Time Weeks", "lead_time_weeks"))
        if lead is not None:
            longest = lead if longest is None else max(longest, lead)
        zero_stock += _number(_field(row, "Total Market Stock", "Stock", "stock", "total_market_stock")) == 0
        single_source += _source_count(row) == 1
        if len(bars) < 10:
            stock = _number(_field(row, "Total Market Stock", "Stock", "stock")) or 0
            bars.append(max(5, min(100, math.log10(stock + 1) * 27)))
    ranked = sorted(
        (p for p in rows if _risk_rank(p) >= 2),
        key=lambda p: (_risk_rank(p), _number(_field(p, "Risk Score", "risk_score")) or -1),
        reverse=True,
    )
    top = []
    for row in ranked[:4]:
        item = {k: row[k] for k in (
            "MPN", "mpn", "Manufacturer Part Number", "BOM Manufacturer", "bom_manufacturer",
            "Manufacturer", "manufacturer", "Risk Level", "risk_level", "risk_level_display",
            "Risk Score", "risk_score", "decision_risk",
        ) if k in row}
        reasons = _field(row, "risk_reasons", "Risk Reasons")
        if isinstance(reasons, list):
            reasons = reasons[0] if reasons else ""
        item["risk_reasons"] = [str(reasons or "")[:160]]
        top.append(item)
    result = {k: report[k] for k in _META if k in report}
    result.update(parts=[], dashboard_preview=True, bento_summary={
        "version": VERSION, "valid_until": next_change.isoformat() if next_change else None,
        "lifecycle": lifecycle, "compliance": compliance,
        "cost": {"total": total, "priced": priced, "currency": next(iter(currencies)) if len(currencies) == 1 else "Mixed" if currencies else "USD",
                 "complete": bool(rows) and priced == len(rows)},
        "stock": {"longest": longest, "zeroStock": zero_stock, "singleSource": single_source},
        "stock_bars": bars, "top_risk_parts": top, "row_count": len(rows),
    })
    return result
