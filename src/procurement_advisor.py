"""Compact procurement intelligence used by Cadivor's overview and Procurement Advisor."""
from __future__ import annotations
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Dict, Iterable, Mapping
import pandas as pd
from src.part_images import normalize_supplier_image_url, part_image_markup


SOURCING_OVERRIDE_FIELDS = (
    "primary_supplier",
    "unit_price",
    "currency",
    "stock_available",
    "lead_time_weeks",
    "supplier_count",
    "lifecycle_status",
)
PROCUREMENT_CONTEXT_OVERRIDE_FIELDS = (
    "annual_demand",
    "target_unit_price",
    "target_currency",
    "required_by",
    "supplier_landed_costs",
)

def _t(v, default=""):
    if v is None:
        return default
    v = str(v).strip()
    return default if v.casefold() in {"", "nan", "none", "null"} else v

def _n(v, default=0.0):
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return default
        return float(v)
    except Exception:
        return default


def _maybe_n(value):
    """Parse a recorded finite number; blanks and invalid values stay unknown."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, str) and value.strip().casefold() in {"", "nan", "none", "null", "—", "-"}:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _truthy(value):
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "verified"}
    return bool(value)


def _parse_override(value):
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    return {}


def normalize_supplier_landed_costs(value: Any) -> dict[str, dict[str, Any]]:
    """Read user-entered landed unit costs keyed by normalized supplier name."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = {}
    if not isinstance(value, Mapping):
        return {}
    costs: dict[str, dict[str, Any]] = {}
    for key, raw in value.items():
        if not isinstance(raw, Mapping):
            continue
        supplier = _t(raw.get("supplier") or key)
        amount = _maybe_n(raw.get("unit_cost"))
        currency = _t(raw.get("currency")).upper()
        if not supplier or amount is None or amount < 0 or not re.fullmatch(r"[A-Z]{3}", currency):
            continue
        costs[supplier.casefold()] = {
            "supplier": supplier,
            "unit_cost": amount,
            "currency": currency,
            "basis": _t(raw.get("basis")) or "Supplier-confirmed landed unit cost",
        }
    return costs


def supplier_landed_cost_override(
    part: Mapping[str, Any],
    supplier: str,
    unit_cost: Any,
    currency: Any,
) -> dict[str, Any]:
    """Return a sourcing JSONB update with one supplier's landed unit cost."""
    name = _t(supplier)
    if not name:
        raise ValueError("Choose a supplier before saving a landed unit cost.")
    override = _parse_override(dict(part or {}).get("sourcing_override"))
    costs = normalize_supplier_landed_costs(
        override.get("supplier_landed_costs")
        or dict(part or {}).get("supplier_landed_costs")
    )
    raw = "" if unit_cost is None else str(unit_cost).strip()
    key = name.casefold()
    if not raw:
        costs.pop(key, None)
    else:
        amount = _maybe_n(raw)
        code = _t(currency).upper()
        if amount is None or amount < 0:
            raise ValueError("Landed unit cost must be a non-negative number, or blank.")
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise ValueError("Enter a three-letter currency code for the landed unit cost.")
        costs[key] = {
            "supplier": name,
            "unit_cost": amount,
            "currency": code,
            "basis": "Entered landed unit cost; confirm freight, tax/duty, and MOQ allocation",
        }
    if costs:
        override["supplier_landed_costs"] = costs
    else:
        override.pop("supplier_landed_costs", None)
    return override


def apply_sourcing_override(part: Mapping[str, Any]) -> Dict[str, Any]:
    """Overlay user-verified, current sourcing values without rewriting BOM evidence."""
    row = dict(part or {})
    if row.get("supplier_data_verified") is None and "Supplier Data Verified" in row:
        row["supplier_data_verified"] = row.get("Supplier Data Verified")
    override = _parse_override(row.get("sourcing_override"))
    row["_sourcing_override_fields"] = frozenset(override)
    for field in (*SOURCING_OVERRIDE_FIELDS, *PROCUREMENT_CONTEXT_OVERRIDE_FIELDS):
        if field in override:
            row[field] = override[field]
    if any(field in override for field in SOURCING_OVERRIDE_FIELDS):
        row["supplier_data_verified"] = any(
            override.get(field) not in (None, "")
            for field in SOURCING_OVERRIDE_FIELDS
        )
    return row


def normalize_sourcing_override(values: Mapping[str, Any]):
    """Validate editable sourcing values. Empty fields remain None, never zero defaults."""
    payload: Dict[str, Any] = {}
    errors = []
    payload["primary_supplier"] = _t(values.get("primary_supplier")) or None
    payload["lifecycle_status"] = _t(values.get("lifecycle_status")) or None
    payload["currency"] = _t(values.get("currency")).upper() or None
    for field, label, integer_only in (
        ("unit_price", "Unit price", False),
        ("stock_available", "Available stock", True),
        ("lead_time_weeks", "Lead time", False),
        ("supplier_count", "Supplier count", True),
        ("annual_demand", "Annual demand", True),
        ("target_unit_price", "Target unit price", False),
    ):
        raw = values.get(field)
        if raw is None or str(raw).strip() == "":
            payload[field] = None
            continue
        number = _maybe_n(raw)
        if number is None or number < 0 or (integer_only and not number.is_integer()):
            errors.append(f"{label} must be a non-negative {'whole number' if integer_only else 'number'}, or blank.")
            continue
        payload[field] = int(number) if integer_only else number
    if payload.get("unit_price") is not None and not payload.get("currency"):
        errors.append("Currency code is required when entering a unit price.")
    payload["target_currency"] = _t(values.get("target_currency")).upper() or None
    if payload.get("target_unit_price") is not None and not payload.get("target_currency"):
        errors.append("Target currency is required when entering a target unit price.")
    payload["required_by"] = _t(values.get("required_by")) or None
    raw_landed_costs = values.get("supplier_landed_costs")
    if raw_landed_costs is not None and not isinstance(raw_landed_costs, Mapping):
        errors.append("Supplier landed costs must be saved as supplier-to-cost records.")
        payload["supplier_landed_costs"] = {}
    else:
        payload["supplier_landed_costs"] = normalize_supplier_landed_costs(raw_landed_costs or {})
    return payload, errors


def persist_sourcing_update(
    supabase,
    *,
    user_id: str,
    mpn: str,
    workspace_id: str = "",
    description: str = "",
    category: str = "",
    sourcing_override: Mapping[str, Any],
    updated_at: str,
) -> int:
    """Save current sourcing metadata to matching rows owned by this user/workspace."""
    part_number = str(mpn or "").strip()
    if not str(user_id or "").strip() or not part_number:
        raise ValueError("A signed-in user and component MPN are required.")
    updates = {
        "description": str(description or "").strip() or None,
        "category": str(category or "").strip() or None,
        "sourcing_override": dict(sourcing_override or {}),
        "sourcing_updated_at": str(updated_at or "").strip(),
    }
    query = (
        supabase.table("analysis_parts")
        .update(updates)
        .eq("user_id", str(user_id))
        .eq("mpn", part_number)
    )
    if workspace_id:
        query = query.eq("workspace_id", str(workspace_id))
    response = query.select("id").execute()
    rows = getattr(response, "data", None) or []
    if not rows:
        raise RuntimeError("No saved component records were found to update.")
    return len(rows)


def _offer_updated_at(value: Any) -> str:
    offers = value
    if isinstance(offers, str):
        try:
            offers = json.loads(offers)
        except (TypeError, ValueError):
            offers = []
    if isinstance(offers, Mapping):
        offers = [offers]
    if not isinstance(offers, (list, tuple)):
        return ""
    timestamps = [
        str(offer.get("retrieved_at") or "").strip()
        for offer in offers
        if isinstance(offer, Mapping) and str(offer.get("retrieved_at") or "").strip()
    ]
    if not timestamps:
        return ""
    return max(timestamps)


def _part_currency(part: Mapping[str, Any]) -> str:
    explicit = _t(
        _first(
            part,
            "unit_price_currency",
            "Unit Price Currency",
            "currency",
            "Currency",
            default="",
        )
    )
    if explicit:
        return explicit.upper()
    offers = _first(part, "supplier_offers", "Supplier Offers", default=[]) or []
    if isinstance(offers, str):
        try:
            offers = json.loads(offers)
        except (TypeError, ValueError):
            offers = []
    if isinstance(offers, Mapping):
        offers = [offers]
    if not isinstance(offers, (list, tuple)):
        return ""
    supplier = _t(
        _first(
            part,
            "primary_supplier",
            "best_source",
            "Best Source",
            "supplier",
            "source",
            "Source",
            default="",
        )
    )
    currency_values = {
        _t(offer.get("currency")).upper()
        for offer in offers
        if isinstance(offer, Mapping)
        and _t(offer.get("currency"))
        and (not supplier or _t(offer.get("distributor")).casefold() == supplier.casefold())
    }
    if len(currency_values) == 1:
        return next(iter(currency_values))
    if not supplier:
        all_currencies = {
            _t(offer.get("currency")).upper()
            for offer in offers
            if isinstance(offer, Mapping) and _t(offer.get("currency"))
        }
        if len(all_currencies) == 1:
            return next(iter(all_currencies))
    return ""


def _updated_at(row: Mapping[str, Any]) -> str:
    return str(
        _first(
            row,
            "sourcing_updated_at",
            "Sourcing Updated At",
            "retrieved_at",
            "Retrieved At",
            "updated_at",
            default=_offer_updated_at(
                _first(row, "supplier_offers", "Supplier Offers", default=[])
            )
            or row.get("_analysis_created_at")
            or row.get("created_at")
            or "",
        )
        or ""
    ).strip()


