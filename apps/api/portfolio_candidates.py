"""Live, evidence-backed candidate suggestions for a portfolio component."""
import math
import re
from typing import Any


def positive(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def suggested_candidates(rows: list[dict], original: str, baseline: dict) -> list[dict]:
    """Only present identity- and stock-verified active, RoHS-compliant listings."""
    result, seen = [], {original.casefold().strip()}
    base_price = positive(baseline.get("unit_price"))
    base_currency = str(baseline.get("unit_price_currency") or baseline.get("currency") or "").upper()
    if not baseline.get("supplier_data_verified"):
        base_price = None
    for row in rows:
        mpn = str(row.get("mpn") or "").strip()
        if not mpn or mpn.casefold() in seen:
            continue
        description = str(row.get("description") or "")
        if re.search(r'(?:^|[-_ /])(?:EVKIT|EVAL|KIT|EVB)(?:$|[-_ /])|evaluation board|development kit|\bmodule\b|\bassembly\b',
                     mpn + " " + description, re.I):
            continue
        rohs = row.get("compliance_evidence") or {}
        rohs = rohs.get("rohs") or {} if isinstance(rohs, dict) else {}
        status = str(row.get("rohs_status") or rohs.get("reported_value") or "").strip()
        evidence_class = str(row.get("rohs_evidence_class") or rohs.get("evidence_class") or "").lower()
        if (not row.get("source_identity_verified") or not row.get("stock_verified") or not positive(row.get("stock"))
            or row.get("lifecycle_conflict") or not re.fullmatch(r"active|in production", str(row.get("lifecycle_status") or "").strip(), re.I)
            or evidence_class != "live-authorized-supplier" or rohs.get("conflict") or rohs.get("partial")
            or not re.search(r"compliant|pass|meets", status, re.I)
            or re.search(r"non.?compliant|not.?compliant|fail|conflict|unknown|partial|exemption", status, re.I)
            or not (row.get("drop_in_verified") or row.get("simulation_fit_verified"))):
            continue
        seen.add(mpn.casefold())
        price = positive(row.get("unit_price"))
        currency = str(row.get("currency") or "").upper()
        result.append({"mpn": mpn, "manufacturer": str(row.get("manufacturer") or ""),
            "description": description, "stock": row.get("stock"), "unit_price": price, "currency": currency,
            "price_delta": price - base_price if price and base_price and currency and currency == base_currency else None,
            "lifecycle_status": row.get("lifecycle_status"), "rohs_status": status,
            "fit": "Verified drop-in" if row.get("drop_in_verified") else "Provisional · verify specs",
            "product_url": row.get("product_url") or "", "datasheet_url": row.get("datasheet_url") or "",
            "retrieved_at": row.get("retrieved_at") or ""})
        if len(result) == 3:
            break
    return result


def discover(report_part: dict, mpn: str) -> list[dict]:
    from apps.api.legacy_supplier_workflow import _part_analysis, _part_data_for_row, production_analysis_enabled, configured_supplier_count
    from apps.api.supply_refresh import hydrate_candidates
    from integrations.supplier_request_manager import supplier_time_budget

    if not production_analysis_enabled() or not configured_supplier_count():
        return []
    maker = str(report_part.get("manufacturer") or report_part.get("Manufacturer") or "")
    quantity = max(1, int(positive(report_part.get("quantity") or report_part.get("Quantity")) or 1))
    row = {"mpn": mpn, "mpn_normalized": mpn, "manufacturer": maker, "quantity": quantity,
           "required_units": quantity, "description": report_part.get("description") or report_part.get("Description") or ""}
    with supplier_time_budget(15):
        baseline = _part_data_for_row(row, supplier_retry_limit=0)
        analysis = _part_analysis(row, part_data=baseline, search_alternatives=True, force_refresh=True,
                                  reuse_original_data=True, discovery_budget_seconds=7)
        candidates = analysis.get("Alternate Candidates") or []
        hydrated, _ = hydrate_candidates(candidates, _part_data_for_row, quantity, original_mpn=mpn,
                                          original_data=baseline, limit=3)
    return suggested_candidates(hydrated, mpn, baseline)
