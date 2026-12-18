"""Role-based report builder exports for saved BOM analyses."""
from __future__ import annotations

import csv
import re
import unicodedata
from datetime import datetime, timezone
from io import BytesIO, StringIO
from typing import Any
from xml.sax.saxutils import escape

from apps.api.decision_risk import risk_level_key
from apps.api.report_exports import (
    ASSEMBLY_COLUMNS,
    COMPONENT_COLUMNS,
    _assembly_rows,
    _component_rows,
    _executive_summary,
    _metadata,
    _recalculated_health,
    _safe_spreadsheet_value,
    _text,
    _verified_supplier_offer_rows,
    safe_download_stem,
)


TEMPLATES = {"executive", "engineering", "procurement", "compliance", "full"}
SCOPES = {"single", "compare", "rollup"}
FILTER_DEFAULTS = {
    "high_eol": True,
    "medium_long_lead": True,
    "low_active": False,
    "needs_verification": True,
}

CORE_COLUMNS = (
    "MPN",
    "Manufacturer",
    "Quantity",
    "Lifecycle",
    "Risk Level",
    "Lead Time Weeks",
    "Best Price",
    "Currency",
    "Total Stock",
    "Datasheet URL",
)
CORE_SOURCE_COLUMNS = {"Effective Quantity", "Unit Price", "Stock"}
METADATA_COLUMNS = (
    "Evidence Class",
    "Evidence Source",
    "Manufacturer Identity Status",
    "Identity Source",
    "Identity Retrieved At",
    "Lifecycle Evidence Status",
    "Lifecycle Source",
    "Lifecycle Retrieved At",
    "Stock Evidence Status",
    "Stock Source",
    "Stock Retrieved At",
    "Price Evidence Status",
    "Price Source",
    "Price Retrieved At",
    "Lead Time Source",
    "Lead Time Retrieved At",
    "RoHS Evidence Source",
    "RoHS Source URL",
    "RoHS Retrieved At",
    "REACH Evidence Source",
    "REACH Source URL",
    "REACH Retrieved At",
    "PFAS Evidence Source",
    "PFAS Source URL",
    "PFAS Retrieved At",
    "Conflict Minerals Evidence Source",
    "Conflict Minerals Source URL",
    "Conflict Minerals Retrieved At",
    "Supplier Product URL",
)
OPTIONAL_COLUMNS = tuple(
    column for column in COMPONENT_COLUMNS
    if column not in CORE_COLUMNS
    and column not in CORE_SOURCE_COLUMNS
    and column not in METADATA_COLUMNS
)
DEFAULT_COLUMNS = {
    "executive": (),
    "engineering": (
        "Description", "Risk Score", "Risk Reasons", "Last Time Buy Date",
        "End of Life Date", "Estimated EOL Years", "PCN Number", "PCN Date",
        "PCN Status", "PCN Source URL", "Alternative Part Numbers",
    ),
    "procurement": (
        "Description", "Risk Score", "Risk Reasons", "Supplier Sources Checked",
        "Supplier Coverage", "Stock Aggregation", "Stock Evidence", "Price Break Quantity",
        "Price Quantity Applicability", "Supplier Offers",
    ),
    "compliance": (
        "Description", "RoHS Status", "RoHS Evidence Details", "REACH Status",
        "REACH Evidence Details", "PFAS Status", "PFAS Evidence Details",
        "Conflict Minerals Status", "Conflict Minerals Evidence Details",
    ),
    "full": tuple(
        column for column in COMPONENT_COLUMNS
        if column not in CORE_COLUMNS
        and column not in CORE_SOURCE_COLUMNS
        and column not in METADATA_COLUMNS
    ),
}

TEMPLATE_FORMATS = {
    "executive": ("pdf",),
    "engineering": ("pdf", "xlsx"),
    "procurement": ("pdf", "xlsx"),
    "compliance": ("pdf", "csv"),
    "full": ("csv", "xlsx"),
}
TEMPLATE_TITLE_LABELS = {
    "executive": "Executive / Management Summary",
    "engineering": "Engineering View",
    "procurement": "Procurement / Sourcing View",
    "compliance": "Compliance Audit",
    "full": "Full Raw Data",
}


def _sanitize_report_title(value: Any) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    return " ".join(text.split())[:180].strip()


def _default_report_title(report: dict[str, Any], template: str) -> str:
    if report.get("display_name"):
        return _sanitize_report_title(report["display_name"])
    metadata = _metadata(report)
    label = TEMPLATE_TITLE_LABELS.get(template, template.title())
    project = str(metadata.get("Project") or "").strip() or "Engineering workspace"
    bom = str(metadata.get("BOM") or "").strip() or "Saved BOM"

    def title_key(value: str) -> str:
        normalized = "".join(
            char
            for char in unicodedata.normalize("NFKD", value).casefold()
            if not unicodedata.combining(char)
        )
        return " ".join(re.sub(r"[\W_]+", " ", normalized).split())

    project_key = title_key(project)
    bom_key = title_key(bom)
    project_includes_bom = project_key == bom_key or project_key.endswith(f" {bom_key}")
    subject = project if project_includes_bom else f"{project} — {bom}"
    return _sanitize_report_title(f"{subject} ({label})")


def normalize_guided_report_options(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    template = str(raw.get("template") or "engineering").strip().casefold()
    scope = str(raw.get("scope") or "single").strip().casefold()
    output = str(raw.get("format") or "pdf").strip().casefold()
    if template not in TEMPLATES:
        raise ValueError("Choose a supported stakeholder template.")
    if scope not in SCOPES:
        raise ValueError("Choose a supported BOM scope.")
    if output not in TEMPLATE_FORMATS[template]:
        choices = ", ".join(TEMPLATE_FORMATS[template]).upper()
        raise ValueError(f"The {template} template supports {choices} output.")
    if scope != "single" and output == "csv":
        raise ValueError("Revision comparisons and assembly roll-ups need PDF or Excel output.")
    supplied_filters = raw.get("filters") if isinstance(raw.get("filters"), dict) else {}
    filters = {
        name: supplied_filters.get(name, default)
        if isinstance(supplied_filters.get(name, default), bool)
        else default
        for name, default in FILTER_DEFAULTS.items()
    }
    supplied_columns = raw.get("columns")
    columns = DEFAULT_COLUMNS[template]
    if isinstance(supplied_columns, list):
        allowed = set(OPTIONAL_COLUMNS)
        columns = tuple(dict.fromkeys(
            str(column) for column in supplied_columns if str(column) in allowed
        ))
    return {"template": template, "scope": scope, "format": output, "filters": filters, "columns": columns}


def _lead_weeks(row: dict[str, Any]) -> float | None:
    value = str(row.get("Lead Time Weeks") or "").strip()
    match = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _is_verification_needed(row: dict[str, Any]) -> bool:
    risk = str(row.get("Risk Level") or "").casefold()
    if any(token in risk for token in ("verification", "unassessed", "unknown", "not assessed")):
        return True
    status_fields = (
        "Manufacturer Identity Status", "Lifecycle Evidence Status",
        "Stock Evidence Status", "Price Evidence Status",
    )
    uncertain = ("missing", "unverified", "not verified", "reported-unverified", "unresolved", "unknown")
    return any(
        any(token in str(row.get(field) or "").casefold() for token in uncertain)
        for field in status_fields
    )


def _is_eol_lifecycle(value: Any) -> bool:
    lifecycle = str(value or "").casefold().replace("-", " ").replace("_", " ")
    return any(
        term in lifecycle
        for term in ("eol", "end of life", "obsolete", "nrnd", "discontinued", "not recommended")
    )


def _matches_filters(row: dict[str, Any], filters: dict[str, bool]) -> bool:
    level = risk_level_key(row.get("Risk Level"))
    lifecycle = str(row.get("Lifecycle") or "").strip().casefold()
    high_or_eol = level in {"high", "critical"} or _is_eol_lifecycle(lifecycle)
    medium_or_long = level == "medium" or (_lead_weeks(row) is not None and _lead_weeks(row) > 12)
    low_active = level == "low" and lifecycle == "active"
    return (
        (filters["high_eol"] and high_or_eol)
        or (filters["medium_long_lead"] and medium_or_long)
        or (filters["low_active"] and low_active)
        or (filters["needs_verification"] and _is_verification_needed(row))
    )


def _filtered_rows(report: dict[str, Any], options: dict[str, Any]) -> list[dict[str, Any]]:
    rows = _component_rows(report)
    return [row for row in rows if _matches_filters(row, options["filters"])]


def _action_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row for row in rows
        if risk_level_key(row.get("Risk Level")) in {"high", "critical", "medium"}
        or _is_verification_needed(row)
    ]