def procurement_header_html(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None = None,
) -> str:
    """Render one part's saved identity, source date, and evidence-based next step."""
    part = apply_sourcing_override(part or {})

    def first(*keys: str, default: str = "Not recorded") -> str:
        for key in keys:
            value = part.get(key)
            if value is not None and str(value).strip().casefold() not in {"", "nan", "none"}:
                return str(value).strip()
        return default

    def display_date(value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return "Not recorded"
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed.strftime("%b %d, %Y")
        except (TypeError, ValueError):
            return raw[:10] if len(raw) >= 10 else raw

    offers = _first(part, "supplier_offers", "Supplier Offers", default=[]) or []
    if isinstance(offers, str):
        try:
            offers = json.loads(offers)
        except (TypeError, ValueError):
            offers = []
    if isinstance(offers, Mapping):
        offers = [offers]
    offer_dates = [
        str(row.get("retrieved_at") or "").strip()
        for row in offers
        if isinstance(row, Mapping) and str(row.get("retrieved_at") or "").strip()
    ] if isinstance(offers, (list, tuple)) else []
    last_updated_raw = _updated_at(part) or (
        max(offer_dates) if offer_dates else ""
    )
    if _t(part.get("sourcing_updated_at")):
        updated_source = "Sourcing edit"
    elif _t(part.get("updated_at")):
        updated_source = "Saved record"
    elif offer_dates:
        updated_source = "Supplier lookup"
    elif _t(part.get("_analysis_created_at") or part.get("created_at")):
        updated_source = "BOM analysis"
    else:
        updated_source = ""
    mpn = html_escape(first("mpn", "MPN", "part_number", default="Part"))
    maker = html_escape(first("manufacturer", "Manufacturer"))
    description = html_escape(first("description", "Description", "part_description", "product_description"))
    normalized = _recommend(dict(part))
    lifecycle = html_escape(normalized.get("Lifecycle Status") or "Not recorded")
    category = html_escape(first("category", "Category", "component_category", "device_type", "component_type", "part_type", "architecture"))
    price = (recommendation or normalized).get("Unit Price")
    currency = _part_currency(part)
    price_label = "Not recorded" if price in (None, "") else html_escape(
        f"{price} {currency}" if currency else price
    )
    updated = html_escape(display_date(last_updated_raw))
    if updated_source and updated != "Not recorded":
        updated += f"<small>{html_escape(updated_source)}</small>"
    image_url = normalize_supplier_image_url(
        _first(part, "image_url", "Image URL", "photo_url", default="")
    )
    photo = part_image_markup(
        image_url,
        first("mpn", "MPN", "part_number", default=""),
        size=64,
        part=dict(part),
    )
    action = html_escape(str((recommendation or {}).get("Recommendation") or "Check a configured source"))
    next_step = html_escape(str((recommendation or {}).get("Next Step") or "Confirm the current supplier, stock, and lead time before making a purchasing decision."))
    missing = str((recommendation or {}).get("Missing Sourcing Data") or "").strip()
    evidence_note = (
        f"<p class='cv-pa-evidence-gap'><strong>Still needed:</strong> {html_escape(missing)}. "
        "Cadivor leaves missing supplier evidence unscored; confirm it with a source your team uses or record a clearly labeled manual quote.</p>"
        if missing
        else "<p class='cv-pa-evidence-ok'>Based on the sourcing fields recorded for this component.</p>"
    )
    fields = (
        ("MPN", mpn),
        ("Manufacturer", maker),
        ("Description", description),
        ("Lifecycle", lifecycle),
        ("Category", category),
        ("Unit price", price_label),
        ("Last updated", updated),
    )
    cells = "".join(
        f"<div class='cv-pa-field'><span>{label}</span><strong>{value}</strong></div>"
        for label, value in fields
    )
    return (
        "<style>"
        ".cv-pa-part-head{display:flex;gap:14px;align-items:center;background:#fff;border:1px solid #e6edf5;border-radius:16px;padding:14px 16px;margin:0 0 12px}"
        ".cv-pa-meta-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px 16px;flex:1;min-width:0}"
        ".cv-pa-field{min-width:0}.cv-pa-field span{display:block;color:#64748b;font-size:10px;font-weight:750;letter-spacing:.045em;text-transform:uppercase;margin-bottom:4px}"
        ".cv-pa-field strong{display:block;color:#0f172a;font-size:12px;line-height:1.35;overflow-wrap:anywhere;font-weight:700}"
        ".cv-pa-field strong small{display:block;color:#64748b;font-size:10px;font-weight:500;margin-top:2px}"
        ".cv-pa-recommendation{background:#eff6ff;border:1px solid #dbeafe;border-radius:16px;padding:14px 18px;margin:0 0 14px}"
        ".cv-pa-recommendation h2{font-size:16px;margin:2px 0 5px;color:#0f172a}.cv-pa-recommendation p{margin:4px 0;color:#334155;font-size:12px;line-height:1.45}"
        ".cv-pa-evidence-gap{color:#92400e!important}.cv-pa-evidence-ok{color:#166534!important}"
        "@media(max-width:700px){.cv-pa-part-head{align-items:flex-start}.cv-pa-meta-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}"
        "</style>"
        f"<div class='cv-pa-part-head'>{photo}<div class='cv-pa-meta-grid'>{cells}</div></div>"
        f"<div class='cv-pa-recommendation'><span class='cv-ap-meta'>Recommended next step</span><h2>{action}</h2>"
        f"<p>{next_step}</p>{evidence_note}</div>"
    )


def procurement_page_header_html() -> str:
    """Render the page heading used by the sourcing recommendation workspace."""
    return (
        "<style>"
        ".cv-pa-page-head{margin:0 0 22px}.cv-pa-breadcrumb{color:#64748b;font-size:15px;font-weight:650;margin:0 0 14px}"
        ".cv-pa-breadcrumb span{padding:0 10px;color:#94a3b8}.cv-pa-page-head h1{margin:0;color:#111827;font-size:52px;line-height:1.08;letter-spacing:-.04em;font-weight:820}"
        ".cv-pa-page-head p{margin:12px 0 0;color:#64748b;font-size:19px;line-height:1.5}"
        "@media(max-width:700px){.cv-pa-page-head h1{font-size:32px}.cv-pa-page-head p{font-size:15px}}"
        "</style>"
        "<div class='cv-pa-page-head'><div class='cv-pa-breadcrumb'>Procurement Advisor"
        "<span aria-hidden='true'>›</span>Sourcing Recommendation</div>"
        "<h1>Procurement advisor</h1>"
        "<p>Review exact-part supplier snapshots and identify gaps in stock, price, lead time, and lifecycle evidence. Confirm availability and quotes with the distributor before purchasing.</p></div>"
    )


def _procurement_icon_svg(name: str, size: int = 24) -> str:
    """Return a small, consistent line icon for the Procurement Advisor."""
    paths = {
        "star": '<path d="m12 2.75 2.82 5.72 6.31.92-4.56 4.45 1.08 6.28L12 17.16 6.35 20.12l1.08-6.28-4.56-4.45 6.31-.92L12 2.75Z" fill="currentColor" stroke="currentColor"/>',
        "shield": '<path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z"/>',
        "chart": '<path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
        "clock": '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
        "layers": '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 16 9 5 9-5"/>',
        "calculator": '<rect x="4" y="2" width="16" height="20" rx="2"/><path d="M8 6h8"/><path d="M8 11h.01M12 11h.01M16 11h.01M8 16h.01M12 16h.01M16 16h.01"/>',
        "check": '<circle cx="12" cy="12" r="10"/><path d="m8 12 2.5 2.5L16 9"/>',
    }
    path = paths.get(str(name or "").strip().casefold())
    if not path:
        return ""
    return (
        f"<svg viewBox='0 0 24 24' width='{int(size)}' height='{int(size)}' "
        "fill='none' stroke='currentColor' stroke-width='1.8' "
        "stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'>"
        f"{path}</svg>"
    )


def lifecycle_disagreement_note(part: Mapping[str, Any], lifecycle: str) -> str:
    """Name saved lifecycle sources when the status says they disagree."""
    if "conflict" not in str(lifecycle or "").casefold() and not part.get("lifecycle_conflict"):
        return ""
    evidence = part.get("lifecycle_evidence") or part.get("Lifecycle Evidence") or []
    bits: list[str] = []
    if isinstance(evidence, list):
        for item in evidence:
            if not isinstance(item, Mapping):
                continue
            source = _t(item.get("source") or item.get("supplier"))
            status = _t(item.get("status") or item.get("lifecycle"))
            when = _t(item.get("retrieved_at") or item.get("timestamp"))[:19]
            detail = " · ".join(bit for bit in (source, status, when) if bit)
            if detail:
                bits.append(detail)
    if bits:
        text = "Sources disagree: " + "; ".join(bits[:4])
    else:
        text = "Saved records disagree. This analysis did not keep each source and timestamp."
    return f"<span class='cv-pa-lifecycle-note'>{html_escape(text)}</span>"


def procurement_part_summary_html(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None = None,
    analysis: Mapping[str, Any] | None = None,
) -> str:
    """Render the selected part facts without inferring missing commercial data."""
    part = apply_sourcing_override(part or {})
    recommendation = recommendation or _recommend(dict(part))
    analysis = analysis or {}

    def first(*keys: str, default: str = "Not recorded") -> str:
        value = _first(part, *keys)
        if value is None:
            value = _first(analysis, *keys)
        return _t(value, default) if value is not None else default

    def number_label(value: Any, suffix: str = "") -> str:
        number = _maybe_n(value)
        if number is None:
            return "Not recorded"
        text = f"{number:,.0f}" if number.is_integer() else f"{number:,.2f}".rstrip("0").rstrip(".")
        return text + suffix

    part_number = first("mpn", "MPN", "part_number", default="Component")
    description = first("description", "Description", "part_description", "product_description")
    manufacturer = first("manufacturer", "Manufacturer")
    lifecycle = _t(recommendation.get("Lifecycle Status"), "Not recorded")
    annual_demand = number_label(
        _first(part, "annual_demand", "annual_quantity", "yearly_demand"), " units"
    )
    if annual_demand == "Not recorded":
        annual_demand = "Not provided"
    currency = _t(
        _first(part, "target_currency", "target_price_currency", default="")
    ).upper() or _part_currency(part)
    target_price = _maybe_n(_first(part, "target_unit_price", "target_price"))
    if target_price is None:
        target_price_label = "Not provided"
    elif currency:
        target_price_label = f"{target_price:,.4g} {currency}"
    else:
        target_price_label = f"{target_price:,.4g} (currency not recorded)"
    required_by = first(
        "required_by", "required_date", "need_by_date", "required_at", default="Not provided"
    )
    bom_label = first("bom_name", "filename", "project_name", default="Not recorded")
    revision = first("bom_revision", "revision", "rev", default="")
    bom_value = f"BOM: Rev {revision}" if revision and revision != "Not recorded" else f"BOM: {bom_label}"
    action = _t(recommendation.get("Recommendation"), "Check a configured source")
    lifecycle_key = lifecycle.casefold()
    lifecycle_tone = (
        "good"
        if any(token in lifecycle_key for token in ("active", "production", "preferred"))
        else "warn"
        if any(token in lifecycle_key for token in ("obsolete", "eol", "end of life", "nrnd"))
        else ""
    )
    image = part_image_markup(
        _first(part, "image_url", "Image URL", "photo_url", default=""),
        part_number,
        size=120,
        part=dict(part),
    )
    offers = normalize_supplier_offer_records(part)
    sourcing_status, _coverage_detail, offer_row_summary = _supplier_coverage_copy(
        recommendation.get("Supplier Sources"), offers
    )
    if offer_row_summary:
        sourcing_status = f"{sourcing_status} · {offer_row_summary}"
    fields = (
        ("Annual demand", annual_demand),
        ("Target unit price", target_price_label),
        ("Required by", required_by),
        ("Sourcing status", sourcing_status),
    )
    cells = "".join(
        f"<div class='cv-pa-summary-fact'><span>{html_escape(label)}</span><strong>{html_escape(value)}</strong>"
        f"{'<small>Action recommended</small>' if label == 'Sourcing status' and action != 'No immediate action' else ''}</div>"
        for label, value in fields
    )
    return (
        "<style>"
        ".cv-pa-summary{display:grid;grid-template-columns:120px minmax(280px,1.6fr) repeat(4,minmax(135px,1fr));gap:22px;align-items:start;padding:24px 26px;margin:0 0 20px;background:#fff;border:1px solid #e2e8f0;border-radius:14px;box-shadow:0 3px 10px rgba(15,23,42,.035)}"
        ".cv-pa-summary-image{width:120px;height:120px;display:flex;align-items:center;justify-content:center;border-radius:10px;background:#f1f5f9;overflow:hidden;margin-right:4px}.cv-pa-summary-image img{max-width:100%;max-height:100%;object-fit:contain}"
        ".cv-pa-summary-identity{min-width:0;padding-left:8px}.cv-pa-summary-mpn{font-size:14px;color:#64748b;font-weight:750;letter-spacing:.045em;margin-bottom:6px}.cv-pa-summary-identity h2{font-size:23px;line-height:1.22;color:#0f172a;margin:0 0 6px;font-weight:780}.cv-pa-summary-identity p{font-size:16px;line-height:1.4;color:#64748b;margin:0 0 10px;overflow-wrap:anywhere}"
        ".cv-pa-chip{display:inline-flex;align-items:center;max-width:100%;min-height:32px;box-sizing:border-box;border-radius:8px;background:#eef2f7;color:#475569;padding:6px 10px;margin:0 6px 6px 0;font-size:13px;font-weight:700;line-height:1.25;white-space:normal}.cv-pa-chip--good{background:#dcfce7;color:#15803d}.cv-pa-chip--warn{background:#fef3c7;color:#92400e}.cv-pa-chip--bom{max-width:100%;overflow-wrap:anywhere}"
        ".cv-pa-lifecycle-note{display:block;margin-top:8px;color:#64748b;font-size:12px;line-height:1.4}"
        ".cv-pa-summary-fact{min-height:62px;padding-left:16px;border-left:1px solid #e2e8f0;min-width:0}.cv-pa-summary-fact span{display:block;color:#64748b;font-size:13px;font-weight:700;margin-bottom:7px}.cv-pa-summary-fact strong{display:block;color:#0f172a;font-size:17px;line-height:1.35;overflow-wrap:anywhere}.cv-pa-summary-fact small{display:block;color:#64748b;font-size:12px;margin-top:4px}"
        "@media(max-width:1100px){.cv-pa-summary{grid-template-columns:100px minmax(220px,1fr) repeat(2,minmax(130px,1fr))}.cv-pa-summary-image{width:100px;height:100px}.cv-pa-summary-fact{padding:10px 0 0;border:0;border-top:1px solid #e2e8f0}}"
        "@media(max-width:650px){.cv-pa-summary{grid-template-columns:68px 1fr;gap:10px;padding:14px}.cv-pa-summary-image{width:68px;height:68px}.cv-pa-summary-identity h2{font-size:18px}.cv-pa-summary-fact{grid-column:span 1}.cv-pa-summary-fact:nth-last-child(2){grid-column:span 2}}"
        "</style>"
        f"<div class='cv-pa-summary'><div class='cv-pa-summary-image'>{image}</div>"
        f"<div class='cv-pa-summary-identity'><div class='cv-pa-summary-mpn'>{html_escape(part_number)} · {html_escape(manufacturer)}</div>"
        f"<h2>{html_escape(description if description != 'Not recorded' else part_number)}</h2>"
        f"<p>{html_escape(first('component_type','category','device_type','part_type'))}</p>"
        f"<span class='cv-pa-chip cv-pa-chip--{lifecycle_tone}'>{html_escape(f'Lifecycle: {lifecycle}')}</span>"
        f"{lifecycle_disagreement_note(part, lifecycle)}"
        f"<span class='cv-pa-chip cv-pa-chip--bom' title='{html_escape(bom_label)}'>{html_escape(bom_value)}</span></div>{cells}</div>"
    )


def _trusted_sourcing_values(part: Mapping[str, Any]) -> dict[str, Any]:
    """Return only current field evidence, plus explicit user-entered overrides.

    Reuse the report evidence contract so Procurement cannot accept a supplier
    identity or field snapshot that reports mark stale, future-dated, incomplete,
    or unverified.
    """
    raw_part = dict(part or {})
    override = _parse_override(raw_part.get("sourcing_override"))
    manual_fields = set(override)
    requested_mpn = _t(_first(raw_part, "mpn", "MPN", "part_number", "manufacturer_part_number"))
    values = {
        field: override.get(field) if field in manual_fields else None
        for field in SOURCING_OVERRIDE_FIELDS
    }
    if not requested_mpn:
        return values

    from apps.api.evidence_contract import EVIDENCE_LIVE, classify_part_evidence

    evidence = classify_part_evidence(raw_part)
    fields = evidence.get("fields") if isinstance(evidence.get("fields"), Mapping) else {}
    identity = fields.get("identity") if isinstance(fields.get("identity"), Mapping) else {}
    if identity.get("evidence_class") != EVIDENCE_LIVE:
        return values

    price = fields.get("price") if isinstance(fields.get("price"), Mapping) else {}
    if (
        "unit_price" not in manual_fields
        and price.get("evidence_class") == EVIDENCE_LIVE
        and price.get("current") is True
        and price.get("quantity_break_applies") is True
    ):
        values["unit_price"] = _maybe_n(price.get("reported_value"))
        values["currency"] = _t(price.get("currency")).upper() or None

    stock = fields.get("stock") if isinstance(fields.get("stock"), Mapping) else {}
    if (
        "stock_available" not in manual_fields
        and stock.get("evidence_class") == EVIDENCE_LIVE
        and stock.get("current") is True
        and stock.get("complete") is True
    ):
        from integrations.stock_coercion import parse_stock_total

        values["stock_available"] = parse_stock_total(stock.get("observed_total"))

    from src.risk_engine import _coverage_complete as risk_coverage_complete

    coverage_complete, configured_count = risk_coverage_complete(raw_part)
    if "supplier_count" not in manual_fields and coverage_complete:
        supplier_count = _maybe_n(_first(raw_part, "supplier_count", "Supplier Count", "Supplier Sources"))
        if (
            supplier_count is not None
            and supplier_count >= 0
            and supplier_count.is_integer()
            and supplier_count <= configured_count
        ):
            values["supplier_count"] = int(supplier_count)

    supplier = _t(_first(raw_part, "Best Source", "primary_supplier", "best_source", "supplier", "source"))
    if "primary_supplier" not in manual_fields and _authorized_distributor_name(supplier):
        values["primary_supplier"] = supplier

    lead_time = fields.get("lead_time") if isinstance(fields.get("lead_time"), Mapping) else {}
    if (
        "lead_time_weeks" not in manual_fields
        and lead_time.get("evidence_class") == EVIDENCE_LIVE
        and lead_time.get("current") is True
    ):
        values["lead_time_weeks"] = _maybe_n(
            _first(raw_part, "Lead Time Weeks", "lead_time_weeks", "Lead Time (Weeks)")
        )

    lifecycle = fields.get("lifecycle") if isinstance(fields.get("lifecycle"), Mapping) else {}
    if (
        "lifecycle_status" not in manual_fields
        and lifecycle.get("evidence_class") == EVIDENCE_LIVE
        and lifecycle.get("current") is True
    ):
        values["lifecycle_status"] = _t(
            _first(raw_part, "Lifecycle", "lifecycle_status", "Lifecycle Status")
        ) or None
    return values


def _authorized_distributor_name(value: Any) -> bool:
    from src.supplier_source_identity import is_supported_distributor

    return is_supported_distributor(value)


def _aware_timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _supplier_product_url_matches_supplier(supplier: Any, value: Any) -> bool:
    """Require an HTTPS listing link on the named distributor's own domain."""
    from src.supplier_source_identity import supplier_listing_url_is_valid

    return supplier_listing_url_is_valid(supplier, value)


def _is_exact_mpn(candidate: Any, requested: Any) -> bool:
    try:
        from src.normalizer import normalize_part_number

        return bool(candidate and requested and normalize_part_number(str(candidate)) == normalize_part_number(str(requested)))
    except Exception:  # noqa: BLE001
        return bool(str(candidate or "").strip().casefold() == str(requested or "").strip().casefold())


def normalize_supplier_offer_records(part: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read saved distributor quotes and the current source as comparison rows."""
    from apps.api.evidence_contract import EVIDENCE_LIVE, classify_part_evidence, is_current_supplier_snapshot

    raw_part = dict(part or {})
    trusted_values = _trusted_sourcing_values(raw_part)
    part = apply_sourcing_override(raw_part)
    requested_mpn = _t(_first(part, "mpn", "MPN", "part_number", "manufacturer_part_number"))
    bom_quantity = _first(part, "effective_quantity", "Effective Quantity", "quantity", "Quantity", "qty")
    from src.saved_bom_cost import normalize_saved_offers, select_supplier_offer
    # The preserved Streamlit analysis rows use "Supplier Offers" while the
    # Next.js/Postgres rows use "supplier_offers". Accept both shapes so the
    # migration does not silently discard saved distributor quotes.
    offers = _first(part, "supplier_offers", "Supplier Offers", default=[]) or []
    if isinstance(offers, str):
        try:
            offers = json.loads(offers)
        except (TypeError, ValueError):
            offers = []
    if isinstance(offers, Mapping):
        offers = [offers]
    if not isinstance(offers, (list, tuple)):
        offers = []

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, float | None, str, float | None]] = set()
    for raw in offers:
        if not isinstance(raw, Mapping):
            continue
        supplier = _t(_first(raw, "distributor", "source", "supplier", default=""))
        if not supplier or supplier.casefold() in {"unknown", "not recorded", "no supplier match", "—", "-"}:
            continue
        price = _maybe_n(_first(raw, "unit_price", "price"))
        currency = _t(_first(raw, "currency", "unit_price_currency", default="")).upper()
        stock = _maybe_n(_first(raw, "stock", "stock_total", "available_stock"))
        lead = _maybe_n(_first(raw, "lead_time_weeks", "lead_time"))
        break_quantity = _maybe_n(_first(raw, "price_break_quantity", "quantity"))
        raw_breaks = _first(raw, "price_breaks", "Price Breaks", default=[]) or []
        price_breaks: list[dict[str, Any]] = []
        if isinstance(raw_breaks, Mapping):
            raw_breaks = [raw_breaks]
        if isinstance(raw_breaks, (list, tuple)):
            for price_break in raw_breaks:
                if not isinstance(price_break, Mapping):
                    continue
                quantity = _maybe_n(
                    _first(price_break, "quantity", "qty", "break_quantity", default=None)
                )
                tier_price = _maybe_n(
                    _first(price_break, "unit_price", "price", default=None)
                )
                if quantity is None or tier_price is None:
                    continue
                price_breaks.append(
                    {
                        "quantity": int(quantity) if quantity.is_integer() else quantity,
                        "unit_price": tier_price,
                        "currency": _t(
                            _first(price_break, "currency", "unit_price_currency", default=currency)
                        ).upper(),
                    }
                )
        price_breaks.sort(key=lambda item: float(item["quantity"]))
        if not price_breaks and price is not None and break_quantity is not None:
            price_breaks.append(
                {
                    "quantity": int(break_quantity) if break_quantity.is_integer() else break_quantity,
                    "unit_price": price,
                    "currency": currency,
                }
            )
        key = (supplier.casefold(), price, currency, break_quantity)
        if key in seen:
            continue
        seen.add(key)
        offered_mpn = _t(
            _first(raw, "offered_mpn", "mpn", "part_number", "manufacturer_part_number", default="")
        )
        normalized_offer = normalize_saved_offers([raw])
        comparable_offer = None
        if normalized_offer and requested_mpn:
            comparable_offer = select_supplier_offer(
                normalized_offer,
                mpn=requested_mpn,
                supplier=supplier,
                unit_price=price,
                currency=currency,
                quantity=bom_quantity,
            )
        retrieved_at = _first(raw, "retrieved_at", "updated_at")
        identity_evidence = classify_part_evidence(raw_part)
        identity_live = identity_evidence.get("fields", {}).get("identity", {}).get("evidence_class") == EVIDENCE_LIVE
        exact_offer = bool(offered_mpn and _is_exact_mpn(offered_mpn, requested_mpn))
        listing_url = _first(raw, "product_url", "product_detail_url", "source_url", default="")
        exact_listing = bool(
            identity_live
            and exact_offer
            and _authorized_distributor_name(supplier)
            and _supplier_product_url_matches_supplier(supplier, listing_url)
        )
        current_price = bool(
            exact_listing
            and comparable_offer
            and comparable_offer.get("quantity_break_applies") is True
            and is_current_supplier_snapshot("price", retrieved_at)
        )
        current_stock = bool(
            exact_listing
            and stock is not None
            and is_current_supplier_snapshot("stock", retrieved_at)
        )
        current_lead_time = bool(
            exact_listing
            and lead is not None
            and is_current_supplier_snapshot("lead_time", retrieved_at)
        )
        rows.append({
            "supplier": supplier,
            "offered_mpn": offered_mpn,
            "offered_manufacturer": _t(
                _first(raw, "offered_manufacturer", "manufacturer", "brand", default="")
            ),
            "unit_price": price,
            "currency": currency,
            "price_breaks": price_breaks,
            "stock": int(stock) if stock is not None and stock.is_integer() else stock,
            "lead_time_weeks": lead,
            "price_break_quantity": break_quantity,
            "minimum_order_quantity": _maybe_n(
                _first(raw, "minimum_order_quantity", "moq", "minimum_order_qty", default=None)
            ),
            "pack_quantity": _maybe_n(
                _first(raw, "pack_quantity", "order_multiple", "package_quantity", default=None)
            ),
            "valid_until": _t(
                _first(raw, "valid_until", "quote_valid_until", "valid_to", "expires_at", default="")
            ),
            "quote_reference": _t(_first(raw, "quote_reference", "quote_number", default="")),
            "region": _t(_first(raw, "region", "ship_from", "country", default="")),
            "supply_risk": _t(_first(raw, "supply_risk", "risk_level", default="")),
            "product_url": _t(listing_url),
            "retrieved_at": _t(retrieved_at),
            "is_current": bool(exact_listing and (current_price or current_stock or current_lead_time)),
            "price_verified": current_price,
            "stock_verified": current_stock,
            "lead_time_verified": current_lead_time,
        })

    # Keep older/top-level source fields visible for review, but never let them
    # inherit trusted flags. They may lack exact MPN lineage or field-level
    # timestamps; the comparison UI will label those values unverified.
    live_identity_source = _t(trusted_values.get("primary_supplier"))
    current_supplier = live_identity_source or _t(
        _first(part, "primary_supplier", "best_source", "Best Source", "supplier", "source")
    )
    if current_supplier.casefold() in {"unknown", "not recorded", "no supplier match", "—", "-"}:
        current_supplier = ""
    current_price = _maybe_n(
        trusted_values.get("unit_price")
        if trusted_values.get("unit_price") is not None
        else _first(part, "unit_price", "Unit Price", "price")
    )
    current_currency = _t(
        trusted_values.get("currency")
        or _first(part, "unit_price_currency", "Unit Price Currency", "currency", "Currency")
    ).upper()
    classified = classify_part_evidence(raw_part)
    classified_fields = classified.get("fields") if isinstance(classified.get("fields"), Mapping) else {}
    price_evidence = classified_fields.get("price") if isinstance(classified_fields.get("price"), Mapping) else {}
    price_source = _t(
        price_evidence.get("source")
        or _first(part, "price_source", "Unit Price Source", default="")
    )
    price_url = price_evidence.get("product_url") or _first(part, "product_url", "Product URL", default="")
    current_price_verified = bool(
        trusted_values.get("unit_price") is not None
        and "unit_price" not in set(_parse_override(dict(part or {}).get("sourcing_override")))
        and price_source
        and price_source.casefold() == current_supplier.casefold()
        and price_evidence.get("evidence_class") == EVIDENCE_LIVE
        and price_evidence.get("current") is True
        and price_evidence.get("quantity_break_applies") is True
        and _authorized_distributor_name(price_source)
        and _supplier_product_url_matches_supplier(price_source, price_url)
    )
    current_stock = None
    manual_fields = set(_parse_override(dict(part or {}).get("sourcing_override")))
    matching_stock = []
    if "stock_available" in manual_fields:
        current_stock = _maybe_n(trusted_values.get("stock_available"))
    else:
        # stock_available can be a total across several distributors. Attach a
        # count to a supplier row only when that supplier has its own exact,
        # timestamped observation; never copy an aggregate into the primary
        # supplier's row.
        stock_rows = _first(part, "stock_evidence", "Stock Evidence", default=[]) or []
        if isinstance(stock_rows, Mapping):
            stock_rows = [stock_rows]
        try:
            from src.normalizer import normalize_part_number
            from integrations.stock_coercion import parse_stock_total

            for item in stock_rows if isinstance(stock_rows, (list, tuple)) else []:
                if not isinstance(item, Mapping):
                    continue
                item_source = _t(_first(item, "source", "supplier"))
                item_mpn = _t(item.get("mpn"))
                retrieved = _aware_timestamp(item.get("retrieved_at"))
                source_url = _first(item, "product_url", "source_url", "url", default="")
                stock_amount = parse_stock_total(_first(item, "stock", "stock_total"))
                if (
                    bool(live_identity_source)
                    and item_source.casefold() == current_supplier.casefold()
                    and item_mpn
                    and normalize_part_number(item_mpn) == normalize_part_number(requested_mpn)
                    and _authorized_distributor_name(item_source)
                    and _supplier_product_url_matches_supplier(item_source, source_url)
                    and retrieved is not None
                    and is_current_supplier_snapshot("stock", retrieved.isoformat())
                    and stock_amount is not None
                ):
                    matching_stock.append((retrieved, stock_amount))
        except Exception:  # noqa: BLE001
            matching_stock = []
        if matching_stock:
            current_stock = max(matching_stock, key=lambda row: row[0])[1]
    current_lead = _maybe_n(trusted_values.get("lead_time_weeks"))
    lead_source = _t(_first(part, "lead_time_source", "Lead Time Source"))
    if (
        "lead_time_weeks" not in manual_fields
        and current_supplier
        and lead_source.casefold() != current_supplier.casefold()
    ):
        current_lead = None
    lead_time_snapshot = _aware_timestamp(
        _first(part, "lead_time_retrieved_at", "Lead Time Retrieved At")
    )
    current_lead_live_source = bool(
        current_lead is not None
        and "lead_time_weeks" not in manual_fields
        and current_supplier
        and lead_source.casefold() == current_supplier.casefold()
        and _authorized_distributor_name(lead_source)
        and lead_time_snapshot is not None
    )
    if current_supplier:
        match = next((row for row in rows if row["supplier"].casefold() == current_supplier.casefold()), None)
        if match is None:
            rows.append({
                "supplier": current_supplier,
                "unit_price": current_price,
                "currency": current_currency,
                "price_breaks": [],
                "stock": int(current_stock) if current_stock is not None and current_stock.is_integer() else current_stock,
                "lead_time_weeks": current_lead,
                "price_break_quantity": None,
                "minimum_order_quantity": None,
                "pack_quantity": None,
                "valid_until": "",
                "quote_reference": "",
                "offered_mpn": "",
                "offered_manufacturer": "",
                "region": "",
                "supply_risk": "",
                "product_url": _t(_first(part, "product_url", "source_url", default="")),
                "retrieved_at": _updated_at(part),
                "is_current": bool(live_identity_source and current_supplier == live_identity_source),
                "price_verified": current_price_verified,
                "stock_verified": current_stock is not None and (
                    "stock_available" in manual_fields or bool(matching_stock)
                ),
                "lead_time_verified": current_lead_live_source,
            })
        else:
            match["is_current"] = bool(
                match.get("is_current")
                or (live_identity_source and current_supplier == live_identity_source)
            )
            if match.get("unit_price") is None:
                match["unit_price"] = current_price
            if not match.get("currency"):
                match["currency"] = current_currency
            if match.get("stock") is None and current_stock is not None:
                match["stock"] = int(current_stock) if current_stock is not None and current_stock.is_integer() else current_stock
            if match.get("lead_time_weeks") is None:
                match["lead_time_weeks"] = current_lead
            match["price_verified"] = bool(match.get("price_verified") or current_price_verified)
            match["stock_verified"] = bool(match.get("stock_verified") or (current_stock is not None and ("stock_available" in manual_fields or matching_stock)))
            match["lead_time_verified"] = bool(match.get("lead_time_verified") or current_lead_live_source)

    # A saved supplier listing can have several price-break rows. Lead time
    # belongs to the exact product listing, not a particular unit-price tier.
    # Backfill older rows only when supplier, MPN, listing URL, and retrieval
    # time match the current lead-time evidence.
    if current_lead_live_source and lead_time_snapshot is not None:
        for offer_row in rows:
            offer_retrieved = _aware_timestamp(offer_row.get("retrieved_at"))
            if (
                str(offer_row.get("supplier") or "").casefold() != lead_source.casefold()
                or not _is_exact_mpn(offer_row.get("offered_mpn"), requested_mpn)
                or offer_retrieved is None
                or offer_retrieved != lead_time_snapshot
                or not _supplier_product_url_matches_supplier(
                    lead_source, offer_row.get("product_url")
                )
            ):
                continue
            if offer_row.get("lead_time_weeks") is None:
                offer_row["lead_time_weeks"] = current_lead
            offer_row["lead_time_verified"] = True
            offer_row["is_current"] = True
    return rows


def _supplier_coverage_copy(
    supplier_count: Any,
    offers: list[Mapping[str, Any]],
) -> tuple[str, str, str]:
    """Explain saved supplier counts separately from saved offer rows."""
    count = _maybe_n(supplier_count)
    offer_rows = len(offers)
    if count is None and offers:
        count = float(len({str(row.get("supplier") or "").casefold() for row in offers}))
        coverage = (
            f"{int(count)} supplier source{'s' if int(count) != 1 else ''} represented"
        )
        detail_prefix = "Supplier count is inferred from saved offers"
    elif count is None:
        coverage = "Not reported by supplier"
        detail_prefix = "No saved supplier count is available"
    else:
        coverage = (
            "Single source"
            if int(count) == 1
            else f"{int(count)} recorded sources"
        )
        detail_prefix = "Saved supplier source count"

    if offer_rows:
        row_summary = f"{offer_rows} saved offer row{'s' if offer_rows != 1 else ''} shown"
        detail = f"{detail_prefix}; {row_summary} in the comparison table."
    else:
        row_summary = ""
        detail = f"{detail_prefix}; no saved offer rows are available to compare."
    return coverage, detail, row_summary


def supplier_comparison_dataframe(
    part: Mapping[str, Any], *, selected_supplier: str = "", view: str = "Key comparison"
) -> pd.DataFrame:
    """Create a string-only quote table so mixed supplier values never reach Arrow."""
    offers = normalize_supplier_offer_records(part)
    trusted_values = _trusted_sourcing_values(part or {})
    currency = _t(trusted_values.get("currency")).upper()
    current_price = _maybe_n(trusted_values.get("unit_price"))
    prices = [
        row["unit_price"] for row in offers
        if row.get("price_verified") and row.get("unit_price") is not None
        and currency and row.get("currency") == currency
    ]
    best_price = min(prices) if prices else None
    columns = ["Selected", "Supplier", "Unit price", "Price vs current", "Available stock", "Lead time", "Region", "Supply risk", "Unit price index"]
    if view == "All evidence":
        columns.extend(["Price break", "Retrieved", "Product page"])
    display_rows = []
    for row in offers:
        price = row.get("unit_price")
        row_currency = row.get("currency")
        same_currency = bool(currency and row_currency == currency)
        if price is not None and row.get("price_verified"):
            price_label = money_label(price, row_currency)
        elif price is not None:
            price_label = f"Unverified · {money_label(price, row_currency)}"
        else:
            price_label = "Not reported by supplier"
        delta = "—"
        if row.get("price_verified") and price is not None and current_price is not None and same_currency and current_price > 0:
            pct = (price / current_price - 1) * 100
            delta = f"{pct:+.1f}%" if abs(pct) >= .05 else "Current price"
        stock = row.get("stock")
        lead = row.get("lead_time_weeks")
        price_break = row.get("price_break_quantity")
        index = "—"
        if best_price and price and same_currency and row.get("price_verified"):
            # A unit-price index is explicitly normalized to the cheapest quote.
            index = f"{round(best_price / price * 100):d}"
        item = {
            "Selected": "● Selected" if row["supplier"].casefold() == str(selected_supplier).casefold() else "○ Select row",
            "Supplier": row["supplier"] + (
                " · Fresh distributor snapshot" if row.get("is_current")
                else " · Saved, not verified"
            ),
            "Unit price": price_label,
            "Price vs current": delta,
            "Available stock": (
                f"{stock:,}" if row.get("stock_verified") and isinstance(stock, (int, float))
                else f"Unverified · {stock:,}" if isinstance(stock, (int, float))
                else "Not recorded"
            ),
            "Lead time": (
                f"{lead:g} weeks" if row.get("lead_time_verified") and lead is not None
                else f"Unverified · {lead:g} weeks" if lead is not None
                else "Not recorded"
            ),
            "Region": row.get("region") or "Not recorded",
            "Supply risk": row.get("supply_risk") or "Not recorded",
            "Unit price index": index,
            "Price break": f"{price_break:,.0f} units" if price_break is not None else "Not recorded",
            "Retrieved": (row.get("retrieved_at") or "Not recorded")[:10],
            "Product page": "Saved link" if row.get("product_url", "").startswith(("https://", "http://")) else "Not recorded",
        }
        # Retain row identity in the frame; it is hidden in the UI and supports stable selection.
        item["_supplier_key"] = row["supplier"]
        display_rows.append(item)
    return pd.DataFrame(display_rows, columns=columns + ["_supplier_key"])


def supplier_comparison_table_html(
    part: Mapping[str, Any],
    *,
    selected_supplier: str = "",
    view: str = "Key comparison",
    required_quantity: Any = None,
) -> str:
    """Render the saved supplier evidence as the sourcing mockup's styled table."""
    part = apply_sourcing_override(part or {})
    offers = normalize_supplier_offer_records(part)
    if not offers:
        return "<div class='cv-pa-table-empty'>No saved supplier quotes are available for this component.</div>"

    trusted = _trusted_sourcing_values(part)
    current_price = _maybe_n(trusted.get("unit_price"))
    current_currency = _t(trusted.get("currency")).upper()
    current_lead = _maybe_n(trusted.get("lead_time_weeks"))
    required = _maybe_n(required_quantity)
    if required is None:
        required = _maybe_n(_first(part, "quantity", "qty"))

    quote_currencies = {
        _t(row.get("currency")).upper()
        for row in offers
        if _t(row.get("currency"))
    }
    comparison_currency = current_currency or (next(iter(quote_currencies)) if len(quote_currencies) == 1 else "")
    comparable_prices = [
        _maybe_n(row.get("unit_price"))
        for row in offers
        if row.get("price_verified")
        if _maybe_n(row.get("unit_price")) is not None
        and comparison_currency
        and _t(row.get("currency")).upper() == comparison_currency
    ]
    lowest_price = min(comparable_prices) if comparable_prices else None
    landed_costs = normalize_supplier_landed_costs(part.get("supplier_landed_costs"))
    landed_by_currency: dict[str, list[float]] = {}
    for landed in landed_costs.values():
        landed_by_currency.setdefault(landed["currency"], []).append(float(landed["unit_cost"]))
    landed_cost_indexes = {
        currency: min(values)
        for currency, values in landed_by_currency.items()
        if len(values) >= 2 and min(values) > 0
    }
    fastest_lead = min(
        (
            float(row["lead_time_weeks"])
            for row in offers
            if row.get("lead_time_verified") and row.get("lead_time_weeks") is not None
        ),
        default=None,
    )

    headers = [
        "", "Supplier", "Unit price", "Available stock", "Lead time",
        "Region", "Supply risk", "Total cost index",
    ]
    if view == "All evidence":
        headers.extend(["Price break", "Landed unit cost", "Quote updated", "Product link"])

    def money(value: Any, currency: str) -> str:
        return money_label(value, currency)

    def date_label(value: Any) -> str:
        raw = _t(value)
        if not raw:
            return "Not recorded"
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%b %d, %Y")
        except (TypeError, ValueError):
            return raw[:10]

    body_rows = []
    for row in offers:
        supplier = _t(row.get("supplier"), "Supplier")
        is_selected = supplier.casefold() == str(selected_supplier or "").casefold()
        price = _maybe_n(row.get("unit_price"))
        currency = _t(row.get("currency")).upper()
        is_lowest = (
            bool(row.get("price_verified"))
            and
            price is not None
            and lowest_price is not None
            and currency == comparison_currency
            and math.isclose(price, lowest_price, rel_tol=1e-9, abs_tol=1e-12)
        )
        badge = (
            "<span class='cv-pa-quote-badge current'>Fresh distributor snapshot</span>"
            if row.get("is_current")
            else (
                "<span class='cv-pa-quote-badge'>Exact-part API snapshot</span>"
                if row.get("price_verified")
                else "<span class='cv-pa-quote-badge'>Recorded, not verified</span>"
            )
        )
        if is_lowest:
            badge += "<span class='cv-pa-quote-badge best'>Lowest quote</span>"
        quote_date = date_label(row.get("retrieved_at"))
        quote_copy = "Current sourcing record" if row.get("is_current") else f"Quote updated {quote_date}"

        price_delta = ""
        if row.get("price_verified") and current_price is not None and price is not None and current_currency and currency == current_currency and current_price > 0:
            pct = (price / current_price - 1) * 100
            if abs(pct) >= 0.05:
                tone = "good" if pct < 0 else "warn"
                price_delta = f"<span class='cv-pa-table-badge {tone}'>{pct:+.1f}% vs current</span>"
            else:
                price_delta = "<span class='cv-pa-table-badge neutral'>Current price</span>"
        elif is_lowest:
            price_delta = "<span class='cv-pa-table-badge good'>Lowest listed price</span>"

        stock = _maybe_n(row.get("stock"))
        if stock is None:
            stock_value, stock_detail, stock_tone = "Not reported by supplier", "The saved quote has no stock figure", "neutral"
        elif not row.get("stock_verified"):
            stock_text = f"{stock:,.0f}" if stock.is_integer() else f"{stock:,.2f}".rstrip("0").rstrip(".")
            stock_value, stock_detail, stock_tone = f"{stock_text} units", "Recorded value lacks exact-part source verification", "neutral"
        else:
            stock_text = f"{stock:,.0f}" if stock.is_integer() else f"{stock:,.2f}".rstrip("0").rstrip(".")
            if stock <= 0:
                stock_detail, stock_tone = "Confirmed zero in the saved quote", "warn"
            elif required is not None and required > 0 and stock < required:
                stock_detail, stock_tone = f"Short by {required - stock:,.0f} for BOM", "warn"
            elif required is not None and required > 0:
                stock_detail, stock_tone = "Covers BOM quantity", "good"
            else:
                stock_detail, stock_tone = "Stock reported", "good"
            stock_value = f"{stock_text} units"

        lead = _maybe_n(row.get("lead_time_weeks"))
        if lead is None:
            lead_value, lead_detail, lead_tone = "Not recorded", "Confirm with supplier", "neutral"
        elif not row.get("lead_time_verified"):
            lead_value, lead_detail, lead_tone = f"{lead:g} weeks", "Recorded value lacks exact-part source verification", "neutral"
        else:
            lead_value = f"{lead:g} weeks"
            if current_lead is not None and lead < current_lead:
                lead_detail, lead_tone = f"{current_lead - lead:g} weeks faster", "good"
            elif current_lead is not None and lead > current_lead:
                lead_detail, lead_tone = f"{lead - current_lead:g} weeks longer", "warn"
            elif fastest_lead is not None and math.isclose(lead, fastest_lead):
                lead_detail, lead_tone = "Fastest listed", "good"
            else:
                lead_detail, lead_tone = "Supplier quote", "neutral"

        raw_risk = _t(row.get("supply_risk"))
        if raw_risk:
            risk_key = raw_risk.casefold()
            risk_tone = "good" if "low" in risk_key else "warn" if any(x in risk_key for x in ("medium", "moderate")) else "bad" if any(x in risk_key for x in ("high", "critical")) else "neutral"
            risk_detail = "Recorded supplier risk"
        else:
            raw_risk, risk_tone, risk_detail = "Not assessed", "neutral", "No saved risk assessment"

        landed_cost = landed_costs.get(supplier.casefold())
        landed_minimum = landed_cost_indexes.get(landed_cost.get("currency")) if landed_cost else None
        index_value = None
        if landed_cost and landed_minimum is not None and landed_cost["unit_cost"] > 0:
            index_value = min(100, round(landed_minimum / landed_cost["unit_cost"] * 100))
        if index_value is None:
            index_label = "Add landed cost" if not landed_cost else "Need comparable quote"
            index_markup = f"<span class='cv-pa-index-empty'>{index_label}</span>"
        else:
            index_markup = (
                f"<div class='cv-pa-index' title='Based on entered landed unit costs in {html_escape(landed_cost['currency'])}'><strong>{index_value}</strong>"
                f"<span><i style='width:{index_value}%'></i></span></div>"
            )

        select_label = "Selected supplier" if is_selected else "Select supplier using the control above"
        select_class = " is-selected" if is_selected else ""
        selected_value = str(is_selected).lower()
        cells = [
            f"<td class='cv-pa-select-mark'><span class='cv-pa-radio{select_class}' role='radio' aria-checked='{selected_value}' aria-label='{html_escape(select_label)}'></span></td>",
            "<td class='cv-pa-supplier-cell'>"
            f"<strong>{html_escape(supplier)}</strong><div class='cv-pa-quote-badges'>{badge}</div>"
            f"<small>{html_escape(quote_copy)}</small></td>",
            f"<td><strong>{html_escape(money(price, row.get('currency') or currency))}</strong>{price_delta}</td>",
            f"<td><strong>{html_escape(stock_value)}</strong><small class='tone-{stock_tone}'>{html_escape(stock_detail)}</small></td>",
            f"<td><strong>{html_escape(lead_value)}</strong><small class='tone-{lead_tone}'>{html_escape(lead_detail)}</small></td>",
            f"<td>{html_escape(_t(row.get('region'), 'Not recorded'))}</td>",
            f"<td><span class='cv-pa-risk tone-{risk_tone}'><i></i>{html_escape(raw_risk)}</span><small>{html_escape(risk_detail)}</small></td>",
            f"<td>{index_markup}</td>",
        ]
        if view == "All evidence":
            price_break = _maybe_n(row.get("price_break_quantity"))
            price_break_label = f"{price_break:,.0f} units" if price_break is not None else "Not recorded"
            landed_label = money(landed_cost.get("unit_cost"), landed_cost.get("currency")) if landed_cost else "Not recorded"
            link_label = "Link saved" if str(row.get("product_url") or "").startswith(("https://", "http://")) else "Not recorded"
            cells.extend(
                [
                    f"<td>{html_escape(price_break_label)}</td>",
                    f"<td>{html_escape(landed_label)}</td>",
                    f"<td>{html_escape(quote_date)}</td>",
                    f"<td>{html_escape(link_label)}</td>",
                ]
            )
        body_rows.append(
            f"<tr class='{'is-selected' if is_selected else ''}'>{''.join(cells)}</tr>"
        )

    header_html = "".join(f"<th>{html_escape(label)}</th>" for label in headers)
    return (
        "<style id='cv-pa-supplier-table-css'>"
        ".cv-pa-table-shell{overflow:hidden;border:1px solid #dce6f2;border-radius:12px;background:#fff;box-shadow:0 3px 12px rgba(15,23,42,.035)}"
        ".cv-pa-table-scroll{width:100%;overflow-x:auto}.cv-pa-supplier-table{width:100%;min-width:1080px;border-collapse:separate;border-spacing:0;font-size:14px;color:#24364d}"
        ".cv-pa-supplier-table th{padding:15px 14px;text-align:left;white-space:nowrap;background:#f7f9fc;border-bottom:1px solid #dfe7f2;color:#52647b;font-size:12px;font-weight:800;letter-spacing:.04em;text-transform:uppercase}"
        ".cv-pa-supplier-table td{padding:16px 14px;vertical-align:middle;border-bottom:1px solid #e8edf4;background:#fff;line-height:1.4}.cv-pa-supplier-table tbody tr:last-child td{border-bottom:0}"
        ".cv-pa-supplier-table tr.is-selected td{background:#eef5ff;border-top:1px solid #bfdbfe;border-bottom:1px solid #bfdbfe}.cv-pa-supplier-table tr.is-selected td:first-child{border-left:3px solid #2563eb}.cv-pa-supplier-table tr:not(.is-selected):hover td{background:#f8fbff}"
        ".cv-pa-select-mark{width:42px;text-align:center}.cv-pa-radio{position:relative;display:inline-flex;box-sizing:border-box;width:20px;height:20px;align-items:center;justify-content:center;border:1.5px solid #9aa9bd;border-radius:50%;background:#fff;vertical-align:middle}.cv-pa-radio.is-selected{border:2px solid #2878f0}.cv-pa-radio.is-selected:after{content:'';display:block;width:10px;height:10px;border-radius:50%;background:#2878f0}"
        ".cv-pa-supplier-cell{min-width:210px}.cv-pa-supplier-cell strong{display:block;color:#0f172a;font-size:15px;font-weight:850}.cv-pa-supplier-cell small,.cv-pa-supplier-table td small{display:block;margin-top:5px;color:#64748b;font-size:12px;white-space:nowrap}"
        ".cv-pa-quote-badges{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}.cv-pa-quote-badge,.cv-pa-table-badge{display:inline-flex;align-items:center;border-radius:999px;padding:4px 8px;background:#f1f5f9;color:#475569;font-size:11px;font-weight:800;white-space:nowrap}.cv-pa-quote-badge.current{background:#e0e7ff;color:#3730a3}.cv-pa-quote-badge.best,.cv-pa-table-badge.good{background:#dcfce7;color:#15803d}.cv-pa-table-badge.warn{background:#fef3c7;color:#92400e}.cv-pa-table-badge.neutral{background:#f1f5f9;color:#64748b}"
        ".cv-pa-supplier-table td>strong{display:block;color:#0f172a;font-size:14px;font-weight:800;white-space:nowrap}.cv-pa-supplier-table td small.tone-good{color:#15803d}.cv-pa-supplier-table td small.tone-warn{color:#b45309}.cv-pa-supplier-table td small.tone-bad{color:#b91c1c}"
        ".cv-pa-risk{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-weight:750}.cv-pa-risk i{width:8px;height:8px;border-radius:99px;background:#94a3b8}.cv-pa-risk.tone-good i{background:#16a34a}.cv-pa-risk.tone-warn i{background:#f59e0b}.cv-pa-risk.tone-bad i{background:#dc2626}"
        ".cv-pa-index{display:flex;align-items:center;gap:8px;min-width:110px}.cv-pa-index strong{min-width:24px;color:#0f172a}.cv-pa-index>span{height:7px;min-width:65px;flex:1;border-radius:99px;background:#e2e8f0;overflow:hidden}.cv-pa-index i{display:block;height:100%;border-radius:99px;background:#22c55e}.cv-pa-index-empty{display:block;min-width:110px;color:#94a3b8;font-size:12px;line-height:1.35}"
        ".cv-pa-table-empty{padding:24px;border:1px solid #dfe7f2;border-radius:14px;background:#fff;color:#64748b;font-size:15px}"
        "</style><div class='cv-pa-table-shell'><div class='cv-pa-table-scroll'><table class='cv-pa-supplier-table'>"
        f"<thead><tr>{header_html}</tr></thead><tbody>{''.join(body_rows)}</tbody>"
        "</table></div></div>"
    )


def procurement_supplier_insight_context(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    price_comparison: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a minimal AI context from saved supplier and component evidence."""
    part = apply_sourcing_override(part or {})
    recommendation = recommendation or _recommend(dict(part))
    trusted = _trusted_sourcing_values(part)
    offers = normalize_supplier_offer_records(part)
    landed_costs = normalize_supplier_landed_costs(part.get("supplier_landed_costs"))
    annual_demand = _maybe_n(_first(part, "annual_demand", "annual_quantity", "yearly_demand"))
    target_price = _maybe_n(_first(part, "target_unit_price", "target_price"))
    target_currency = _t(_first(part, "target_currency", "target_price_currency", default="")).upper()
    required_by = _t(_first(part, "required_by", "required_date", "need_by_date", "required_at", default=""))
    quote_rows = [
        {
            "supplier": row["supplier"],
            "source_role": "fresh distributor snapshot" if row.get("is_current") else "saved supplier record; freshness or identity not verified",
            "unit_price": row.get("unit_price") if row.get("price_verified") else None,
            "currency": row.get("currency") or None if row.get("price_verified") else None,
            "price_evidence_status": "exact-part timestamped API snapshot" if row.get("price_verified") else "unverified; excluded from comparison",
            "stock": row.get("stock") if row.get("stock_verified") else None,
            "stock_evidence_status": "exact-part timestamped reading" if row.get("stock_verified") else "unverified; excluded from comparison",
            "lead_time_weeks": row.get("lead_time_weeks") if row.get("lead_time_verified") else None,
            "lead_time_evidence_status": "exact-part timestamped reading" if row.get("lead_time_verified") else "unverified; excluded from comparison",
            "region": row.get("region") or None,
            "supply_risk": row.get("supply_risk") or None,
            "retrieved_at": row.get("retrieved_at") or None,
            "landed_unit_cost": landed_costs.get(row["supplier"].casefold(), {}).get("unit_cost"),
            "landed_currency": landed_costs.get(row["supplier"].casefold(), {}).get("currency"),
        }
        for row in offers[:20]
    ]
    gaps = []
    if recommendation.get("Missing Sourcing Data"):
        gaps.extend(
            item.strip()
            for item in str(recommendation["Missing Sourcing Data"]).split(",")
            if item.strip()
        )
    if annual_demand is None:
        gaps.append("annual demand for annual cost analysis")
    if target_price is None:
        gaps.append("target unit price for budget comparison")
    if not required_by:
        gaps.append("required-by date for schedule fit")
    if offers and not any(row.get("supply_risk") for row in offers):
        gaps.append("supplier-level risk evidence")
    if offers and not any(row.get("region") for row in offers):
        gaps.append("supplier region evidence")
    if offers and not any(row.get("retrieved_at") for row in offers):
        gaps.append("quote freshness date")
    landed_quotes = [
        row for row in quote_rows
        if _maybe_n(row.get("landed_unit_cost")) is not None
        and _t(row.get("landed_currency"))
    ]
    comparable_landed_currencies = {
        str(row.get("landed_currency")).upper()
        for row in landed_quotes
        if sum(
            1 for other in landed_quotes
            if str(other.get("landed_currency")).upper() == str(row.get("landed_currency")).upper()
        ) >= 2
    }
    if not comparable_landed_currencies:
        gaps.append("comparable landed unit costs, including freight, tax/duty, and MOQ allocation")

    mpn = _t(_first(part, "mpn", "MPN", "part_number", default="Component"), "Component")
    component = {
        "part_number": mpn,
        "manufacturer": _t(_first(part, "manufacturer", "Manufacturer", default="")) or None,
        "description": _t(_first(part, "description", "Description", "part_description", default="")) or None,
        "category": _t(_first(part, "category", "Category", "component_type", "part_type", default="")) or None,
        "lifecycle_status": recommendation.get("Lifecycle Status"),
        "component_risk_score": _maybe_n(_first(part, "risk_score")),
        "bom_quantity": _maybe_n(_first(part, "quantity", "qty")),
        "current_supplier": trusted.get("primary_supplier"),
        "current_unit_price": trusted.get("unit_price"),
        "current_currency": trusted.get("currency"),
        "current_stock": trusted.get("stock_available"),
        "current_lead_time_weeks": trusted.get("lead_time_weeks"),
        "recorded_authorized_supplier_count": trusted.get("supplier_count"),
        "recommendation": recommendation.get("Recommendation"),
        "recommended_next_step": recommendation.get("Next Step"),
    }
    return {
        "components": [component],
        "sourcing_evidence": {
            "annual_demand": annual_demand,
            "target_unit_price": target_price,
            "target_currency": target_currency or None,
            "required_by": required_by or None,
            "saved_quote_count": len(quote_rows),
            "quotes": quote_rows,
            "price_comparison": dict(price_comparison or {}),
            "missing_evidence": list(dict.fromkeys(gaps)),
        },
    }


def _procurement_evidence_summary(context: Mapping[str, Any]) -> str:
    """Return a transparent no-provider review without inventing supplier facts."""
    evidence = context.get("sourcing_evidence") or {}
    component = (context.get("components") or [{}])[0]
    offers = evidence.get("quotes") or []
    lines = ["### Supplier insights"]
    if offers:
        lines.append(
            f"- {len(offers)} saved supplier quote/source record(s) are available; a quote does not establish authorization or engineering qualification."
        )
        priced = [row for row in offers if row.get("price_evidence_status") == "exact-part timestamped API snapshot" and _maybe_n(row.get("unit_price")) is not None and _t(row.get("currency"))]
        priced_currencies = {str(row.get("currency")).upper() for row in priced}
        if priced and len(priced_currencies) == 1:
            cheapest = min(priced, key=lambda row: _maybe_n(row.get("unit_price")))
            lines.append(
                f"- Lowest comparable saved quote: {cheapest['supplier']} at {money_label(cheapest.get('unit_price'), cheapest.get('currency'))}; quote price alone excludes shipping, tax, MOQ, and qualification cost."
            )
        else:
            lines.append("- Comparable unit pricing is incomplete or spans currencies; no cost winner is calculated.")
        stock_records = [row for row in offers if row.get("stock_evidence_status") == "exact-part timestamped reading" and _maybe_n(row.get("stock")) is not None]
        if stock_records:
            lines.append(f"- Availability is recorded for {len(stock_records)} of {len(offers)} listed supplier record(s); confirm it with the supplier before placing an order.")
        else:
            lines.append("- No saved supplier stock value is available to estimate supply coverage.")
        landed = [
            row for row in offers
            if _maybe_n(row.get("landed_unit_cost")) is not None and _t(row.get("landed_currency"))
        ]
        landed_group_recommendations = []
        for currency in sorted({_t(row.get("landed_currency")).upper() for row in landed}):
            same_currency = [row for row in landed if _t(row.get("landed_currency")).upper() == currency]
            if len(same_currency) >= 2:
                candidate = min(same_currency, key=lambda row: _maybe_n(row.get("landed_unit_cost")))
                landed_group_recommendations.append((currency, candidate))
        if landed_group_recommendations:
            lines.extend(
                f"- Lowest comparable entered landed unit cost in {currency}: {candidate['supplier']} at "
                f"{money_label(candidate.get('landed_unit_cost'), candidate.get('landed_currency'))}; "
                "verify that freight, duty/tax, and MOQ allocation use the same basis."
                for currency, candidate in landed_group_recommendations
            )
        else:
            lines.append(
                "- Total cost is not rankable yet. Enter landed unit costs in the same currency for at least two suppliers; "
                "unit quote prices alone exclude freight, tax/duty, and MOQ allocation."
            )
    else:
        lines.append("- No saved supplier quotes are available to rank or compare.")
    lines.extend(
        [
            "",
            "### Sourcing recommendation",
            f"- {component.get('recommendation') or 'Check a configured source'}: {component.get('recommended_next_step') or 'Confirm current supplier evidence before buying.'}",
            "",
            "### Data needed",
        ]
    )
    gaps = evidence.get("missing_evidence") or []
    if gaps:
        lines.extend(f"- {gap}" for gap in gaps[:6])
    else:
        lines.append("- No tracked data gaps remain; verify the source and freshness before acting.")
    return "\n".join(lines)


def money_label(value: Any, currency: Any) -> str:
    number = _maybe_n(value)
    if number is None:
        return "Not reported by supplier"
    unit = str(currency or "").strip().upper()
    if unit:
        return f"{number:,.4g} {unit}"
    return f"{number:,.4g} (currency not recorded)"


def generate_procurement_supplier_insight(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    price_comparison: Mapping[str, Any] | None = None,
    *,
    ai_client: Any = None,
) -> dict[str, Any]:
    """Ask Cadivor AI to analyze saved sourcing evidence, with a grounded fallback."""
    context = procurement_supplier_insight_context(part, recommendation, price_comparison)
    mpn = (context.get("components") or [{}])[0].get("part_number") or "this component"
    question = (
        f"Prepare a sourcing recommendation for {mpn} using only the component and sourcing_evidence in context. "
        "Return concise sections named Supplier insights, Sourcing recommendation, and Data needed. "
        "Prioritize supply continuity, lifecycle exposure, and comparable total-cost evidence. Use entered landed unit costs for total-cost ranking; if unavailable, explicitly say total cost cannot be ranked and identify the missing cost basis. "
        "Never invent prices, stock, lead times, supplier authorization, lifecycle evidence, or savings. "
        "Separate saved distributor quotes from approved suppliers, flag missing or stale evidence, and state that any alternate requires engineering qualification before approval."
    )
    if ai_client is None:
        from src.services.engineering_ai import EngineeringAI

        ai_client = EngineeringAI()
    configured = getattr(ai_client, "configured", False)
    configured = configured() if callable(configured) else bool(configured)
    if configured:
        response = ai_client.ask(question=question, context=context, history=[])
        return {
            "answer": str(getattr(response, "answer", "") or "").strip(),
            "provider": str(getattr(response, "provider", "openai") or "openai"),
            "model": str(getattr(response, "model", "") or ""),
            "grounded": bool(getattr(response, "grounded", True)),
            "ai_assisted": True,
        }
    return {
        "answer": _procurement_evidence_summary(context),
        "provider": "cadivor-grounded",
        "model": "evidence-summary",
        "grounded": True,
        "ai_assisted": False,
    }


def procurement_insight_fingerprint(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    price_comparison: Mapping[str, Any] | None = None,
) -> str:
    """Return a stable cache key that changes when sourcing evidence changes."""
    payload = procurement_supplier_insight_context(part, recommendation, price_comparison)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    import hashlib

    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def supplier_offer_override(part: Mapping[str, Any], supplier: str) -> dict[str, Any]:
    """Merge the selected recorded quote into a sourcing override without clearing unknowns."""
    part = dict(part or {})
    existing = _parse_override(part.get("sourcing_override"))
    selected = next(
        (row for row in normalize_supplier_offer_records(part) if row["supplier"].casefold() == str(supplier or "").casefold()),
        None,
    )
    if selected is None:
        raise ValueError("Choose a saved supplier offer before applying it.")

    # A partial manual override must not make unrelated legacy defaults appear
    # verified simply because one quote is being applied.
    values = _trusted_sourcing_values(part)
    # Planning context belongs to the component, not to the currently selected
    # distributor. Preserve it when a user applies a different saved quote.
    values.update(
        {
            field: existing[field]
            for field in PROCUREMENT_CONTEXT_OVERRIDE_FIELDS
            if field in existing
        }
    )
    current_supplier = _t(values.get("primary_supplier"))
    if current_supplier.casefold() != selected["supplier"].casefold():
        # Price, stock, and lead time belong to the selected source. Do not
        # carry another supplier's numbers across when the quote omits them.
        for field in ("unit_price", "currency", "stock_available", "lead_time_weeks"):
            values[field] = None
    existing = values
    updates = {"primary_supplier": selected["supplier"]}
    if selected.get("unit_price") is not None and selected.get("currency"):
        updates.update(unit_price=selected["unit_price"], currency=selected["currency"])
    if selected.get("stock") is not None:
        updates["stock_available"] = selected["stock"]
    if selected.get("lead_time_weeks") is not None:
        updates["lead_time_weeks"] = selected["lead_time_weeks"]
    existing.update(updates)
    return existing


def procurement_recommendation_html(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    price_comparison: Mapping[str, Any] | None = None,
) -> str:
    """Render a recommendation and three evidence callouts from recorded values."""
    part = apply_sourcing_override(part or {})
    recommendation = recommendation or _recommend(dict(part))
    price_comparison = price_comparison or {}
    offers = normalize_supplier_offer_records(part)
    coverage_value, coverage_detail, _offer_row_summary = _supplier_coverage_copy(
        recommendation.get("Supplier Sources"), offers
    )

    savings = price_comparison.get("savings_per_unit")
    if savings is not None:
        quote_currency = str(price_comparison.get("currency") or "").strip()
        price_value = (
            f"{savings:,.4g} {quote_currency} / unit"
            if quote_currency
            else f"{savings:,.4g} (currency not recorded)"
        )
        price_detail = f"Lower quote from {price_comparison.get('lower_distributor') or 'saved offers'}"
    else:
        price_value = "No comparable quotes"
        price_detail = "Same currency and applicable price breaks are required"

    lead = _maybe_n(recommendation.get("Lead Time (Weeks)"))
    lead_value = f"{lead:g} weeks" if lead is not None else "Not recorded"
    lead_detail = "Current field evidence" if lead is not None else "Confirm lead time with your source"
    callouts = (
        ("Supplier coverage", coverage_value, coverage_detail, "shield"),
        ("Price comparison", price_value, price_detail, "chart"),
        ("Lead-time evidence", lead_value, lead_detail, "clock"),
    )
    action = _t(recommendation.get("Recommendation"), "Check a configured source")
    action_title = {
        "Add a second source": "Add a second source to improve supply coverage",
        "Qualify a replacement": "Qualify a replacement for lifecycle continuity",
        "Resolve supply gap": "Review the recorded supply gap",
        "Buy now": "Secure the units needed for the next build",
        "Order earlier": "Move procurement ahead of the long lead time",
        "Monitor closely": "Monitor supply before the next build",
        "Check a configured source": "Confirm exact-part sourcing evidence",
        "Complete sourcing data": "Confirm exact-part sourcing evidence",
        "No immediate action": "Continue routine supplier monitoring",
    }.get(action, action)
    next_step = _t(recommendation.get("Next Step"), "Confirm current sourcing evidence before ordering.")
    return (
        "<style>"
        ".cv-pa-recommendation-v2{display:grid;grid-template-columns:minmax(0,1fr) minmax(360px,.45fr);gap:30px;align-items:center;padding:32px 34px;margin:0 0 20px;border:1px solid #dbeafe;border-radius:14px;background:linear-gradient(115deg,#eff6ff 0%,#f8fbff 100%)}"
        ".cv-pa-reco-main{display:grid;grid-template-columns:72px minmax(0,1fr);gap:22px;align-items:start}.cv-pa-reco-star{width:72px;height:72px;display:flex;align-items:center;justify-content:center;border-radius:50%;background:#dbeafe;color:#2563eb;font-size:36px}.cv-pa-reco-eyebrow{font-size:12px;color:#2563eb;letter-spacing:.11em;font-weight:850;margin:0 0 9px}.cv-pa-reco-main h2{font-size:30px;line-height:1.2;letter-spacing:-.02em;margin:0 0 12px;color:#102341;font-weight:800}.cv-pa-reco-main p{font-size:17px;line-height:1.55;color:#475569;margin:0;max-width:820px}"
        ".cv-pa-reco-callouts{display:grid;gap:17px;padding-left:26px;border-left:1px solid #cfe0f7}.cv-pa-reco-callout{display:grid;grid-template-columns:34px 1fr;gap:12px;align-items:center;min-width:0}.cv-pa-reco-icon{display:grid;place-items:center;width:30px;height:30px;color:#2563eb}.cv-pa-reco-icon svg{display:block;width:26px;height:26px}.cv-pa-reco-callout strong{display:block;color:#172b4d;font-size:16px;font-weight:780;line-height:1.25}.cv-pa-reco-callout small{display:block;color:#64748b;font-size:13px;line-height:1.4;margin-top:4px}.cv-pa-reco-callout small b{color:#475569;font-weight:750}"
        "@media(max-width:850px){.cv-pa-recommendation-v2{grid-template-columns:1fr}.cv-pa-reco-callouts{grid-template-columns:repeat(3,minmax(0,1fr));padding:16px 0 0;border-left:0;border-top:1px solid #cfe0f7}}"
        "@media(max-width:600px){.cv-pa-recommendation-v2{padding:18px}.cv-pa-reco-main{grid-template-columns:50px 1fr;gap:12px}.cv-pa-reco-star{width:50px;height:50px;font-size:24px}.cv-pa-reco-main h2{font-size:22px}.cv-pa-reco-main p{font-size:15px}.cv-pa-reco-callouts{grid-template-columns:1fr;padding-left:0}.cv-pa-reco-callout strong{font-size:14px}.cv-pa-reco-callout small{font-size:12px}}"
        "</style>"
        "<div class='cv-pa-recommendation-v2'><div class='cv-pa-reco-main'>"
        f"<div class='cv-pa-reco-star'>{_procurement_icon_svg('star', 34)}</div><div>"
        f"<div class='cv-pa-reco-eyebrow'>RECOMMENDATION</div><h2>{html_escape(action_title)}</h2>"
        f"<p>{html_escape(next_step)}</p></div></div><div class='cv-pa-reco-callouts'>"
        + "".join(
            f"<div class='cv-pa-reco-callout'><span class='cv-pa-reco-icon'>{_procurement_icon_svg(icon, 24)}</span>"
            f"<div><strong>{html_escape(label)}</strong><small><b>{html_escape(value)}</b> · {html_escape(detail)}</small></div></div>"
            for label, value, detail, icon in callouts
        )
        + "</div></div>"
    )


def procurement_summary_cards_html(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    price_comparison: Mapping[str, Any] | None = None,
) -> str:
    """Render four mockup-style cards, showing unavailable evidence as unknown."""
    part = apply_sourcing_override(part or {})
    recommendation = recommendation or _recommend(dict(part))
    price_comparison = price_comparison or {}
    offers = normalize_supplier_offer_records(part)
    coverage_value, coverage_detail, _offer_row_summary = _supplier_coverage_copy(
        recommendation.get("Supplier Sources"), offers
    )

    annual_demand = _maybe_n(_first(part, "annual_demand", "annual_quantity", "yearly_demand"))
    annual_comparison = {}
    if annual_demand is not None:
        from src.saved_bom_cost import distributor_comparison

        annual_comparison = distributor_comparison(
            part.get("supplier_offers"),
            mpn=_t(_first(part, "mpn", "MPN", "part_number", default="")),
            bom_quantity=annual_demand,
        )
    landed_costs = normalize_supplier_landed_costs(part.get("supplier_landed_costs"))
    trusted = _trusted_sourcing_values(part)
    current_supplier = _t(trusted.get("primary_supplier"))
    current_landed = landed_costs.get(current_supplier.casefold()) if current_supplier else None
    alternate_landed = [
        landed_costs[row["supplier"].casefold()]
        for row in offers
        if row["supplier"].casefold() != current_supplier.casefold()
        and row["supplier"].casefold() in landed_costs
        and current_landed
        and landed_costs[row["supplier"].casefold()]["currency"] == current_landed["currency"]
    ]
    best_alternate_landed = min(
        alternate_landed,
        key=lambda row: row["unit_cost"],
        default=None,
    )
    if annual_demand is not None and current_landed and best_alternate_landed:
        landed_savings = (current_landed["unit_cost"] - best_alternate_landed["unit_cost"]) * annual_demand
        if landed_savings > 0:
            annual_savings_value = f"{landed_savings:,.2f} {current_landed['currency']}"
            annual_savings_detail = f"Entered landed costs vs current source at {annual_demand:,.0f} units/year"
        else:
            annual_savings_value = "No savings identified"
            annual_savings_detail = "Comparable entered landed cost is not below the current source"
    else:
        savings = annual_comparison.get("savings_per_unit")
        if annual_demand is not None and savings is not None:
            annual_savings_value = f"{savings * annual_demand:,.2f} {annual_comparison.get('currency') or ''}".strip()
            annual_savings_detail = (
                f"Unit-price estimate at {annual_demand:,.0f} units/year; excludes freight, tax/duty, and MOQ"
            )
        else:
            annual_savings_value = "Calculation unavailable"
            annual_savings_detail = "Annual demand and comparable same-currency supplier quotes are required"

    risk = _t(_first(part, "blended_supply_risk", "supply_risk", default=""))
    risk_value = risk if risk else "Not assessed"
    risk_detail = "Recorded supply-risk assessment" if risk else "No blended supplier-risk evidence"
    action = _t(recommendation.get("Recommendation"), "Check a configured source")
    cards = (
        ("Sourcing coverage", coverage_value, coverage_detail, "coverage", "layers"),
        ("Estimated annual savings", annual_savings_value, annual_savings_detail, "cost", "calculator"),
        ("Supply risk (blended)", risk_value, risk_detail, "risk", "shield"),
        ("Recommendation", action, _t(recommendation.get("Next Step"), "Review saved sourcing data"), "action", "check"),
    )
    return (
        "<style>"
        ".cv-pa-metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:0 0 20px}.cv-pa-metric{position:relative;box-sizing:border-box;min-width:0;min-height:148px;padding:22px 76px 20px 22px;border:1px solid #e2e8f0;border-radius:12px;background:#fff;box-shadow:0 2px 8px rgba(15,23,42,.025)}.cv-pa-metric--action{background:#f0fdf6;border-color:#d1fae5}.cv-pa-metric-icon{position:absolute;top:18px;right:18px;display:grid;place-items:center;width:48px;height:48px;border-radius:50%;background:#eaf2ff;color:#2563eb}.cv-pa-metric-icon svg{display:block;width:23px;height:23px}.cv-pa-metric--action .cv-pa-metric-icon{background:#dcfce7;color:#16a34a}.cv-pa-metric-label{font-size:15px;color:#64748b;font-weight:700;margin:0 0 12px}.cv-pa-metric-value{font-size:27px;color:#0f172a;font-weight:800;line-height:1.2;overflow-wrap:anywhere}.cv-pa-metric--action .cv-pa-metric-value{font-size:21px;color:#166534}.cv-pa-metric-detail{font-size:13px;color:#64748b;line-height:1.45;margin-top:8px}"
        "@media(max-width:900px){.cv-pa-metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:520px){.cv-pa-metric-grid{grid-template-columns:1fr}.cv-pa-metric{min-height:0}}"
        "</style><div class='cv-pa-metric-grid'>"
        + "".join(
            f"<div class='cv-pa-metric cv-pa-metric--{tone}'><span class='cv-pa-metric-icon'>{_procurement_icon_svg(icon, 24)}</span>"
            f"<div class='cv-pa-metric-label'>{html_escape(label)}</div><div class='cv-pa-metric-value'>{html_escape(value)}</div>"
            f"<div class='cv-pa-metric-detail'>{html_escape(detail)}</div></div>"
            for label, value, detail, tone, icon in cards
        )
        + "</div>"
    )


def procurement_workspace_panels_html(
    part: Mapping[str, Any],
    recommendation: Mapping[str, Any] | None,
    analysis: Mapping[str, Any] | None = None,
    price_comparison: Mapping[str, Any] | None = None,
) -> str:
    """Return the mockup's selected-part, recommendation, and KPI panels together.

    Keeping these related blocks in one Streamlit HTML host prevents a page
    rerun from leaving the selector and supplier table mounted while dropping
    the intervening custom-markup elements.
    """
    import re

    fragments = (
        procurement_part_summary_html(part, recommendation, analysis),
        procurement_recommendation_html(part, recommendation, price_comparison),
        procurement_summary_cards_html(part, recommendation, price_comparison),
    )
    styles: list[str] = []
    body: list[str] = []
    style_pattern = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
    for fragment in fragments:
        styles.extend(style_pattern.findall(fragment))
        body.append(style_pattern.sub("", fragment))
    return "<style>" + "\n".join(styles) + "</style>" + "".join(body)


def procurement_details_display_frame(recommendation_df: pd.DataFrame) -> pd.DataFrame:
    """Prepare the all-components table without mixing text into numeric Arrow columns."""
    frame = recommendation_df.copy()
    integer_columns = ("Available Stock", "Required Quantity", "Supplier Sources", "Priority Score")
    decimal_columns = ("Unit Price", "Lead Time (Weeks)")
    for column in integer_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Int64")
    for column in decimal_columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Float64")
    numeric = set(integer_columns + decimal_columns)
    for column in frame.columns:
        if column in numeric:
            continue
        values = frame[column].astype("object")
        frame[column] = values.where(pd.notna(values), "Not recorded").astype("string")
    return frame


def html_escape(value: Any) -> str:
    import html

    return html.escape(str(value or ""))


def sourcing_editor_values(part: Mapping[str, Any]) -> Dict[str, Any]:
    """Return only evidence Cadivor currently considers recorded for the editor."""
    row = apply_sourcing_override(part or {})
    normalized = _recommend(row)
    manual_fields = set(row.get("_sourcing_override_fields") or ())
    trusted = _trusted_sourcing_values(row)
    sourcing_override = _parse_override(row.get("sourcing_override"))
    supplier = _t(
        sourcing_override.get("primary_supplier")
        if "primary_supplier" in manual_fields
        else trusted.get("primary_supplier")
    )
    return {
        "description": _t(_first(row, "description", "Description", "part_description", "product_description")),
        "category": _t(_first(row, "category", "Category", "component_category", "device_type", "component_type", "part_type", "architecture")),
        "annual_demand": _maybe_n(_first(row, "annual_demand", "annual_quantity", "yearly_demand")),
        "target_unit_price": _maybe_n(_first(row, "target_unit_price", "target_price")),
        "target_currency": _t(_first(row, "target_currency", "target_price_currency", default="")).upper(),
        "required_by": _t(_first(row, "required_by", "required_date", "need_by_date", "required_at", default="")),
        "supplier_landed_costs": normalize_supplier_landed_costs(row.get("supplier_landed_costs")),
        "primary_supplier": supplier,
        "unit_price": normalized.get("Unit Price"),
        "currency": _part_currency(row),
        "stock_available": normalized.get("Available Stock"),
        "supplier_count": normalized.get("Supplier Sources"),
        "lead_time_weeks": normalized.get("Lead Time (Weeks)"),
        "lifecycle_status": "" if str(normalized.get("Lifecycle Status") or "").casefold() in {"unknown", "not recorded"} else normalized.get("Lifecycle Status"),
    }

def _first(row, *keys, default=None):
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip().casefold() not in {"", "nan", "none", "null"}:
            return value
    return default

def _recommend(row: Dict[str, Any]) -> Dict[str, Any]:
    row = apply_sourcing_override(row)
    part = _t(_first(row, "mpn", "MPN", "part_number", default="Component"), "Component")
    manufacturer = _t(_first(row, "manufacturer", "Manufacturer", default="Unknown"), "Unknown")
    trusted = _trusted_sourcing_values(row)
    qty_value = _maybe_n(
        _first(row, "effective_quantity", "Effective Quantity", "quantity", "Quantity", "qty")
    )
    qty = int(qty_value) if qty_value is not None and qty_value > 0 else None
    stock = _maybe_n(trusted.get("stock_available"))
    suppliers_value = _maybe_n(trusted.get("supplier_count"))
    lead = _maybe_n(trusted.get("lead_time_weeks"))
    lifecycle = _t(trusted.get("lifecycle_status"), "Unknown")
    # A saved score is historical display data, not current evidence. Recompute
    # from the shared evidence contract so stale/unverified rows cannot seed
    # current procurement priority.
    from src.risk_engine import calculate_risk

    risk_assessment = calculate_risk(row)
    risk_value = _maybe_n(risk_assessment.get("risk_score"))
    score = int(risk_value or 0)
    price_value = _maybe_n(trusted.get("unit_price"))
    if price_value is not None and price_value <= 0:
        price_value = None
    if stock is not None and stock < 0:
        stock = None
    if suppliers_value is not None and suppliers_value < 0:
        suppliers_value = None
    if lead is not None and lead < 0:
        lead = None
    suppliers = int(suppliers_value) if suppliers_value is not None else None
    if qty is None:
        qty = None
    lower = lifecycle.lower()

    if any(x in lower for x in ("obsolete", "eol", "end of life")):
        recommendation = "Qualify a replacement"
        next_step = "Avoid a long-term purchase and secure only bridge inventory."
    elif stock is not None and stock <= 0:
        recommendation = "Resolve supply gap"
        next_step = "Check current stock with a distributor your team approves, or assess a substitute before the next build."
    elif stock is not None and qty is not None and stock < qty:
        recommendation = "Buy now"
        next_step = f"Secure at least {qty:,} units for the next scheduled build."
    elif suppliers is not None and suppliers <= 1:
        recommendation = "Add a second source"
        next_step = "Review another distributor or compatible alternate for qualification."
    elif lead is not None and lead >= 16:
        recommendation = "Order earlier"
        next_step = "Move the purchase date forward or establish safety stock."
    elif stock is not None and qty is not None and stock < max(100, qty * 3):
        recommendation = "Monitor closely"
        next_step = "Review stock weekly and prepare a sourcing fallback."
    elif stock is None or suppliers is None or lead is None:
        recommendation = "Check a configured source"
        next_step = "Confirm exact-part identity, current stock, lead time, and supplier coverage before a buy decision."
    else:
        recommendation = "No immediate action"
        next_step = "Continue routine stock, price, and lifecycle monitoring."

    missing = []
    if stock is None:
        missing.append("available stock")
    if suppliers is None:
        missing.append("supplier coverage")
    if lead is None:
        missing.append("lead time")
    if price_value is None:
        missing.append("unit price")
    evidence_known = 4 - len(missing)
    evidence_status = "Complete" if not missing else ("Partial" if evidence_known else "Incomplete")

    return {
        "Part Number": part,
        "Image URL": normalize_supplier_image_url(
            _first(row, "image_url", "Image URL", "photo_url")
        ),
        "Manufacturer": manufacturer,
        "Recommendation": recommendation,
        "Next Step": next_step,
        "Priority Score": score,
        "Priority Basis": (
            "Recorded obsolete/EOL lifecycle safety floor; provenance needs verification"
            if risk_value is not None
            and risk_assessment.get("evidence_count", 0) == 0
            and "Obsolete or end-of-life lifecycle imposes a High risk floor"
            in (risk_assessment.get("risk_reasons") or [])
            else "Current evidence-backed risk factors"
            if risk_value is not None
            else "Not assessed: no qualifying current supplier field evidence"
        ),
        "Available Stock": int(stock) if stock is not None else None,
        "Required Quantity": qty,
        "Supplier Sources": suppliers,
        "Unit Price": price_value,
        "Currency": trusted.get("currency") or None,
        "Lead Time (Weeks)": lead,
        "Lifecycle Status": lifecycle,
        "Evidence Status": evidence_status,
        "Missing Sourcing Data": ", ".join(missing),
        "description": _t(_first(row, "description", "Description", "part_description", "product_description", default="")),
        "category": _t(_first(row, "category", "Category", "component_category", "device_type", "component_type", "part_type", "architecture", default="")),
        "Last Updated": _updated_at(row),
    }

def build_procurement_advisor(*, analyses: Iterable[Dict[str, Any]], parts: Iterable[Dict[str, Any]], alerts=None):
    rows = [_recommend(row) for row in list(parts or []) if isinstance(row, dict)]
    # Consolidate duplicate MPNs so purchasing sees one decision per component.
    consolidated = {}
    for row in rows:
        key = row["Part Number"].upper()
        existing = consolidated.get(key)
        if existing is None or row["Priority Score"] > existing["Priority Score"]:
            consolidated[key] = row
        else:
            existing["Required Quantity"] = sum(
                value for value in (existing.get("Required Quantity"), row.get("Required Quantity"))
                if isinstance(value, (int, float))
            ) or None
    rows = sorted(consolidated.values(), key=lambda x: -x["Priority Score"])
    df = pd.DataFrame(rows)
    urgent = [
        r for r in rows
        if r["Priority Score"] >= 75 and r["Recommendation"] != "Check a configured source"
    ]
    monitor = [r for r in rows if r["Recommendation"] == "Monitor closely"]
    second_source = [r for r in rows if r["Recommendation"] == "Add a second source"]
    replace = [r for r in rows if r["Recommendation"] == "Qualify a replacement"]
    needs_source = sum(1 for r in rows if r["Recommendation"] == "Check a configured source")
    return {
        "recommendations": rows,
        "recommendation_df": df,
        "urgent_count": len(urgent),
        "monitor_count": len(monitor),
        "second_source_count": len(second_source),
        "replace_count": len(replace),
        "summary": (
            f"{len(urgent)} component(s) have evidence-backed purchasing actions, "
            f"{len(second_source)} need another source, and {len(monitor)} should be monitored."
            + (
                f" {needs_source} need a source check before Cadivor can prioritize a purchase."
                if needs_source
                else ""
            )
            if rows else "No purchasing intelligence is available yet."
        ),
    }