def _leaf_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row for row in rows
        if str(row.get("Line Type") or "").casefold() not in {"assembly", "subassembly"}
    ]


def _mpn_key(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _as_number(value: Any) -> float | None:
    try:
        match = re.search(r"-?\d+(?:\.\d+)?", str(value or "").replace(",", ""))
        return float(match.group(0)) if match else None
    except (TypeError, ValueError):
        return None


def _estimated_cost(rows: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for row in rows:
        if str(row.get("Price Evidence Status") or "").casefold() != "live-authorized-supplier":
            continue
        if str(row.get("Price Quantity Applicability") or "").casefold() != "applies":
            continue
        price = _as_number(row.get("Unit Price"))
        quantity = _as_number(row.get("Effective Quantity"))
        currency = str(row.get("Currency") or "").strip().upper()
        if price is None or quantity is None or not currency:
            continue
        totals[currency] = totals.get(currency, 0.0) + price * quantity
    return totals


def _cost_summary(rows: list[dict[str, Any]], totals: dict[str, float]) -> str:
    priced = sum(
        1 for row in rows
        if str(row.get("Price Evidence Status") or "").casefold() == "live-authorized-supplier"
        and str(row.get("Price Quantity Applicability") or "").casefold() == "applies"
        and _as_number(row.get("Unit Price")) is not None
        and _as_number(row.get("Effective Quantity")) is not None
        and str(row.get("Currency") or "").strip()
    )
    amount = "; ".join(f"{currency} {value:,.2f}" for currency, value in sorted(totals.items()))
    amount = amount or "Insufficient verified price data"
    return f"{amount} · {priced} of {len(rows)} parts priced"


def _risk_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"high": 0, "medium": 0, "low": 0, "unassessed": 0}
    for row in rows:
        level = risk_level_key(row.get("Risk Level"))
        if level in {"high", "critical"}:
            counts["high"] += 1
        elif level == "medium":
            counts["medium"] += 1
        elif level in {"low", "healthy"}:
            counts["low"] += 1
        else:
            counts["unassessed"] += 1
    return counts


def _generated_at() -> str:
    return datetime.now(timezone.utc).strftime("%b %d, %Y %H:%M UTC")


def _filter_summary(filters: dict[str, bool]) -> str:
    labels = (
        ("high_eol", "High risk or EOL / NRND / obsolete"),
        ("medium_long_lead", "Medium risk or lead time over 12 weeks"),
        ("low_active", "Low risk and active"),
        ("needs_verification", "Parts needing verification"),
    )
    selected = [label for key, label in labels if filters.get(key)]
    return "; ".join(selected) if selected else "All component records"


def _human_timestamp(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "Not recorded"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    except ValueError:
        return raw


_NOT_RETRIEVED_VALUES = {
    "", "—", "–", "-", "--", "n/a", "nan", "none", "null", "not available", "not recorded",
    "not retrieved", "-- not retrieved", "— not retrieved", "– not retrieved",
}


def _not_retrieved(value: Any) -> bool:
    text = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    return text in _NOT_RETRIEVED_VALUES


_COMPLIANCE_FIELDS = (
    ("RoHS", "RoHS Status", "RoHS Evidence Source", "RoHS Source URL", "RoHS Evidence Details"),
    ("REACH", "REACH Status", "REACH Evidence Source", "REACH Source URL", "REACH Evidence Details"),
    ("PFAS", "PFAS Status", "PFAS Evidence Source", "PFAS Source URL", "PFAS Evidence Details"),
    ("Conflict Minerals", "Conflict Minerals Status", "Conflict Minerals Evidence Source", "Conflict Minerals Source URL", "Conflict Minerals Evidence Details"),
)


def _inactive_report_feeds(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return []
    inactive = []
    if all(
        all(_not_retrieved(row.get(field)) for field in ("PCN Number", "PCN Date", "PCN Status", "PCN Source URL"))
        for row in rows
    ):
        inactive.append("PCN")
    for standard, status_field, *_ in _COMPLIANCE_FIELDS:
        if all(_not_retrieved(row.get(status_field)) for row in rows):
            inactive.append(standard)
    return inactive


def _report_feed_note(rows: list[dict[str, Any]]) -> str:
    inactive = _inactive_report_feeds(rows)
    return f"Not retrieved in this run: {', '.join(inactive)}" if inactive else ""


def _field_value(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = record.get(key)
        if value is not None and not _not_retrieved(value):
            return value
    folded = {re.sub(r"[^a-z0-9]", "", str(key).casefold()): value for key, value in record.items()}
    for key in keys:
        value = folded.get(re.sub(r"[^a-z0-9]", "", key.casefold()))
        if value is not None and not _not_retrieved(value):
            return value
    return ""


def _package_identity(value: Any) -> tuple[str, ...]:
    text = str(value or "").casefold()
    metric_to_imperial = {
        "0402": "01005", "0603": "0201", "1005": "0402", "1608": "0603",
        "2012": "0805", "3216": "1206", "3225": "1210", "4532": "1812",
        "5025": "2010", "6332": "2512",
    }
    for metric, imperial in metric_to_imperial.items():
        if re.search(
            rf"(?<!\d){metric}(?!\d)\s*metric\b|\bmetric\s*[:\-]?\s*{metric}(?!\d)",
            text,
        ):
            return ("chip", imperial)
    imperial_sizes = set(metric_to_imperial.values())
    for size in imperial_sizes:
        if re.search(rf"(?<!\d){size}(?!\d)", text):
            return ("chip", size)
    return tuple(sorted(re.findall(r"[a-z]+|\d+(?:\.\d+)?", text)))


def _has_package_evidence(value: Any) -> bool:
    normalized = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    return normalized not in {
        "", "—", "–", "-", "--", "n/a", "nan", "none", "null", "unknown",
        "not available", "not recorded", "not reported", "not stated", "not verified",
    }


def _normalized_component_family(record: dict[str, Any], category: Any = "") -> str:
    """Normalize common distributor taxonomy labels before family comparison."""
    from src.component_family_profiles import infer_family_id

    category_text = " ".join((
        str(category or ""),
        str(record.get("primary_category") or record.get("Primary Category") or ""),
        str(record.get("Category") or record.get("category") or ""),
    )).casefold()
    if re.search(r"\bmlcc\b|multilayer\s+ceramic|ceramic\s+capacitors?", category_text):
        return "Capacitor"
    if re.search(r"\b(?:chip|smd|surface[- ]mount|thick[- ]film|thin[- ]film)\s+resistors?\b|\bresistors?\b", category_text):
        return "Resistor"
    normalized_record = {**record, "Category": category_text}
    return infer_family_id(normalized_record)


def _recorded_alternate_leads(report: dict[str, Any], row: dict[str, Any]) -> tuple[list[str], int, bool]:
    """Return only recorded leads with matching component family and package evidence."""
    from src.alternate_candidate_evidence import normalize_candidate_evidence

    source_mpn = str(row.get("MPN") or "").strip()
    raw_by_mpn = {
        _mpn_key(part.get("MPN") or part.get("mpn")): part
        for part in report.get("parts") or []
        if isinstance(part, dict)
    }
    source = raw_by_mpn.get(_mpn_key(source_mpn), {})
    raw_candidates = _field_value(source, "alternate_candidates", "Alternate Candidates")
    candidates = normalize_candidate_evidence(raw_candidates, original_mpn=source_mpn)
    if not candidates:
        return [], 0, False

    source_category = _field_value(source, "Category", "category", "primary_category", "Primary Category")
    source_profile = _normalized_component_family({
        **source,
        "MPN": source_mpn,
        "Description": row.get("Description") or _field_value(source, "Description", "description"),
    }, source_category)
    source_package = _field_value(
        source, "package", "Package", "Package / Case", "package_case", "case_package", "footprint", "Footprint"
    )
    if not source_package:
        source_package = _field_value(row, "Package", "Package / Case", "package_case", "footprint", "Footprint")
    if (
        not source_profile
        or source_profile == "General electronic component"
        or not _has_package_evidence(source_package)
    ):
        return [], 0, True

    evaluation_pattern = re.compile(
        r"(?:^|[-_])(?:EV(?:M|B|K)?|EVAL(?:UATION)?|KIT|DEV(?:ELOPMENT)?)(?:\d*)?(?:$|[-_])",
        re.IGNORECASE,
    )
    evaluation_text = re.compile(
        r"\b(?:evaluation|eval)\b|\b(?:development|dev|demo)\s+(?:board|kit|module)\b",
        re.IGNORECASE,
    )
    compatible: list[dict[str, Any]] = []
    for candidate in candidates:
        mpn = str(candidate.get("mpn") or "").strip()
        candidate_category = candidate.get("primary_category") or ""
        candidate_profile = _normalized_component_family({
            **candidate,
            "MPN": mpn,
            "Description": candidate.get("description") or "",
        }, candidate_category)
        candidate_package = str(candidate.get("package") or "").strip()
        text = " ".join((mpn, str(candidate.get("description") or ""), str(candidate.get("primary_category") or "")))
        if (
            not mpn
            or evaluation_pattern.search(mpn)
            or evaluation_text.search(text)
            or candidate_profile != source_profile
            or not _has_package_evidence(candidate_package)
            or _package_identity(source_package) != _package_identity(candidate_package)
        ):
            continue
        compatible.append(candidate)

    # Candidate lists are emitted in the supplier/engineering rank order.
    # Respect that order, while honoring an explicit recommendation score if present.
    if any(candidate.get("recommendation_score") is not None for candidate in compatible):
        compatible.sort(key=lambda item: _as_number(item.get("recommendation_score")) or 0, reverse=True)
    shown = [str(item.get("mpn") or "").strip() for item in compatible[:5] if str(item.get("mpn") or "").strip()]
    return shown, max(0, len(compatible) - len(shown)), True


def _latest_retrieval(rows: list[dict[str, Any]]) -> str:
    fields = (
        "Identity Retrieved At", "Lifecycle Retrieved At", "Stock Retrieved At",
        "Price Retrieved At", "Lead Time Retrieved At", "RoHS Retrieved At",
        "REACH Retrieved At", "PFAS Retrieved At", "Conflict Minerals Retrieved At",
    )
    parsed = []
    for row in rows:
        for field in fields:
            raw = str(row.get(field) or "").strip()
            if not raw:
                continue
            try:
                value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if value.tzinfo is None:
                    value = value.replace(tzinfo=timezone.utc)
                parsed.append(value.astimezone(timezone.utc))
            except ValueError:
                continue
    return _human_timestamp(max(parsed).isoformat()) if parsed else "No source retrieval time recorded"


def _risk_fill(value: Any) -> str:
    label = str(value or "").casefold()
    if "critical" in label or "high" in label:
        return "#FEE2E2"
    if "medium" in label or "verification" in label:
        return "#FEF3C7"
    if "low" in label or "active" in label:
        return "#DCFCE7"
    return "#E2E8F0"


def _compliance_fill(value: Any) -> str:
    label = str(value or "").casefold()
    if any(term in label for term in ("non-compliant", "noncompliant", "not compliant", "fail", "restricted")):
        return "#FEE2E2"
    if any(term in label for term in ("compliant", "pass", "conforms", "yes")):
        return "#DCFCE7"
    if any(term in label for term in ("not retrieved", "not verified", "unknown", "not recorded")):
        return "#E2E8F0"
    return "#FEF3C7"


def _safe_link(value: Any, label: str | None = None) -> str:
    url = str(value or "").strip()
    if not url.startswith(("https://", "http://")):
        return ""
    text = escape(label or url)
    safe_url = escape(url).replace('"', "%22")
    return f'<link href="{safe_url}"><font color="#155EEF">{text}</font></link>'


def _compliance_records(report: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    inactive = set(_inactive_report_feeds(rows))
    fields = tuple(field for field in _COMPLIANCE_FIELDS if field[0] not in inactive)
    raw_parts = [part for part in report.get("parts") or [] if isinstance(part, dict)]
    raw_by_mpn = {
        re.sub(r"[^A-Z0-9]", "", str(part.get("MPN") or part.get("mpn") or "").upper()): part
        for part in raw_parts
        if str(part.get("MPN") or part.get("mpn") or "").strip()
    }
    records = []
    for row in rows:
        mpn_key = re.sub(r"[^A-Z0-9]", "", str(row.get("MPN") or "").upper())
        source = raw_by_mpn.get(mpn_key, {})
        evidence = source.get("compliance_evidence") if isinstance(source.get("compliance_evidence"), dict) else {}
        for standard, status_col, source_col, url_col, details_col in fields:
            kind = standard.casefold().replace(" ", "_")
            node = evidence.get(kind) if isinstance(evidence.get(kind), dict) else {}
            records.append({
                "MPN": row.get("MPN", ""),
                "Standard": standard,
                "Status": row.get(status_col, "Not retrieved"),
                "Evidence Source": row.get(source_col, "Not recorded"),
                "Source URL": row.get(url_col, ""),
                "Retrieved At": row.get(f"{standard} Retrieved At") or node.get("retrieved_at") or source.get(f"{kind}_retrieved_at") or "Not recorded",
                "Evidence Details": row.get(details_col, ""),
            })
    return records


def build_compliance_csv(report: dict[str, Any], rows: list[dict[str, Any]]) -> bytes:
    fields = ("MPN", "Standard", "Status", "Evidence Source", "Source URL", "Retrieved At", "Evidence Details", "Report Notes")
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for record in _compliance_records(report, rows):
        writer.writerow({key: _safe_spreadsheet_value(value) for key, value in record.items()})
    note = _report_feed_note(rows)
    if note:
        writer.writerow({"Report Notes": _safe_spreadsheet_value(note)})
    return output.getvalue().encode("utf-8-sig")


def build_clean_csv(report: dict[str, Any], rows: list[dict[str, Any]]) -> bytes:
    metadata = _metadata(report)
    fields = tuple(dict.fromkeys((*metadata.keys(), *COMPONENT_COLUMNS)))
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            **{key: _safe_spreadsheet_value(value) for key, value in metadata.items()},
            **{key: _safe_spreadsheet_value(_text(value)) for key, value in row.items()},
        })
    return output.getvalue().encode("utf-8-sig")


def _revision_delta(
    report: dict[str, Any],
    comparison: dict[str, Any],
    filters: dict[str, bool] | None = None,
) -> list[dict[str, Any]]:
    before = _component_rows(comparison)
    after = _component_rows(report)

    def index_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        indexed: dict[str, dict[str, Any]] = {}
        occurrences: dict[str, int] = {}
        for row in rows:
            mpn = _mpn_key(row.get("MPN"))
            if not mpn:
                continue
            parent = _mpn_key(row.get("Parent MPN"))
            raw_refs = re.split(r"[,;\s]+", str(row.get("Reference Designators") or ""))
            refs = sorted({_mpn_key(value) for value in raw_refs if _mpn_key(value)})
            identity = f"ref:{parent}:{','.join(refs)}" if refs else f"mpn:{parent}:{mpn}"
            occurrence = occurrences.get(identity, 0)
            occurrences[identity] = occurrence + 1
            indexed[f"{identity}:{occurrence}"] = row
        return indexed

    before_by = index_rows(before)
    after_by = index_rows(after)
    delta = []
    compare_fields = (
        "MPN", "Manufacturer", "Description", "Line Type", "Quantity per Parent",
        "Effective Quantity", "Lifecycle", "Risk Level", "Risk Score",
        "Lead Time Weeks", "Unit Price", "Currency", "Stock", "PCN Number",
        "PCN Date", "PCN Status", "Last Time Buy Date", "End of Life Date",
        "Alternative Part Numbers",
    )
    for identity in sorted(before_by.keys() | after_by.keys()):
        prior, current = before_by.get(identity), after_by.get(identity)
        if filters is not None and not any(
            row is not None and _matches_filters(row, filters)
            for row in (prior, current)
        ):
            continue
        if prior is None:
            state = "Added"
        elif current is None:
            state = "Removed"
        else:
            changed = [field for field in compare_fields if str(prior.get(field) or "") != str(current.get(field) or "")]
            if not changed:
                continue
            state = "Changed: " + ", ".join(changed)
        base = current or prior or {}
        delta.append({
            "MPN": base.get("MPN", ""),
            "Reference Designators": base.get("Reference Designators", ""),
            "Parent MPN": base.get("Parent MPN", ""),
            "Change": state,
            "Previous Revision": comparison.get("revision") or "",
            "Current Revision": report.get("revision") or "",
            "Previous MPN": (prior or {}).get("MPN", ""),
            "Current MPN": (current or {}).get("MPN", ""),
            "Previous Lifecycle": (prior or {}).get("Lifecycle", ""),
            "Current Lifecycle": (current or {}).get("Lifecycle", ""),
            "Previous Risk": (prior or {}).get("Risk Level", ""),
            "Current Risk": (current or {}).get("Risk Level", ""),
            "Previous Quantity": (prior or {}).get("Effective Quantity", ""),
            "Current Quantity": (current or {}).get("Effective Quantity", ""),
            "Previous Stock": (prior or {}).get("Stock", ""),
            "Current Stock": (current or {}).get("Stock", ""),
            "Previous Unit Price": (prior or {}).get("Unit Price", ""),
            "Current Unit Price": (current or {}).get("Unit Price", ""),
            "Previous Currency": (prior or {}).get("Currency", ""),
            "Current Currency": (current or {}).get("Currency", ""),
            "Previous Lead Time Weeks": (prior or {}).get("Lead Time Weeks", ""),
            "Current Lead Time Weeks": (current or {}).get("Lead Time Weeks", ""),
            "Previous PCN": (prior or {}).get("PCN Number", ""),
            "Current PCN": (current or {}).get("PCN Number", ""),
            "Previous PCN Status": (prior or {}).get("PCN Status", ""),
            "Current PCN Status": (current or {}).get("PCN Status", ""),
            "Previous EOL Date": (prior or {}).get("End of Life Date", ""),
            "Current EOL Date": (current or {}).get("End of Life Date", ""),
        })
    return delta


def _xlsx_sheet(wb: Any, title: str, columns: tuple[str, ...], rows: list[dict[str, Any]], *, empty_note: str = "No rows match this report selection.") -> Any:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    sheet = wb.create_sheet(title)
    sheet.sheet_view.showGridLines = False
    for index, name in enumerate(columns, 1):
        cell = sheet.cell(1, index, name)
        cell.fill = PatternFill("solid", fgColor="17324D")
        cell.font = Font(name="Aptos", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.row_dimensions[1].height = 30
    number_formats = {
        "Quantity": "#,##0.###",
        "Effective Quantity": "#,##0.###",
        "Quantity per Parent": "#,##0.###",
        "Previous Quantity": "#,##0.###",
        "Current Quantity": "#,##0.###",
        "Best Price": "#,##0.00##",
        "Unit Price": "#,##0.00##",
        "Previous Unit Price": "#,##0.00##",
        "Current Unit Price": "#,##0.00##",
        "Total Stock": "#,##0",
        "Stock": "#,##0",
        "Previous Stock": "#,##0",
        "Current Stock": "#,##0",
        "Lead Time Weeks": "0.##",
        "Previous Lead Time Weeks": "0.##",
        "Current Lead Time Weeks": "0.##",
        "Risk Score": "0",
    }
    if not rows:
        sheet.cell(2, 1, empty_note)
        sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max(1, len(columns)))
        sheet.cell(2, 1).font = Font(name="Aptos", size=10, italic=True, color="64748B")
    for row_index, row in enumerate(rows, 2):
        for col_index, name in enumerate(columns, 1):
            value = row.get(name, "")
            if title == "Full_BOM_Data":
                value = {
                    "Quantity": row.get("Effective Quantity", ""),
                    "Best Price": row.get("Unit Price", ""),
                    "Total Stock": row.get("Stock", ""),
                }.get(name, value)
            if isinstance(value, (dict, list, tuple)):
                value = _text(value)
            number = _as_number(value) if name in number_formats else None
            value = number if number is not None else _safe_spreadsheet_value(value)
            cell = sheet.cell(row_index, col_index, value)
            cell.font = Font(name="Aptos", size=10, color="26364B")
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if number is not None:
                cell.number_format = number_formats[name]
            if "Risk" in name or name == "Change":
                label = str(value or "").casefold()
                color = "FEE2E2" if any(word in label for word in ("high", "critical", "removed")) else "FEF3C7" if any(word in label for word in ("medium", "verification", "changed")) else "DCFCE7" if any(word in label for word in ("low", "active", "unchanged")) else "E2E8F0"
                cell.fill = PatternFill("solid", fgColor=color)
                cell.font = Font(name="Aptos", size=10, bold=True, color="334155")
            if name.lower().endswith("url") and isinstance(value, str) and value.startswith(("https://", "http://")):
                cell.hyperlink = value
                cell.style = "Hyperlink"
        if "MPN" in columns:
            sheet.row_dimensions[row_index].height = 24
    if rows:
        last_col = get_column_letter(len(columns))
        table = Table(displayName=re.sub(r"[^A-Za-z0-9]", "", title)[:20] + "Data", ref=f"A1:{last_col}{len(rows)+1}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True, showFirstColumn=False, showLastColumn=False, showColumnStripes=False)
        sheet.add_table(table)
        sheet.auto_filter.ref = f"A1:{last_col}{len(rows)+1}"
    sheet.freeze_panes = "A2"
    for index, name in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = min(48, max(14, len(name) + 4))
    return sheet


def build_guided_xlsx(report: dict[str, Any], options: dict[str, Any], comparison: dict[str, Any] | None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

    full_rows = _component_rows(report)
    filtered_rows = _filtered_rows(report, options)
    action_rows = _action_rows(filtered_rows)
    metadata = _metadata(report)
    health_score, health_status = _recalculated_health(report)
    leaf_rows = _leaf_rows(full_rows)
    counts = _risk_counts(leaf_rows)
    costs = _estimated_cost(leaf_rows)
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = str(options.get("report_title") or _default_report_title(report, options["template"]))
    workbook.properties.creator = "Cadivor"

    summary = workbook.create_sheet("Executive_Summary")
    summary.sheet_view.showGridLines = False
    summary.merge_cells("A1:D1")
    summary["A1"] = "CADIVOR | BOM REPORT"
    summary["A1"].fill = PatternFill("solid", fgColor="10243E")
    summary["A1"].font = Font(name="Aptos Display", size=18, bold=True, color="FFFFFF")
    summary.row_dimensions[1].height = 34
    facts = [
        ("Project", metadata.get("Project", "")),
        ("BOM", metadata.get("BOM", "")),
        ("Revision", metadata.get("Revision", "")),
        ("Generated", _generated_at()),
        ("Health score", f"{health_score}/100" if str(health_score).replace(".", "", 1).isdigit() else health_score),
        ("Health status", health_status),
        ("Total components", len(full_rows)),
        ("High risk", counts["high"]),
        ("Medium risk", counts["medium"]),
        ("Low risk", counts["low"]),
        ("Needs verification", counts["unassessed"]),
        ("Estimated BOM cost exposure (verified prices)", _cost_summary(leaf_rows, costs)),
        ("Report scope", options["scope"].title()),
        ("Included filters", _filter_summary(options["filters"])),
        ("Evidence note", "Supplier values are shown only where matching evidence supports them. Needs verification does not imply low risk."),
    ]
    if comparison:
        facts.insert(3, ("Compared with revision", comparison.get("revision") or "—"))
    for idx, (label, value) in enumerate(facts, 3):
        summary.cell(idx, 1, label)
        summary.cell(idx, 2, value)
        summary.cell(idx, 1).font = Font(name="Aptos", size=10, bold=True, color="17324D")
        summary.cell(idx, 2).font = Font(name="Aptos", size=10, color="334155")
        summary.cell(idx, 1).border = Border(bottom=Side(style="thin", color="D9E2EC"))
        summary.cell(idx, 2).border = Border(bottom=Side(style="thin", color="D9E2EC"))
        summary.cell(idx, 2).alignment = Alignment(wrap_text=True, vertical="top")
    summary.column_dimensions["A"].width = 27
    summary.column_dimensions["B"].width = 82
    summary["D3"] = "Risk distribution"
    summary["E3"] = "Parts"
    summary["D3"].font = Font(name="Aptos", size=11, bold=True, color="17324D")
    for row_index, (label, value) in enumerate((("High", counts["high"]), ("Medium", counts["medium"]), ("Low", counts["low"]), ("Needs verification", counts["unassessed"])), 4):
        summary.cell(row_index, 4, label)
        summary.cell(row_index, 5, value)
    chart = BarChart()
    chart.type = "bar"
    chart.style = 10
    chart.title = "Component risk distribution"
    chart.y_axis.title = "Category"
    chart.x_axis.title = "Parts"
    chart.add_data(Reference(summary, min_col=5, min_row=3, max_row=7), titles_from_data=True)
    chart.set_categories(Reference(summary, min_col=4, min_row=4, max_row=7))
    chart.height = 5.5
    chart.width = 11
    summary.add_chart(chart, "D9")

    action_columns = ("MPN", "Manufacturer", "Effective Quantity", "Lifecycle", "Risk Level", "Risk Reasons", "Lead Time Weeks", "Stock", "Unit Price", "Currency", "Datasheet URL")
    _xlsx_sheet(workbook, "Action_Items", action_columns, action_rows)
    selected_columns = tuple(dict.fromkeys((*CORE_COLUMNS, *options["columns"], *METADATA_COLUMNS)))
    _xlsx_sheet(workbook, "Full_BOM_Data", selected_columns, full_rows, empty_note="No component records were saved for this analysis.")

    if options["template"] == "procurement":
        offers = []
        included_mpns = {_mpn_key(row.get("MPN")) for row in filtered_rows}
        for part in report.get("parts") or []:
            if not isinstance(part, dict):
                continue
            if included_mpns and _mpn_key(part.get("MPN") or part.get("mpn")) not in included_mpns:
                continue
            if not included_mpns:
                continue
            for offer in _verified_supplier_offer_rows(part):
                offers.append({
                    "MPN": part.get("MPN") or part.get("mpn", ""),
                    "Supplier": offer.get("distributor") or offer.get("supplier") or "",
                    "Stock": offer.get("stock", ""),
                    "Lead Time Weeks": offer.get("lead_time_weeks", ""),
                    "Unit Price": offer.get("unit_price", ""),
                    "Currency": offer.get("currency", ""),
                    "Price Break Quantity": offer.get("price_break_quantity", ""),
                    "Retrieved At": offer.get("retrieved_at", ""),
                    "Supplier URL": offer.get("url") or offer.get("source_url") or "",
                })
        _xlsx_sheet(workbook, "Supplier_Offers", ("MPN", "Supplier", "Stock", "Lead Time Weeks", "Unit Price", "Currency", "Price Break Quantity", "Retrieved At", "Supplier URL"), offers, empty_note="No current exact-part supplier offers with applicable quantity breaks were available.")
    if options["scope"] == "rollup" or bool((report.get("hierarchy") or {}).get("has_hierarchy")):
        _xlsx_sheet(workbook, "Assemblies", ASSEMBLY_COLUMNS, _assembly_rows(report), empty_note="No assembly roll-up was recorded for this BOM.")
    if comparison:
        delta = _revision_delta(report, comparison, options["filters"])
        _xlsx_sheet(workbook, "Revision_Delta", ("MPN", "Reference Designators", "Parent MPN", "Change", "Previous Revision", "Current Revision", "Previous MPN", "Current MPN", "Previous Lifecycle", "Current Lifecycle", "Previous Risk", "Current Risk", "Previous Quantity", "Current Quantity", "Previous Stock", "Current Stock", "Previous Unit Price", "Current Unit Price", "Previous Currency", "Current Currency", "Previous Lead Time Weeks", "Current Lead Time Weeks", "Previous PCN", "Current PCN", "Previous PCN Status", "Current PCN Status", "Previous EOL Date", "Current EOL Date"), delta)

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _build_pdf(report: dict[str, Any], options: dict[str, Any], rows: list[dict[str, Any]], comparison: dict[str, Any] | None) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, LongTable

    buffer = BytesIO()
    report_title = str(options.get("report_title") or _default_report_title(report, options["template"]))
    doc = SimpleDocTemplate(buffer, pagesize=landscape(letter), leftMargin=30, rightMargin=30, topMargin=32, bottomMargin=34, title=report_title, author="Cadivor")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="CadivorTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=20, leading=24, alignment=TA_LEFT, textColor=colors.HexColor("#10243E"), spaceAfter=6))
    styles.add(ParagraphStyle(name="CadivorSub", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=colors.HexColor("#17324D"), spaceBefore=12, spaceAfter=6))
    styles.add(ParagraphStyle(name="CadivorBody", parent=styles["BodyText"], fontName="Helvetica", fontSize=9, leading=13, textColor=colors.HexColor("#334155"), spaceAfter=5))
    styles.add(ParagraphStyle(name="CadivorCell", parent=styles["BodyText"], fontName="Helvetica", fontSize=7.5, leading=9, textColor=colors.HexColor("#334155")))
    styles.add(ParagraphStyle(name="CadivorHead", parent=styles["BodyText"], fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=colors.white))
    styles.add(ParagraphStyle(name="CadivorMetric", parent=styles["BodyText"], fontName="Helvetica", fontSize=10, leading=17, textColor=colors.HexColor("#10243E"), spaceAfter=0))
    metadata = _metadata(report)
    generated_at = _generated_at()
    latest_retrieval = _latest_retrieval(_component_rows(report))
    health_score, health_status = _recalculated_health(report)
    leaf_rows = _leaf_rows(_component_rows(report))
    counts = _risk_counts(leaf_rows)
    costs = _estimated_cost(leaf_rows)
    inactive_feeds = _inactive_report_feeds(rows)
    critical_parts = []
    seen_critical_mpns: set[str] = set()
    for item in leaf_rows:
        level = str(item.get("Risk Level") or "").casefold()
        if risk_level_key(level) not in {"high", "critical"} and not _is_eol_lifecycle(item.get("Lifecycle")):
            continue
        mpn = str(item.get("MPN") or "").strip()
        key = _mpn_key(mpn)
        if mpn and key not in seen_critical_mpns:
            seen_critical_mpns.add(key)
            critical_parts.append(mpn)
    critical_summary = ", ".join(critical_parts[:5]) or "No obsolete or high-risk MPNs identified"
    if len(critical_parts) > 5:
        critical_summary += f" (+{len(critical_parts) - 5} more)"
    critical_callout = Table(
        [[Paragraph(f"<b>Critical action · obsolete or high-risk MPNs:</b> {escape(critical_summary)}", styles["CadivorBody"])]],
        colWidths=[732],
    )
    critical_callout.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFF7ED")),
        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#FED7AA")),
        ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor("#F97316")),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    summary_cards = (
        ("TOTAL PARTS", str(len(leaf_rows)), "#DBEAFE"),
        ("HIGH RISK", str(counts["high"]), "#FEE2E2"),
        ("MEDIUM RISK", str(counts["medium"]), "#FEF3C7"),
        ("LOW RISK", str(counts["low"]), "#DCFCE7"),
        ("NEEDS VERIFICATION", str(counts["unassessed"]), "#E2E8F0"),
    )
    scorecard = Table(
        [[Paragraph(f'<font size="7" color="#64748B"><b>{label}</b></font><br/><font size="14" color="#10243E"><b>{value}</b></font>', styles["CadivorMetric"]) for label, value, _ in summary_cards]],
        colWidths=[146.4] * len(summary_cards),
    )
    scorecard_style = [
        ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#D6E0EE")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]
    for index, (_, _, fill) in enumerate(summary_cards):
        scorecard_style.append(("BACKGROUND", (index, 0), (index, 0), colors.HexColor(fill)))
    scorecard.setStyle(TableStyle(scorecard_style))
    story: list[Any] = [
        Paragraph(escape(report_title), styles["CadivorTitle"]),
        Paragraph(f"<b>Project:</b> {escape(str(metadata.get('Project', '')))} &nbsp;&nbsp; <b>BOM:</b> {escape(str(metadata.get('BOM', '')))} &nbsp;&nbsp; <b>Revision:</b> {escape(str(metadata.get('Revision', '')))}", styles["CadivorBody"]),
        Paragraph(f"<b>Template:</b> {options['template'].title()} &nbsp;&nbsp; <b>Scope:</b> {options['scope'].title()} &nbsp;&nbsp; <b>Generated:</b> {generated_at}", styles["CadivorBody"]),
        Paragraph(f"<b>Included filters:</b> {escape(_filter_summary(options['filters']))}", styles["CadivorBody"]),
    ]
    if options["template"] == "executive":
        cost_text = _cost_summary(leaf_rows, costs)
        metrics = [
            ["TOTAL PARTS", "HEALTH SCORE", "HIGH RISK", "MEDIUM RISK", "LOW RISK", "NEEDS VERIFICATION", "ESTIMATED COST EXPOSURE · VERIFIED PRICES"],
            [str(len(leaf_rows)), f"{health_score}/100" if str(health_score).replace(".", "", 1).isdigit() else str(health_score), str(counts["high"]), str(counts["medium"]), str(counts["low"]), str(counts["unassessed"]), cost_text],
        ]
        table = Table(metrics, colWidths=[62, 76, 66, 78, 62, 102, 230])
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17324D")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#F1F5FB")),
            ("BACKGROUND", (0, 1), (0, 1), colors.HexColor("#DBEAFE")),
            ("BACKGROUND", (2, 1), (2, 1), colors.HexColor("#FEE2E2")),
            ("BACKGROUND", (3, 1), (3, 1), colors.HexColor("#FEF3C7")),
            ("BACKGROUND", (4, 1), (4, 1), colors.HexColor("#DCFCE7")),
            ("BACKGROUND", (5, 1), (5, 1), colors.HexColor("#E2E8F0")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D6E0EE")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        story.extend([table, Spacer(1, 8), Paragraph(f"<b>Health status:</b> {escape(str(health_status))}. {_executive_summary(report, leaf_rows)} Risk totals cover all component rows; the blocker list follows the selected filters.", styles["CadivorBody"]), critical_callout, Paragraph("Top critical blockers", styles["CadivorSub"])])
        blockers = [row for row in _leaf_rows(rows) if risk_level_key(row.get("Risk Level")) in {"high", "critical"} or _is_eol_lifecycle(row.get("Lifecycle"))]
        blockers = sorted(blockers, key=lambda item: (0 if str(item.get("Risk Level") or "").casefold() in {"critical", "high"} else 1, str(item.get("MPN") or "")))[:5]
        data = [[Paragraph(title, styles["CadivorHead"]) for title in ("MPN", "Lifecycle", "Risk", "Finding", "Datasheet")]]
        for row in blockers:
            link = _safe_link(row.get("Datasheet URL"), "Open datasheet") or "—"
            data.append([Paragraph(escape(str(row.get("MPN") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Lifecycle") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Risk Level") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Risk Reasons") or "")), styles["CadivorCell"]), Paragraph(link, styles["CadivorCell"])])
        if len(data) == 1:
            data.append([Paragraph("No critical or end-of-life blockers matched the current filters.", styles["CadivorCell"]), "", "", "", ""])
        blocker_table = LongTable(data, colWidths=[95, 95, 75, 360, 95], repeatRows=1)
        blocker_style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17324D")), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D6E0EE")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]
        for index, blocker in enumerate(blockers, 1):
            blocker_style.append(("BACKGROUND", (2, index), (2, index), colors.HexColor(_risk_fill(blocker.get("Risk Level")))))
        blocker_table.setStyle(TableStyle(blocker_style))
        story.append(blocker_table)
    elif options["template"] == "compliance":
        story.extend([scorecard, Spacer(1, 6), critical_callout, Spacer(1, 5)])
        story.append(Paragraph("Compliance evidence register", styles["CadivorSub"]))
        story.append(Paragraph("This report records available declarations and their sources. Missing or unverified status is not a compliance determination or certification.", styles["CadivorBody"]))
        data = [[Paragraph(title, styles["CadivorHead"]) for title in ("MPN", "Standard", "Status", "Source", "Retrieved", "Evidence link")]]
        compliance_statuses = []
        for item in _compliance_records(report, rows):
            url = _safe_link(item.get("Source URL"), "Open source") or "—"
            compliance_statuses.append(item.get("Status", ""))
            data.append([Paragraph(escape(str(item.get("MPN") or "")), styles["CadivorCell"]), Paragraph(escape(str(item.get("Standard") or "")), styles["CadivorCell"]), Paragraph(escape(str(item.get("Status") or "Not retrieved")), styles["CadivorCell"]), Paragraph(escape(str(item.get("Evidence Source") or "Not recorded")), styles["CadivorCell"]), Paragraph(escape(_human_timestamp(item.get("Retrieved At"))), styles["CadivorCell"]), Paragraph(url, styles["CadivorCell"])])
        if len(data) == 1:
            empty_note = "No compliance status data was retrieved for the selected components." if rows else "No component rows match the selected filters."
            data.append([Paragraph(empty_note, styles["CadivorCell"]), "", "", "", "", ""])
        table = LongTable(data, colWidths=[100, 90, 120, 140, 125, 105], repeatRows=1)
        compliance_style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17324D")), ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D6E0EE")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]
        for index, status in enumerate(compliance_statuses, 1):
            compliance_style.append(("BACKGROUND", (2, index), (2, index), colors.HexColor(_compliance_fill(status))))
        table.setStyle(TableStyle(compliance_style))
        story.append(table)
    else:
        story.extend([scorecard, Spacer(1, 6), critical_callout, Spacer(1, 5)])
        story.append(Paragraph(f"{len(rows)} component(s) match the selected risk and status filters. Unverified supplier or lifecycle values remain clearly identified.", styles["CadivorBody"]))
        risk_colors = []
        if options["template"] == "procurement":
            headers = ("MPN", "Risk", "Supplier", "Source count", "Stock", "Lead time", "Unit price", "Currency", "Break qty", "Retrieved", "Listing")
            data = [[Paragraph(title, styles["CadivorHead"]) for title in headers]]
            raw_by_mpn = {
                _mpn_key(part.get("MPN") or part.get("mpn")): part
                for part in report.get("parts") or []
                if isinstance(part, dict)
            }
            for row in rows:
                mpn = str(row.get("MPN") or "")
                offers = _verified_supplier_offer_rows(raw_by_mpn.get(_mpn_key(mpn), {}))
                source_count = len({str(item.get("distributor") or item.get("supplier") or "").casefold() for item in offers if item.get("distributor") or item.get("supplier")})
                if offers:
                    for offer in offers:
                        source = str(offer.get("distributor") or offer.get("supplier") or "")
                        listing = _safe_link(offer.get("url") or offer.get("source_url") or "", "Open listing") or "—"
                        values = (
                            mpn, row.get("Risk Level") or "Needs verification", source, f"{source_count}{' · single source' if source_count == 1 else ''}",
                            offer.get("stock", "Not reported"), offer.get("lead_time_weeks") or offer.get("lead_time") or "Not reported",
                            offer.get("unit_price", "Not reported"), offer.get("currency", ""),
                            offer.get("price_break_quantity", "Not reported"), _human_timestamp(offer.get("retrieved_at")), listing,
                        )
                        data.append([Paragraph(listing if label == "Listing" else escape(str(value)), styles["CadivorCell"]) for value, label in zip(values, headers)])
                        risk_colors.append(row.get("Risk Level"))
                else:
                    values = (mpn, row.get("Risk Level") or "Needs verification", "No verified offer", "—", row.get("Stock") or "Not verified", row.get("Lead Time Weeks") or "Not reported", row.get("Unit Price") or "Not verified", row.get("Currency") or "", row.get("Price Break Quantity") or "Not reported", _human_timestamp(row.get("Stock Retrieved At") or row.get("Price Retrieved At")), "—")
                    data.append([Paragraph(escape(str(value)), styles["CadivorCell"]) for value in values])
                    risk_colors.append(row.get("Risk Level"))
            widths = [58, 55, 68, 58, 48, 55, 55, 40, 50, 78, 167]
        else:
            pcn_visible = bool(rows) and "PCN" not in inactive_feeds
            headers = ("MPN", "Manufacturer", "Lifecycle", *( ("PCN",) if pcn_visible else () ), "Risk", "Datasheet / alternates")
            data = [[Paragraph(title, styles["CadivorHead"]) for title in headers]]
            for row in rows:
                links = [link for link in (_safe_link(row.get("Datasheet URL"), "Datasheet"), _safe_link(row.get("PCN Source URL"), "PCN notice") if pcn_visible else "") if link]
                alternates, more_count, has_candidates = _recorded_alternate_leads(report, row)
                if alternates:
                    alternate_label = ", ".join(escape(mpn) for mpn in alternates)
                    if more_count:
                        alternate_label += f" +{more_count} more"
                    links.append(escape(f"Recorded category/package-matched leads (not approved): {alternate_label}"))
                elif has_candidates:
                    links.append(escape("No alternate leads with matching category and package evidence"))
                references = " · ".join(links) or "No datasheet or alternate reference recorded"
                row_data = [
                    Paragraph(escape(str(row.get("MPN") or "")), styles["CadivorCell"]),
                    Paragraph(escape(str(row.get("Manufacturer") or "")), styles["CadivorCell"]),
                    Paragraph(escape(str(row.get("Lifecycle") or "")), styles["CadivorCell"]),
                ]
                if pcn_visible:
                    pcn_text = " · ".join(str(row.get(field) or "") for field in ("PCN Number", "PCN Date", "PCN Status"))
                    row_data.append(Paragraph(escape(pcn_text), styles["CadivorCell"]))
                row_data.extend([
                    Paragraph(escape(str(row.get("Risk Level") or "")), styles["CadivorCell"]),
                    Paragraph(references, styles["CadivorCell"]),
                ])
                data.append(row_data)
                risk_colors.append(row.get("Risk Level"))
            widths = [95, 105, 95, 130, 65, 185] if pcn_visible else [95, 105, 95, 65, 315]
        if len(data) == 1:
            data.append([Paragraph("No component rows match the selected filters.", styles["CadivorCell"])] + [""] * (len(headers) - 1))
        table = LongTable(data, colWidths=widths, repeatRows=1)
        table_style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17324D")), ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D6E0EE")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]
        risk_column = headers.index("Risk")
        for index, level in enumerate(risk_colors, 1):
            table_style.append(("BACKGROUND", (risk_column, index), (risk_column, index), colors.HexColor(_risk_fill(level))))
        table.setStyle(TableStyle(table_style))
        story.append(table)
    if comparison:
        story.extend([Spacer(1, 12), Paragraph(f"Revision comparison: {escape(str(comparison.get('revision') or 'Previous'))} to {escape(str(report.get('revision') or 'Current'))}", styles["CadivorSub"])])
        changes = _revision_delta(report, comparison, options["filters"])
        changed = [row for row in changes if row["Change"] != "Unchanged"]
        for item in changed[:30]:
            story.append(Paragraph(f"<b>{escape(str(item['MPN']))}</b> — {escape(str(item['Change']))}", styles["CadivorBody"]))
        if not changed:
            story.append(Paragraph("No MPN, quantity, lifecycle, risk, lead-time, stock, or price changes were detected.", styles["CadivorBody"]))
    if options["scope"] == "rollup":
        assembly_rows = _assembly_rows(report)
        if assembly_rows:
            story.extend([Spacer(1, 12), Paragraph("Assembly roll-up", styles["CadivorSub"])])
            data = [[Paragraph(title, styles["CadivorHead"]) for title in ("Assembly", "Rolled risk", "Leaves", "High", "Medium", "Needs verification")]]
            for row in assembly_rows:
                data.append([Paragraph(escape(str(row.get("Assembly MPN") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Rolled Risk") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Leaf Count") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("High-Risk Leaves") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Medium-Risk Leaves") or "")), styles["CadivorCell"]), Paragraph(escape(str(row.get("Needs Verification Leaves") or "")), styles["CadivorCell"])])
            story.append(Table(data, colWidths=[170, 105, 70, 70, 70, 125], repeatRows=1, style=TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#17324D")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D6E0EE")), ("VALIGN", (0, 0), (-1, -1), "TOP")])))

    def footer(canvas: Any, page: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748B"))
        footer_text = f"Cadivor · generated {generated_at} · latest source retrieval {latest_retrieval}"
        feed_note = _report_feed_note(rows)
        if feed_note:
            footer_text += f" · {feed_note}"
        canvas.drawString(30, 18, footer_text)
        canvas.drawRightString(landscape(letter)[0] - 30, 18, f"Page {page.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def build_guided_report(report: dict[str, Any], raw_options: Any, *, comparison: dict[str, Any] | None = None) -> tuple[bytes, str, str, dict[str, Any]]:
    options = normalize_guided_report_options(raw_options)
    raw_title = raw_options.get("report_title") if isinstance(raw_options, dict) else ""
    options["report_title"] = _sanitize_report_title(raw_title) or _default_report_title(report, options["template"])
    if options["scope"] == "compare" and comparison is None:
        raise ValueError("Select a second revision to compare.")
    if options["scope"] != "compare" and comparison is not None:
        raise ValueError("A comparison revision is only valid for comparison scope.")
    rows = _filtered_rows(report, options)
    if options["format"] == "csv":
        payload = (
            build_compliance_csv(report, rows)
            if options["template"] == "compliance"
            else build_clean_csv(report, _component_rows(report))
        )
        media_type, extension = "text/csv; charset=utf-8", "csv"
    elif options["format"] == "xlsx":
        payload = build_guided_xlsx(report, options, comparison)
        media_type, extension = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    else:
        payload = _build_pdf(report, options, rows, comparison)
        media_type, extension = "application/pdf", "pdf"
    return payload, media_type, extension, options


def guided_report_filename(report: dict[str, Any], options: dict[str, Any], extension: str) -> str:
    title = str(options.get("report_title") or _default_report_title(report, options["template"]))
    filename_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", title)
    filename_stem = re.sub(r"[-_.]{2,}", "-", filename_stem).strip("-_.")[:120].lower()
    if not filename_stem:
        filename_stem = f"{safe_download_stem(report)}-{options['template']}"
    return f"{filename_stem}.{extension}"
