"""Neutral engineering comparison of any two manufacturer part numbers.

This is not Alternative Finder. It reuses family profiles, parametric compare,
and supplier aggregation without recommending substitutes or exposing provider
diagnostics to customers.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import time
from typing import Any, Mapping, MutableMapping

from src.component_family_profiles import get_family_profile, infer_family_id
from src.datasheet_comparison import (
    build_datasheet_comparison,
    atf16v8b_family_identity_binding,
    is_verified_exact_part_record_source,
    build_engineering_evidence_assessment,
    customer_facing_evidence_text,
    diagnostic_comparison_rows,
    datasheet_extraction_summary,
    compare_datasheet_dimension_evidence,
    extract_datasheet_dimension_evidence,
    family_for_datasheet_review,
    merge_verified_datasheet_rows,
    user_facing_comparison_rows,
    user_may_view_comparison_diagnostics,
    verify_datasheet_identity,
)
from src.parametric_compare import engineering_confidence_from_rows
from src.part_images import normalize_supplier_image_url


FINDING_COMPATIBLE = "Compatible on available evidence"
FINDING_MATERIAL = "Material difference"
FINDING_CONFLICTING = "Conflicting evidence"
FINDING_NEEDS_VERIFICATION = "Needs verification"
# Catalog/supplier agreement is never a Compatible fit verdict.
FINDING_LISTING_AGREEMENT = "Catalog values agree — fit unverified"
FINDING_LISTING_AGREEMENT_LEGACY = "Supplier-listing agreement"
# Catalog-reported differences are visible but never claim Material fit impact.
FINDING_CATALOG_DIFFERENCE = "Catalog values differ — fit unverified"
# Legacy alias kept for older call sites / tests that still import the name.
FINDING_NEEDS_DATA = FINDING_NEEDS_VERIFICATION


def _source_missing(source: object) -> bool:
    text = str(source or "").strip().casefold()
    return (not text) or text in {"not stated", "none", "unknown"}


def _source_is_catalog_only(source: object) -> bool:
    text = str(source or "").strip().casefold()
    if _source_missing(source):
        # Absent/unknown provenance is unverified — treat like catalog-only for
        # demotion so missing sources never mint Compatible.
        return True
    catalog_markers = (
        "supplier catalog",
        "supplier listing",
        "catalog",
        "digikey",
        "mouser",
        "newark",
        "octopart",
        "element14",
        "farnell",
        "rs components",
        "arrow",
        "avnet",
    )
    if any(marker in text for marker in catalog_markers):
        return True
    return False


def _source_is_authoritative(source: object) -> bool:
    """True for identity-verified manufacturer/datasheet citations (not catalog/URLs)."""
    text = str(source or "").strip()
    folded = text.casefold()
    if _source_missing(source) or _source_is_catalog_only(source):
        return False
    if re.fullmatch(r"https?://\S+", text):
        return False
    if "unverified" in folded or "wrong mpn" in folded or "not verified" in folded:
        return False
    # Bare or URL-wrapped datasheet links are not exact-MPN identity evidence.
    if re.search(r"https?://", folded) and not re.search(r"\bp\.\s*\d+", folded):
        return False
    return (
        folded.startswith("datasheet")
        or "uploaded datasheet" in folded
        or "manufacturer product page" in folded
        or ("product page" in folded and "http" not in folded)
        or bool(re.search(r"\bp\.\s*\d+", folded))
    )


def _condition_unknown(value: object) -> bool:
    text = str(value or "").strip().casefold()
    return (not text) or text in {"not stated", "unknown", "none", "n/a", "na"}


def _catalog_value_is_present(value: object) -> bool:
    text = str(value or "").strip().casefold()
    return bool(text) and not text.startswith(
        ("not stated", "not available", "unknown", "n/a", "none")
    )


def _catalog_literal_field_can_agree(field_name: object) -> bool:
    """Fields without a test condition whose literal catalog values can agree."""
    normalized = re.sub(r"[^a-z0-9]+", " ", str(field_name or "").casefold()).strip()
    return normalized in {
        "package",
        "pin count",
        "mounting",
        "mounting style",
        "function",
        "category",
        "function category",
        "function category type",
        "i o interface type",
        "interface",
        "interface type",
    }


def assess_compare_row(
    *,
    status: str,
    class_a: object = "",
    class_b: object = "",
    condition_a: object = "",
    condition_b: object = "",
    source_a: object = "",
    source_b: object = "",
    value_a: object = "",
    value_b: object = "",
    field_name: object = "",
) -> str:
    """Map a row status to a customer assessment with provenance honesty.

    Internal comparison Status values (Match / Listing agreement / Different)
    stay unchanged for ranking. This mapping only affects customer-facing labels.
    """
    normalized = str(status or "").strip()
    folded = normalized.casefold()
    if normalized == "Conflicting" or "conflict" in folded:
        return FINDING_CONFLICTING

    class_a_text = str(class_a or "").strip().casefold() or "unknown"
    class_b_text = str(class_b or "").strip().casefold() or "unknown"
    unknown_evidence = (
        class_a_text == "unknown"
        or class_b_text == "unknown"
        or _condition_unknown(condition_a)
        or _condition_unknown(condition_b)
    )
    missing_a = _source_missing(source_a)
    missing_b = _source_missing(source_b)
    catalog_a = _source_is_catalog_only(source_a)
    catalog_b = _source_is_catalog_only(source_b)
    authoritative_a = _source_is_authoritative(source_a)
    authoritative_b = _source_is_authoritative(source_b)
    listing_status = (
        normalized == "Listing agreement"
        or "listing agreement" in folded
        or folded
        in {
            FINDING_LISTING_AGREEMENT.casefold(),
            FINDING_LISTING_AGREEMENT_LEGACY.casefold(),
        }
    )

    # Different: Material only when both sides carry authoritative engineering evidence.
    # Missing → Needs verification; catalog-only → catalog-reported, fit unverified.
    if (
        normalized == "Different"
        or folded == FINDING_MATERIAL.casefold()
        or folded == FINDING_CATALOG_DIFFERENCE.casefold()
    ):
        if missing_a or missing_b:
            return FINDING_NEEDS_VERIFICATION
        if authoritative_a and authoritative_b:
            return FINDING_MATERIAL
        if catalog_a or catalog_b:
            return FINDING_CATALOG_DIFFERENCE
        return FINDING_NEEDS_VERIFICATION

    # An explicit Listing agreement means both retrieved catalog values are
    # the same. Keep that observation visible even when a field has no
    # meaningful test class/condition (for example package or interface).
    # This label still says fit is unverified and never counts as engineering
    # compatibility. Missing or mixed provenance cannot support the claim.
    if listing_status:
        if missing_a or missing_b or not (catalog_a and catalog_b):
            return FINDING_NEEDS_VERIFICATION
        return FINDING_LISTING_AGREEMENT

    # Catalog providers can agree on populated literal identity/format values
    # even when the schema has no test condition (package, pin count, interface).
    # Numeric/electrical limits still need class and condition evidence. Explicit
    # conflicts/differences take priority, and this never implies fit.
    comparable_statuses = {
        "",
        "match",
        "needs data",
        "needs verification",
        "listing agreement",
    }
    normalized_value_a = re.sub(r"\s+", " ", str(value_a or "").strip()).casefold()
    normalized_value_b = re.sub(r"\s+", " ", str(value_b or "").strip()).casefold()
    if (
        folded in comparable_statuses
        and not missing_a
        and not missing_b
        and catalog_a
        and catalog_b
        and _catalog_literal_field_can_agree(field_name)
        and _catalog_value_is_present(value_a)
        and _catalog_value_is_present(value_b)
        and normalized_value_a == normalized_value_b
    ):
        return FINDING_LISTING_AGREEMENT

    if normalized == "Match" or folded == FINDING_COMPATIBLE.casefold():
        # Missing/unknown provenance never yields Compatible.
        if missing_a or missing_b:
            return FINDING_NEEDS_VERIFICATION
        # Unknown required evidence with catalog provenance → Needs verification.
        if unknown_evidence and (catalog_a or catalog_b):
            return FINDING_NEEDS_VERIFICATION
        # Supplier-catalog agreement with known class/conditions is still not Compatible.
        if listing_status or (catalog_a and catalog_b):
            return FINDING_LISTING_AGREEMENT
        # Compatible only with authoritative non-catalog evidence on both sides.
        # Datasheet-backed exact/identity fields may omit class/condition tokens.
        if (
            (normalized == "Match" or folded == FINDING_COMPATIBLE.casefold())
            and authoritative_a
            and authoritative_b
        ):
            return FINDING_COMPATIBLE
        return FINDING_NEEDS_VERIFICATION
    return FINDING_NEEDS_VERIFICATION

COMPARE_PARTS_PART_A_WIDGET_KEY = "compare_parts_part_a"
COMPARE_PARTS_PART_B_WIDGET_KEY = "compare_parts_part_b"
COMPARE_PARTS_RESULT_KEY = "compare_parts_result"
COMPARE_PARTS_FUTURE_KEY = "compare_parts_future"
COMPARE_PARTS_LAST_SUBMIT_KEY = "compare_parts_last_submit"
COMPARE_PARTS_LAST_SUBMIT_AT_KEY = "compare_parts_last_submit_at"
COMPARE_PARTS_SUBMIT_DEBOUNCE_SECONDS = 2.0

STATUS_IDLE = "idle"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

# A comparison must never hold a Streamlit script run open while public supplier
# and datasheet sources are checked. The authenticated page polls this bounded
# worker pool and renders the result when the search finishes.
_COMPARE_PARTS_EXECUTOR = ThreadPoolExecutor(
    max_workers=3, thread_name_prefix="cadivor-compare"
)

USER_FACING_COMPARE_COLUMNS = (
    "Attribute",
    "Part A",
    "Part B",
    "Part A MPN",
    "Part B MPN",
    "Part A source",
    "Part B source",
    "Part A retrieved at",
    "Part B retrieved at",
    "Unit",
    "Part A test condition",
    "Part B test condition",
    "Test condition",
    "Part A value class",
    "Part B value class",
    "Assessment",
    "Evidence",
)


def _normalize_mpn(value: Any) -> str:
    return str(value or "").strip().upper()


def resolve_compare_parts_submitted_mpn(*values: Any) -> str:
    """Return the first non-empty MPN from form/widget/session candidates.

    Streamlit can report an empty form return on the first Enter/click while the
    keyed widget session value already holds the typed MPN.
    """
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def submit_compare_parts_many(part_mpns: list[str] | tuple[str, ...]):
    """Start a comparison without blocking the Streamlit page render."""
    return _COMPARE_PARTS_EXECUTOR.submit(run_compare_parts_many, list(part_mpns))


def claim_compare_parts_submit(
    session_state: MutableMapping[str, Any],
    part_a: str,
    part_b: str,
    *,
    debounce_seconds: float = COMPARE_PARTS_SUBMIT_DEBOUNCE_SECONDS,
    now: float | None = None,
) -> bool:
    """Claim one Compare Parts submit; reject empty, in-flight, or duplicate bursts."""
    a = _normalize_mpn(part_a)
    b = _normalize_mpn(part_b)
    if not a or not b:
        return False
    token = f"{a}|{b}"
    result = session_state.get(COMPARE_PARTS_RESULT_KEY)
    if isinstance(result, dict) and str(result.get("status") or "") == STATUS_RUNNING:
        return False
    current = float(time.time() if now is None else now)
    last_token = str(session_state.get(COMPARE_PARTS_LAST_SUBMIT_KEY) or "")
    try:
        last_at = float(session_state.get(COMPARE_PARTS_LAST_SUBMIT_AT_KEY) or 0.0)
    except (TypeError, ValueError):
        last_at = 0.0
    if last_token == token and last_at > 0.0 and (current - last_at) < float(debounce_seconds):
        return False
    session_state[COMPARE_PARTS_LAST_SUBMIT_KEY] = token
    session_state[COMPARE_PARTS_LAST_SUBMIT_AT_KEY] = current
    return True


_CUSTOMER_COUNT_PRIMARY_KEYS = (
    "compatible",
    "listing_agreement",
    "material_difference",
    "needs_data",
    "conflicting",
)


def _customer_counts_from_assessments(
    assessment_counts: Mapping[str, int],
) -> dict[str, Any]:
    """Build additive customer count buckets from Assessment provenance.

    Primary buckets sum to the row total. ``catalog_difference`` is nested under
    ``breakdown`` so it remains available without double-counting against
    ``needs_data`` (catalog diffs contribute to the need-verification primary).
    """
    compatible = int(assessment_counts.get("compatible") or 0)
    listing = int(assessment_counts.get("listing_agreement") or 0)
    material = int(assessment_counts.get("material_difference") or 0)
    catalog_diff = int(assessment_counts.get("catalog_difference") or 0)
    pure_needs = int(assessment_counts.get("needs_data") or 0)
    conflicting = int(assessment_counts.get("conflicting") or 0)
    return {
        "compatible": compatible,
        "listing_agreement": listing,
        "material_difference": material,
        "needs_data": pure_needs + catalog_diff,
        "conflicting": conflicting,
        "breakdown": {
            "catalog_difference": catalog_diff,
        },
    }


def primary_count_total(counts: Mapping[str, Any] | None) -> int:
    """Sum of additive customer primary count buckets."""
    payload = counts or {}
    return sum(int(payload.get(key) or 0) for key in _CUSTOMER_COUNT_PRIMARY_KEYS)


def _provenance_aware_evidence_status(
    assessment_counts: Mapping[str, int],
) -> str:
    """Customer-facing evidence status from Assessment provenance only."""
    compatible = int(assessment_counts.get("compatible") or 0)
    listing = int(assessment_counts.get("listing_agreement") or 0)
    material = int(assessment_counts.get("material_difference") or 0)
    catalog_diff = int(assessment_counts.get("catalog_difference") or 0)
    pure_needs = int(assessment_counts.get("needs_data") or 0)
    needs = pure_needs + catalog_diff
    conflicting = int(assessment_counts.get("conflicting") or 0)
    if material or conflicting:
        return "conflicts documented"
    if compatible and not listing and not needs and not material and not conflicting:
        return "complete"
    if not compatible and not material and (listing or needs):
        return "incomplete" if needs >= max(1, listing) else "partial"
    return "partial"


def _provenance_aware_evidence_summary(
    assessment_counts: Mapping[str, int],
    *,
    engineering_status: str = "",
) -> str:
    """Customer-facing summary derived from Assessment provenance, not raw Status.

    Catalog-reported differences fold into the need-verification total once (same
    as customer ``counts.needs_data``) and are not restated as a second count.
    Listing agreements stay a separate unverified bucket. Raw parametric status
    is ignored for the customer string (kept only as diagnostics upstream).
    """
    _ = engineering_status  # Raw status is diagnostics-only; status comes from assessments.
    compatible = int(assessment_counts.get("compatible") or 0)
    listing = int(assessment_counts.get("listing_agreement") or 0)
    material = int(assessment_counts.get("material_difference") or 0)
    catalog_diff = int(assessment_counts.get("catalog_difference") or 0)
    pure_needs = int(assessment_counts.get("needs_data") or 0)
    needs = pure_needs + catalog_diff
    status = _provenance_aware_evidence_status(assessment_counts)

    parts = [
        f"Engineering evidence: {status} — {compatible} verified "
        f"{'match' if compatible == 1 else 'matches'}",
        f"{needs} {'field' if needs == 1 else 'fields'} need verification",
    ]
    summary = f"{parts[0]}, {parts[1]}"
    if listing:
        summary += (
            f"; {listing} catalog "
            f"{'agreement' if listing == 1 else 'agreements'} "
            "(Catalog values agree — fit unverified)"
        )
    if material:
        summary += (
            f"; {material} material "
            f"{'difference' if material == 1 else 'differences'}"
        )
    # Catalog diffs already fold into the need-verification total above — note
    # provenance once without restating a second numeric count.
    if catalog_diff:
        summary += "; catalog-reported differences remain fit unverified"
    return summary


def map_status_to_assessment(status: str) -> str:
    """Backward-compatible status→assessment map (no provenance context).

    Without source provenance, Different stays Needs verification — Material
    requires authoritative evidence via ``assess_compare_row``.
    """
    normalized = str(status or "").strip()
    folded = normalized.casefold()
    if normalized == "Match" or folded == FINDING_COMPATIBLE.casefold():
        return FINDING_COMPATIBLE
    if (
        normalized == "Listing agreement"
        or "listing agreement" in folded
        or folded
        in {
            FINDING_LISTING_AGREEMENT.casefold(),
            FINDING_LISTING_AGREEMENT_LEGACY.casefold(),
        }
    ):
        return FINDING_LISTING_AGREEMENT
    if normalized == "Conflicting" or "conflict" in folded:
        return FINDING_CONFLICTING
    if folded == FINDING_CATALOG_DIFFERENCE.casefold():
        return FINDING_CATALOG_DIFFERENCE
    if folded == FINDING_MATERIAL.casefold():
        return FINDING_MATERIAL
    if normalized == "Different":
        # No provenance available → do not claim Material difference.
        return FINDING_NEEDS_VERIFICATION
    return FINDING_NEEDS_VERIFICATION


def _field_retrieval_time(
    source_label: object,
    source_rows: list | None,
    part: Mapping[str, Any] | None = None,
) -> str:
    """Return a source timestamp only when it can be tied to the field source."""
    label = str(source_label or "").strip().casefold()
    part_data = dict(part or {})
    if not label or label in {"not stated", "none", "unknown"}:
        return ""
    if "catalog" in label:
        return str(part_data.get("retrieved_at") or "").strip()

    sources = [row for row in (source_rows or []) if isinstance(row, Mapping)]
    matches: list[Mapping[str, Any]] = []
    for row in sources:
        source_tokens = [
            str(row.get(key) or "").strip().casefold().replace("_", " ")
            for key in ("label", "name", "source_name", "source", "source_type", "url")
        ]
        if any(token and (token in label or label in token) for token in source_tokens):
            matches.append(row)
            continue
        if "datasheet" in label and any("datasheet" in token or "manufacturer" in token for token in source_tokens):
            matches.append(row)
        elif "product page" in label and any("product page" in token for token in source_tokens):
            matches.append(row)

    timestamps = {
        str(row.get("retrieved_at") or "").strip()
        for row in matches
        if str(row.get("retrieved_at") or "").strip()
    }
    return next(iter(timestamps)) if len(timestamps) == 1 else ""


def user_facing_compare_rows(
    rows: list | None,
    *,
    evidence_sources: Mapping[str, Any] | None = None,
    part_a_context: Mapping[str, Any] | None = None,
    part_b_context: Mapping[str, Any] | None = None,
) -> list[dict]:
    """Project comparison rows with per-field provenance for UI/API/exports."""
    from src.parametric_compare import classify_value_condition, engineering_test_condition

    projected: list[dict] = []
    evidence_by_side = evidence_sources if isinstance(evidence_sources, Mapping) else {}
    sources_a = list(evidence_by_side.get("part_a") or [])
    sources_b = list(evidence_by_side.get("part_b") or [])
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("Status") or row.get("Result") or "")
        part_a = row.get("Original", row.get("Part A", ""))
        part_b = row.get(
            "Candidate",
            row.get("Part B", row.get("Selected Alternative", "")),
        )
        source_a = (
            row.get("Part A source")
            or row.get("OriginalSource")
            or row.get("Original Source")
            or ""
        )
        source_b = (
            row.get("Part B source")
            or row.get("CandidateSource")
            or row.get("Candidate Source")
            or ""
        )
        class_a = row.get("Part A value class") or classify_value_condition(part_a)
        class_b = row.get("Part B value class") or classify_value_condition(part_b)
        condition_a = row.get("Part A test condition") or engineering_test_condition(part_a)
        condition_b = row.get("Part B test condition") or engineering_test_condition(part_b)
        test_condition = row.get("Test condition") or (
            f"Part A: {condition_a}; Part B: {condition_b}"
            if condition_a != "Not stated" or condition_b != "Not stated"
            else "Not stated"
        )
        item = {
            "Attribute": row.get("Attribute", ""),
            "Part A": part_a,
            "Part B": part_b,
            "Part A MPN": row.get("Part A MPN") or row.get("Original MPN") or "",
            "Part B MPN": row.get("Part B MPN") or row.get("Candidate MPN") or "",
            "Part A source": source_a or "Not stated",
            "Part B source": source_b or "Not stated",
            "Part A retrieved at": str(
                row.get("Part A retrieved at")
                or row.get("part_a_retrieved_at")
                or _field_retrieval_time(source_a, sources_a, part_a_context)
            ).strip(),
            "Part B retrieved at": str(
                row.get("Part B retrieved at")
                or row.get("part_b_retrieved_at")
                or _field_retrieval_time(source_b, sources_b, part_b_context)
            ).strip(),
            "Unit": row.get("Unit") or row.get("unit") or "",
            "Part A test condition": condition_a or "Not stated",
            "Part B test condition": condition_b or "Not stated",
            "Test condition": test_condition or "Not stated",
            "Part A value class": class_a,
            "Part B value class": class_b,
            "Assessment": assess_compare_row(
                status=status,
                class_a=class_a,
                class_b=class_b,
                condition_a=condition_a,
                condition_b=condition_b,
                source_a=source_a,
                source_b=source_b,
                value_a=part_a,
                value_b=part_b,
                field_name=row.get("Attribute") or row.get("Key"),
            ),
            "Evidence": customer_facing_evidence_text(row.get("Evidence", "")),
        }
        if row.get("FixtureRow"):
            item["FixtureRow"] = True
        projected.append(item)
    return projected


def public_part_card(part: Mapping[str, Any] | None, *, family: str = "") -> dict[str, Any]:
    """Customer-safe identity fields only (no provider diagnostics)."""
    data = dict(part or {})
    profile = get_family_profile(family or infer_family_id(data))
    mpn = str(
        data.get("manufacturer_part_number")
        or data.get("Manufacturer Part Number")
        or ""
    ).strip()
    datasheet = str(data.get("datasheet_url") or "").strip()
    detail = str(data.get("product_detail_url") or "").strip()
    identity_status = str(data.get("identity_status") or "").strip()
    identity_verified = bool(data.get("identity_verified"))
    requested_mfr = str(data.get("requested_manufacturer") or "").strip()
    resolved_mfr = str(
        data.get("resolved_manufacturer") or data.get("manufacturer") or ""
    ).strip()
    # Unresolved/ambiguous identity never exposes another brand as the part card.
    manufacturer = (
        ""
        if identity_status in {"unresolved", "ambiguous"}
        else str(data.get("manufacturer") or "").strip()
    )
    return {
        "mpn": mpn,
        "manufacturer": manufacturer,
        "description": str(data.get("description") or "").strip(),
        "family": profile.id,
        "family_display_name": profile.display_name,
        "image_url": normalize_supplier_image_url(
            data.get("image_url") or data.get("photo_url") or data.get("PhotoUrl")
        ),
        "package": str(data.get("package") or "").strip(),
        "lifecycle_status": str(data.get("lifecycle_status") or "Unknown").strip() or "Unknown",
        "lifecycle_evidence": list(data.get("lifecycle_evidence") or []),
        "lifecycle_conflict": bool(data.get("lifecycle_conflict")),
        "datasheet_url": datasheet if datasheet.startswith(("http://", "https://")) else "",
        "supplier_url": detail if detail.startswith(("http://", "https://")) else "",
        "found": bool(mpn) and identity_status not in {"unresolved", "ambiguous"},
        "requested_manufacturer": requested_mfr,
        "resolved_manufacturer": resolved_mfr,
        "identity_verified": identity_verified,
        "identity_status": identity_status
        or ("verified" if identity_verified else ("resolved" if manufacturer else "")),
        "retrieved_at": str(data.get("retrieved_at") or "").strip(),
        "identity_choices": list(data.get("identity_choices") or []),
        "identity_gap": str(data.get("identity_gap") or "").strip(),
    }


def resolve_comparison_family(part_a: Mapping[str, Any], part_b: Mapping[str, Any]) -> dict[str, Any]:
    """Choose the shared family profile used for attribute comparison."""
    family_a = infer_family_id(part_a)
    family_b = infer_family_id(part_b)
    general_family = get_family_profile("General").id
    if family_a == family_b:
        return {
            "family": family_a,
            "family_mismatch": False,
            "family_a": family_a,
            "family_b": family_b,
        }
    # General means the available text could not identify the family. It is
    # not affirmative evidence that the two components differ by family.
    if family_a == general_family and family_b != general_family:
        return {
            "family": family_b,
            "family_mismatch": False,
            "family_a": family_a,
            "family_b": family_b,
        }
    if family_b == general_family and family_a != general_family:
        return {
            "family": family_a,
            "family_mismatch": False,
            "family_a": family_a,
            "family_b": family_b,
        }
    return {
        "family": "General",
        "family_mismatch": True,
        "family_a": family_a,
        "family_b": family_b,
    }


def derive_overall_finding(
    *,
    matches: int,
    differences: int,
    needs_data: int,
    evidence_status: str,
    family_mismatch: bool,
    requires_pinout_for_dropin: bool,
    pinout_matched: bool,
    required_missing: int = 0,
    required_differences: int = 0,
) -> str:
    """Map engineering coverage to a clear customer finding. Never invent a match."""
    if family_mismatch:
        return FINDING_MATERIAL
    if differences > 0 or required_differences > 0:
        return FINDING_MATERIAL
    if requires_pinout_for_dropin and not pinout_matched:
        return FINDING_NEEDS_DATA
    if matches <= 0 or required_missing > 0:
        return FINDING_NEEDS_DATA
    # Required attributes matched and no material differences: compatible on what
    # is available. Optional gaps remain visible as Needs data in the matrix.
    if differences == 0 and matches > 0:
        return FINDING_COMPATIBLE
    status = str(evidence_status or "").strip().casefold()
    if status in {"incomplete"} or (matches <= 1 and needs_data >= 5):
        return FINDING_NEEDS_DATA
    return FINDING_NEEDS_DATA


def _pinout_matched(rows: list[dict]) -> bool:
    for row in rows or []:
        key = str(row.get("Key") or "")
        label = str(row.get("Attribute") or "").casefold()
        if key == "pinout" or "pinout" in label:
            return str(row.get("Status") or "") == "Match"
    return False


def _part_is_catalog_fixture(part: Mapping[str, Any] | None) -> bool:
    data = dict(part or {})
    for key in ("catalog_fixture", "evidence_fixture", "test_fixture"):
        if bool(data.get(key)):
            return True
    return False


def _fixture_label(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return text
    if text.casefold().startswith("[test fixture]"):
        return text
    if text.casefold() in {
        "not stated in retrieved evidence",
        "not available",
        "not found",
        "—",
        "-",
    }:
        return text
    if text.casefold().startswith("not stated in this "):
        return text
    return f"[Test fixture] {text}"


def _apply_fixture_labels(
    rows: list[dict],
    *,
    part_a: Mapping[str, Any],
    part_b: Mapping[str, Any],
    verified_a: bool = False,
    verified_b: bool = False,
) -> list[dict]:
    """Visibly mark catalog stub / synthetic supplier values used in tests."""
    del verified_a, verified_b  # kept for call-site compatibility
    label_a = _part_is_catalog_fixture(part_a)
    label_b = _part_is_catalog_fixture(part_b)
    if not label_a and not label_b:
        return list(rows or [])
    updated: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        current = dict(row)
        evidence_notes: list[str] = []
        fixture_used = False

        def _is_catalog_sourced(source_key: str, value: str) -> bool:
            source = str(current.get(source_key) or "").strip().casefold()
            if source == "evidence":
                return False
            if source == "catalog":
                return True
            # When no datasheet merge ran, catalog stubs have no OriginalSource tag.
            return bool(value) and not value.casefold().startswith("not stated")

        original = str(current.get("Original") or "").strip()
        if label_a and _is_catalog_sourced("OriginalSource", original):
            current["Original"] = _fixture_label(original)
            fixture_used = True
            evidence_notes.append(
                "Part A value is a [Test fixture] catalog/lifecycle stub, not live manufacturer evidence."
            )
        candidate = str(current.get("Candidate") or "").strip()
        if label_b and _is_catalog_sourced("CandidateSource", candidate):
            current["Candidate"] = _fixture_label(candidate)
            fixture_used = True
            evidence_notes.append(
                "Part B value is a [Test fixture] catalog/lifecycle stub, not live manufacturer evidence."
            )
        if fixture_used:
            current["FixtureRow"] = True
        if evidence_notes:
            existing = str(current.get("Evidence") or "").strip()
            current["Evidence"] = " ".join(
                part for part in (existing, *evidence_notes) if part
            ).strip()
        updated.append(current)
    return updated


def _fixture_kpi_summary(rows: list[dict]) -> dict[str, Any]:
    """Describe how [Test fixture] rows participate in visible KPI totals."""
    fixture_rows = [
        row for row in rows or []
        if isinstance(row, dict) and (
            bool(row.get("FixtureRow"))
            or "[test fixture]" in str(row.get("Original") or "").casefold()
            or "[test fixture]" in str(row.get("Candidate") or "").casefold()
            or "[test fixture]" in str(row.get("Part A") or "").casefold()
            or "[test fixture]" in str(row.get("Part B") or "").casefold()
        )
    ]
    by_status = {"Match": 0, "Different": 0, "Needs data": 0, "Conflicting": 0}
    labels: list[str] = []
    for row in fixture_rows:
        status = str(row.get("Status") or "Needs data")
        if status not in by_status:
            status = "Needs data"
        by_status[status] += 1
        label = str(row.get("Attribute") or "").strip()
        if label and label not in labels:
            labels.append(label)
    return {
        "fixture_row_count": len(fixture_rows),
        "fixture_attributes": labels,
        "contributes_to_kpi_totals": True,
        "compatible_from_fixtures": by_status["Match"],
        "material_difference_from_fixtures": by_status["Different"],
        "needs_data_from_fixtures": by_status["Needs data"],
        "conflicting_from_fixtures": by_status["Conflicting"],
        "note": (
            f"{len(fixture_rows)} matrix row(s) use [Test fixture] stubs "
            f"({', '.join(labels) or 'none'}). Those rows are included in the "
            "Compatible / Material difference / Needs validation / Conflicting "
            "KPI totals and are not live manufacturer evidence."
            if fixture_rows
            else "No [Test fixture] rows are present in this comparison."
        ),
    }


def document_from_uploaded_datasheet(
    file_bytes: bytes,
    *,
    filename: str = "",
    manufacturer: str = "",
    mpn: str = "",
) -> dict[str, Any]:
    """Build a Compare Parts evidence document from a normal PDF upload.

    Values are cited only after verify_datasheet_identity confirms the entered
    manufacturer and exact MPN appear in the extractable text.
    """
    from src.datasheet_qa import extract_uploaded_datasheet

    name = str(filename or "datasheet.pdf").strip() or "datasheet.pdf"
    extracted = extract_uploaded_datasheet(bytes(file_bytes or b""), filename=name)
    pages: list[dict[str, Any]] = []
    for page in extracted.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        entry = dict(page)
        entry.setdefault("document", name)
        pages.append(entry)
    available = bool(extracted.get("available")) and bool(pages)
    doc: dict[str, Any] = {
        "available": available,
        "pages": pages,
        "reason": str(extracted.get("reason") or ""),
        "source_name": f"Uploaded datasheet ({name})",
        "source_type": "uploaded_datasheet",
        "extraction_method": "uploaded_pdf_native_text",
        "source_url": f"upload://{name}",
        "final_url": f"upload://{name}",
        "filename": name,
        "state": "extracted" if available else "unavailable",
        "content_fingerprint": extracted.get("content_fingerprint") or "",
        "page_count": int(extracted.get("page_count") or 0),
        "byte_count": int(extracted.get("byte_count") or 0),
    }
    identity = verify_datasheet_identity(
        doc, manufacturer=str(manufacturer or "").strip(), mpn=str(mpn or "").strip()
    )
    if not available:
        status = "error"
        detail = str(extracted.get("reason") or "Upload could not be read.")
    elif identity.get("verified"):
        status = "available"
        named = f"{str(manufacturer or '').strip()} {str(mpn or '').strip()}".strip()
        detail = (
            f"Uploaded datasheet named {named}. Values may be cited from this document."
        )
    else:
        status = "not_found"
        detail = str(
            identity.get("reason")
            or "Uploaded datasheet did not verify the entered manufacturer and exact MPN."
        )
        detail = f"{detail} No values were taken from the upload."
    doc["upload_identity"] = identity
    doc["evidence_sources"] = [
        {
            "source": "upload",
            "source_type": "uploaded_datasheet",
            "url": f"upload://{name}",
            "status": status,
            "detail": detail,
            "identity_verified": bool(identity.get("verified")),
        }
    ]
    return doc


def summarize_exact_mpn_access_blockers(
    *,
    evidence_sources: Mapping[str, Any] | None,
    datasheet_identity: Mapping[str, Any] | None,
    mpn_a: str = "",
    mpn_b: str = "",
    manufacturer_a: str = "",
    manufacturer_b: str = "",
) -> dict[str, Any]:
    """Report remaining permitted-source blockers when exact-MPN evidence is missing."""
    sources_map = evidence_sources if isinstance(evidence_sources, Mapping) else {}
    identity_map = datasheet_identity if isinstance(datasheet_identity, Mapping) else {}
    digikey_lead = "https://www.digikey.com/en/products/detail/ohmite/RES10K/258353"
    permitted_paths = [
        {
            "provider": "DigiKey API",
            "integration": "integrations/digikey_client.py",
            "required_configuration": ["DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET"],
            "discovery_lead": digikey_lead,
            "note": (
                "Configure DigiKey OAuth client credentials in the product secrets "
                "store or environment. Public DigiKey HTML is HTTP 403-blocked and "
                "is never used. Do not paste secrets into chat."
            ),
        },
        {
            "provider": "Mouser API",
            "integration": "integrations/mouser_client.py",
            "required_configuration": ["MOUSER_API_KEY"],
            "note": (
                "Configure the Mouser API key in the product secrets store or "
                "environment when DigiKey is unavailable."
            ),
        },
        {
            "provider": "Newark / element14 API",
            "integration": "integrations/newark_client.py",
            "required_configuration": ["NEWARK_API_KEY"],
            "note": (
                "Configure the Newark/element14 API key in the product secrets store "
                "or environment when DigiKey is unavailable."
            ),
        },
        {
            "provider": "Exact-MPN datasheet upload",
            "path": "Compare Parts → Optional: upload exact-MPN datasheet",
            "required_configuration": [],
            "note": (
                "Upload a text-based PDF through the Compare Parts upload control. "
                "Values are shown only after the file names the entered manufacturer "
                "and exact MPN."
            ),
        },
    ]
    blockers: list[dict[str, Any]] = []
    unverified: list[str] = []
    for side, mpn, manufacturer in (
        ("part_a", mpn_a, manufacturer_a),
        ("part_b", mpn_b, manufacturer_b),
    ):
        identity = identity_map.get(side) if isinstance(identity_map.get(side), Mapping) else {}
        if identity.get("verified"):
            continue
        token = str(mpn or "").strip()
        if token:
            unverified.append(token)
        side_sources = list(sources_map.get(side) or [])
        digikey_api = next(
            (
                row
                for row in side_sources
                if isinstance(row, Mapping)
                and row.get("source_type") == "authorized_distributor_api_lookup"
                and str(row.get("source") or "") == "DigiKey"
            ),
            None,
        )
        if isinstance(digikey_api, Mapping) and digikey_api.get("status") == "not_configured":
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "DigiKey API",
                    "status": "not_configured",
                    "required_configuration": [
                        "DIGIKEY_CLIENT_ID",
                        "DIGIKEY_CLIENT_SECRET",
                    ],
                    "detail": str(digikey_api.get("detail") or ""),
                    "discovery_lead": digikey_lead if token.upper() == "RES10K" else "",
                }
            )
        upload_row = next(
            (
                row
                for row in side_sources
                if isinstance(row, Mapping)
                and row.get("source_type") == "uploaded_datasheet"
            ),
            None,
        )
        if upload_row is None:
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "Exact-MPN datasheet upload",
                    "status": "not_provided",
                    "required_configuration": [],
                    "detail": (
                        "No exact-MPN datasheet was uploaded for this part. Use "
                        "Compare Parts → Optional: upload exact-MPN datasheet when "
                        "authorized APIs are unavailable."
                    ),
                }
            )
        elif not upload_row.get("identity_verified"):
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "Exact-MPN datasheet upload",
                    "status": str(upload_row.get("status") or "not_found"),
                    "required_configuration": [],
                    "detail": str(upload_row.get("detail") or ""),
                }
            )
        arrow_rows = [
            row
            for row in side_sources
            if isinstance(row, Mapping)
            and str(row.get("source_type") or "") == "arrow_authorized_product_page"
        ]
        galco_rows = [
            row
            for row in side_sources
            if isinstance(row, Mapping)
            and str(row.get("source_type") or "") == "galco_authorized_product_page"
        ]
        rs_rows = [
            row
            for row in side_sources
            if isinstance(row, Mapping)
            and str(row.get("source_type") or "") == "rs_group_authorized_product_page"
        ]
        for row in rs_rows:
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "RS Group authorized product page",
                    "status": str(row.get("status") or ""),
                    "required_configuration": [],
                    "detail": str(row.get("detail") or ""),
                    "url": str(row.get("url") or ""),
                    "retrieved_at": str(row.get("retrieved_at") or ""),
                }
            )
        for row in arrow_rows:
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "Arrow authorized product page",
                    "status": str(row.get("status") or ""),
                    "required_configuration": [],
                    "detail": str(row.get("detail") or ""),
                    "url": str(row.get("url") or ""),
                    "retrieved_at": str(row.get("retrieved_at") or ""),
                }
            )
        for row in galco_rows:
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "Galco authorized product page",
                    "status": str(row.get("status") or ""),
                    "required_configuration": [],
                    "detail": str(row.get("detail") or ""),
                    "url": str(row.get("url") or ""),
                    "retrieved_at": str(row.get("retrieved_at") or ""),
                }
            )
        if token.upper() == "RES10K" and not identity.get("verified"):
            maker = str(manufacturer or "Ohmite").strip() or "Ohmite"
            arrow_status = next((str(row.get("status") or "") for row in arrow_rows), "")
            galco_status = next((str(row.get("status") or "") for row in galco_rows), "")
            rs_status = next((str(row.get("status") or "") for row in rs_rows), "")
            blockers.append(
                {
                    "mpn": token,
                    "side": side,
                    "provider": "manufacturer_or_authorized_distributor",
                    "status": "unverified",
                    "required_configuration": [
                        "DIGIKEY_CLIENT_ID",
                        "DIGIKEY_CLIENT_SECRET",
                    ],
                    "detail": (
                        "RES10K remains unverified after authorized-distributor page "
                        f"probes (RS Group status={rs_status or 'not_probed'}; "
                        f"Arrow status={arrow_status or 'not_probed'}; "
                        f"Galco status={galco_status or 'not_probed'}). DigiKey public "
                        "HTML is HTTP 403-blocked (not used). Configure "
                        "DIGIKEY_CLIENT_ID and DIGIKEY_CLIENT_SECRET in the product "
                        "secrets store, or upload an exact-MPN datasheet that names "
                        f"{maker} and RES10K — only after these page-access blockers."
                    ),
                    "discovery_lead": digikey_lead,
                }
            )
    # Prefer authorized distributor product pages ahead of API/upload fallbacks.
    permitted_paths = [
        {
            "provider": "RS Group authorized product page",
            "url": "https://uk.rs-online.com/web/p/potentiometers/70585847",
            "stock_number": "70585847",
            "required_configuration": [],
            "note": (
                "Ohmite-authorized RS Group exact-MPN product detail. Search/stock "
                "listings are discovery leads only. Values require retrieved detail "
                "HTML naming Ohmite and RES10K. HTTP 403 bodies are never used."
            ),
        },
        {
            "provider": "Arrow authorized product page",
            "url": "https://www.arrow.com/en/products/res10k/ohmite",
            "required_configuration": [],
            "note": (
                "Ohmite-authorized Arrow exact-MPN page. Values are cited only when "
                "the retrieved HTML names Ohmite and RES10K. Timeouts fail closed."
            ),
        },
        {
            "provider": "Galco authorized product page",
            "url": "https://www.galco.com/buy/Ohmite/RES10K",
            "required_configuration": [],
            "note": (
                "Ohmite-authorized Galco product probe. Cloudflare / HTTP 403 bodies "
                "are never used as evidence."
            ),
        },
        *permitted_paths,
    ]
    return {
        "unverified_mpns": unverified,
        "blockers": blockers,
        "permitted_paths": permitted_paths,
    }


def _comparison_source_url_key(value: Any) -> str:
    return str(value or "").strip().split("#", 1)[0].casefold()


def _comparison_document(
    part: Mapping[str, Any],
    explicit: Mapping[str, Any] | None,
    *,
    extract_linked: bool,
    mpn: str = "",
) -> dict[str, Any] | None:
    """Use attached evidence, or search manufacturer/distributor sources when asked."""
    requested_mpn = str(
        mpn
        or part.get("manufacturer_part_number")
        or part.get("Manufacturer Part Number")
        or ""
    ).strip()
    manufacturer = str(part.get("manufacturer") or part.get("requested_manufacturer") or "").strip()
    linked_datasheet_url = str(part.get("datasheet_url") or "").strip()

    explicit_doc: dict[str, Any] | None = None
    if isinstance(explicit, Mapping):
        explicit_doc = dict(explicit)
        identity = verify_datasheet_identity(
            explicit_doc, manufacturer=manufacturer, mpn=requested_mpn
        )
        if identity.get("verified") or not extract_linked:
            explicit_doc.setdefault("evidence_sources", [])
            return explicit_doc

    embedded = part.get("datasheet_document")
    if isinstance(embedded, Mapping) and explicit_doc is None:
        return dict(embedded)
    if not extract_linked:
        return explicit_doc

    from src.compare_evidence_search import gather_part_evidence

    # Reuse Phase-A supplier listing fields when DigiKey already verified the MPN.
    evidence = gather_part_evidence(
        mpn=requested_mpn,
        manufacturer=manufacturer,
        datasheet_url=linked_datasheet_url,
        product_detail_url=str(
            part.get("product_detail_url")
            or part.get("supplier_url")
            or part.get("Product URL")
            or ""
        ).strip(),
        probe_distributor_pages=True,
        supplier_record=part if isinstance(part, dict) or hasattr(part, "get") else None,
    )
    sources = list(evidence.get("sources") or [])
    if explicit_doc is not None:
        sources = list(explicit_doc.get("evidence_sources") or []) + sources
    verified = list(evidence.get("verified_documents") or [])
    if verified:
        # Prefer an exact-MPN verified PDF when one exists. For the ATF16V8B
        # family only, a verified exact-part product record may bind its own
        # linked family datasheet when that PDF names the series but omits the
        # orderable package/speed suffix.
        verified_pdfs = [
            document
            for document in verified
            if str(document.get("source_type") or "") in {
                "manufacturer_pdf", "datasheet_pdf", "uploaded_datasheet"
            }
            and bool(document.get("pages"))
        ]
        verified_exact_part_records = [
            document
            for document in verified
            if is_verified_exact_part_record_source(document.get("source_type"))
        ]
        linked_family_pdf = None
        if (
            not verified_pdfs
            and verified_exact_part_records
            and requested_mpn
        ):
            # A part record may not carry its own datasheet_url even when the
            # evidence search found a family PDF linked from that exact product
            # record. Consider only available linked-datasheet source rows from
            # this exact MPN/manufacturer evidence search.
            linked_urls = (
                {_comparison_source_url_key(linked_datasheet_url)}
                if linked_datasheet_url
                else set()
            )
            linked_urls.update(
                _comparison_source_url_key(source.get("url"))
                for source in sources
                if isinstance(source, Mapping)
                and source.get("source_type") in {"manufacturer_or_supplier_datasheet", "manufacturer_pdf"}
                and source.get("status") == "available"
            )
            linked_pdf_document_found = False
            for document in evidence.get("documents") or []:
                if not isinstance(document, Mapping) or str(document.get("source_type") or "") not in {
                    "manufacturer_pdf", "datasheet_pdf"
                }:
                    continue
                document_url = _comparison_source_url_key(
                    document.get("final_url") or document.get("source_url")
                )
                if not document_url or document_url not in linked_urls:
                    continue
                linked_pdf_document_found = True
                family_binding = atf16v8b_family_identity_binding(
                    document,
                    manufacturer=manufacturer,
                    mpn=requested_mpn,
                )
                if not family_binding:
                    continue
                exact_part_record = verified_exact_part_records[0]
                linked_family_pdf = dict(document)
                linked_family_pdf["identity_binding"] = {
                    **family_binding,
                    "exact_part_source_verified": True,
                    "exact_part_source_type": str(exact_part_record.get("source_type") or ""),
                    "exact_part_source_url": str(
                        exact_part_record.get("final_url")
                        or exact_part_record.get("source_url")
                        or ""
                    ),
                    "linked_url": str(
                        document.get("final_url") or document.get("source_url") or ""
                    ),
                }
                break

            # Some supplier records expose a linked PDF URL but the evidence
            # gatherer returns only the exact product record in documents.
            # Fetch that linked URL so the comparison can parse the source.
            if linked_family_pdf is None and not linked_pdf_document_found and linked_urls:
                from src.datasheet_comparison import extract_datasheet_text

                exact_part_record = verified_exact_part_records[0]
                linked_url_candidates = []
                if linked_datasheet_url:
                    linked_url_candidates.append(linked_datasheet_url)
                linked_url_candidates.extend(
                    str(source.get("url") or "").strip()
                    for source in sources
                    if isinstance(source, Mapping)
                    and source.get("source_type") == "manufacturer_or_supplier_datasheet"
                    and source.get("status") == "available"
                    and source.get("url")
                )
                seen_linked_urls: set[str] = set()
                for linked_url in linked_url_candidates:
                    linked_key = _comparison_source_url_key(linked_url)
                    if not linked_key or linked_key not in linked_urls or linked_key in seen_linked_urls:
                        continue
                    seen_linked_urls.add(linked_key)
                    try:
                        document = extract_datasheet_text(linked_url)
                    except Exception:  # noqa: BLE001
                        continue
                    if not isinstance(document, Mapping) or not document.get("available") or not document.get("pages"):
                        continue
                    linked_document = dict(document)
                    linked_document.setdefault("source_name", "Linked manufacturer datasheet")
                    linked_document["source_type"] = "datasheet_pdf"
                    linked_document.setdefault("source_url", linked_url)
                    linked_document.setdefault("final_url", linked_url)
                    if verify_datasheet_identity(
                        linked_document, manufacturer=manufacturer, mpn=requested_mpn
                    ).get("verified"):
                        linked_family_pdf = linked_document
                        break
                    family_binding = atf16v8b_family_identity_binding(
                        linked_document,
                        manufacturer=manufacturer,
                        mpn=requested_mpn,
                    )
                    if not family_binding:
                        continue
                    linked_family_pdf = linked_document
                    linked_family_pdf["identity_binding"] = {
                        **family_binding,
                        "exact_part_source_verified": True,
                        "exact_part_source_type": str(exact_part_record.get("source_type") or ""),
                        "exact_part_source_url": str(
                            exact_part_record.get("final_url")
                            or exact_part_record.get("source_url")
                            or ""
                        ),
                        "linked_url": str(
                            linked_document.get("final_url")
                            or linked_document.get("source_url")
                            or linked_url
                        ),
                    }
                    break
        chosen = dict(verified_pdfs[0] if verified_pdfs else linked_family_pdf or verified[0])
        chosen["evidence_sources"] = sources
        chosen["evidence_search"] = {
            "verified_document_count": len(verified),
            "document_count": len(evidence.get("documents") or []),
        }
        chosen.setdefault("state", "extracted")
        return chosen

    if explicit_doc is not None:
        # Keep the upload attached for diagnostics, but do not treat it as verified.
        explicit_doc["evidence_sources"] = sources
        explicit_doc["evidence_search"] = {
            "verified_document_count": 0,
            "document_count": len(evidence.get("documents") or []),
        }
        return explicit_doc

    primary = evidence.get("primary_document")
    if isinstance(primary, Mapping):
        chosen = dict(primary)
        chosen["evidence_sources"] = sources
        chosen["evidence_search"] = {
            "verified_document_count": 0,
            "document_count": len(evidence.get("documents") or []),
        }
        chosen.setdefault(
            "state",
            "extracted" if chosen.get("pages") else "unavailable",
        )
        return chosen

    url = str(part.get("datasheet_url") or "").strip()
    return {
        "available": False,
        "pages": [],
        "reason": "No manufacturer or authorized distributor source verified this exact MPN.",
        "state": "unavailable",
        "final_url": url,
        "evidence_sources": sources,
        "evidence_search": {"verified_document_count": 0, "document_count": 0},
    }


def _part_for_verified_datasheet(
    part: Mapping[str, Any],
    document: Mapping[str, Any] | None,
    *,
    mpn: str,
) -> dict[str, Any]:
    """Let a verified datasheet identify the family when the catalog description does not."""
    updated = dict(part)
    if not isinstance(document, Mapping):
        return updated
    identity = verify_datasheet_identity(
        document,
        manufacturer=str(updated.get("manufacturer") or updated.get("requested_manufacturer") or ""),
        mpn=mpn or str(updated.get("manufacturer_part_number") or ""),
    )
    if not identity["verified"]:
        return updated
    identified = family_for_datasheet_review(updated, document)
    if identified == "General electronic component":
        return updated
    if infer_family_id(updated) == "General electronic component":
        updated["description"] = (
            f"{updated.get('description') or ''} {get_family_profile(identified).display_name}"
        ).strip()
    return updated


def _expected_package_for_dimension_evidence(
    part: Mapping[str, Any],
    rows: list[Mapping[str, Any]],
    *,
    value_column: str,
) -> str:
    """Use the resolved Package comparison value when the lookup record omits it."""
    for row in rows:
        if not isinstance(row, Mapping) or str(row.get("Key") or "").casefold() != "package":
            continue
        value = str(row.get(value_column) or "").strip()
        if value.casefold() not in {
            "",
            "not available",
            "not stated",
            "not stated in this datasheet",
            "not stated in retrieved evidence",
            "unknown",
            "n/a",
        }:
            return value
    return str(part.get("package") or "").strip()


def _datasheet_extraction_coverage(
    document: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Return machine-readable PDF text coverage and a customer-facing summary."""
    data = dict(document) if isinstance(document, Mapping) else {}
    pages = data.get("pages")
    if not isinstance(pages, (list, tuple)):
        pages = []

    def optional_int(key: str) -> int | None:
        value = data.get(key)
        if value in (None, ""):
            return None
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return None

    text_page_count = optional_int("text_page_count")
    if text_page_count is None:
        text_page_count = optional_int("page_count")
    if text_page_count is None:
        text_page_count = len(pages)

    coverage_metadata_keys = (
        "document_page_count",
        "pages_examined",
        "page_cap_applied",
        "text_truncated",
        "image_only_page_count",
        "search_complete",
    )
    return {
        "document_retrieved": bool(data),
        "text_available": bool(data.get("available")),
        "text_page_count": text_page_count,
        "document_page_count": optional_int("document_page_count"),
        "pages_examined": optional_int("pages_examined"),
        "page_cap_applied": data.get("page_cap_applied"),
        "text_truncated": data.get("text_truncated"),
        "image_only_page_count": optional_int("image_only_page_count"),
        "search_complete": data.get("search_complete"),
        "extraction_method": str(
            data.get("extraction_method")
            or ("native_pdf_text" if data.get("available") else "none")
        ),
        "ocr_supported": bool(data.get("ocr_supported", False)),
        "coverage_metadata_complete": all(key in data for key in coverage_metadata_keys),
        "summary": datasheet_extraction_summary(data if data else None),
    }


def build_parts_comparison(
    part_a: Mapping[str, Any],
    part_b: Mapping[str, Any],
    *,
    part_a_mpn: str = "",
    part_b_mpn: str = "",
    datasheet_a: Mapping[str, Any] | None = None,
    datasheet_b: Mapping[str, Any] | None = None,
    extract_linked_datasheets: bool = False,
) -> dict[str, Any]:
    """Build a neutral family-aware comparison between two retrieved parts."""
    mpn_a = part_a_mpn or str(part_a.get("manufacturer_part_number") or "")
    mpn_b = part_b_mpn or str(part_b.get("manufacturer_part_number") or "")
    document_inputs = (
        (part_a, datasheet_a, mpn_a),
        (part_b, datasheet_b, mpn_b),
    )
    if extract_linked_datasheets:
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="compare-part-document"
        ) as executor:
            documents = list(
                executor.map(
                    lambda item: _comparison_document(
                        item[0],
                        item[1],
                        extract_linked=True,
                        mpn=item[2],
                    ),
                    document_inputs,
                )
            )
        document_a, document_b = documents
    else:
        document_a = _comparison_document(
            part_a, datasheet_a, extract_linked=False, mpn=mpn_a
        )
        document_b = _comparison_document(
            part_b, datasheet_b, extract_linked=False, mpn=mpn_b
        )
    part_a = _part_for_verified_datasheet(part_a, document_a, mpn=mpn_a)
    part_b = _part_for_verified_datasheet(part_b, document_b, mpn=mpn_b)
    family_meta = resolve_comparison_family(part_a, part_b)
    family = str(family_meta["family"])
    profile = get_family_profile(family)

    # Force family used by datasheet comparison by tagging Part A when families align
    # through General fallback; build_datasheet_comparison infers from Part A.
    part_a_for_compare = dict(part_a)
    if (
        not family_meta["family_mismatch"]
        and infer_family_id(part_a_for_compare) == get_family_profile("General").id
    ):
        part_a_for_compare["description"] = (
            f"{part_a_for_compare.get('description') or ''} {profile.display_name}"
        ).strip()

    comparison = build_datasheet_comparison(dict(part_a_for_compare), dict(part_b))
    if family_meta["family_mismatch"]:
        # Re-run on General so only shared mechanical fields are compared.
        from src.component_family_profiles import comparison_fields
        from src.parametric_compare import compare_field_values

        fields = comparison_fields(get_family_profile("General"))
        rows: list[dict] = []
        counts = {
            "Match": 0,
            "Listing agreement": 0,
            "Different": 0,
            "Needs data": 0,
            "Conflicting": 0,
        }
        for spec in fields:
            a_val = str(part_a.get(spec.key) or "").strip()
            b_val = str(part_b.get(spec.key) or "").strip()
            if spec.key == "pin_count":
                from integrations.pin_count import effective_pin_count

                a_count = effective_pin_count(part_a)
                b_count = effective_pin_count(part_b)
                a_val = str(a_count) if a_count > 0 else ""
                b_val = str(b_count) if b_count > 0 else ""
            status, note = compare_field_values(a_val, b_val, spec)
            # Family-mismatch path is catalog-only; package/pin/lifecycle
            # listing agreement must never become Compatible Match.
            if (
                status == "Match"
                and a_val
                and b_val
                and spec.key in {"package", "pin_count", "lifecycle_status"}
            ):
                status = "Listing agreement"
                note = (
                    "Supplier listings agree on this attribute, but exact-part manufacturer "
                    "documents were not verified for both sides; treat as listing agreement only."
                )
            if status not in counts:
                status = "Needs data"
            counts[status] += 1
            rows.append(
                {
                    "Attribute": spec.label,
                    "Key": spec.key,
                    "Required": bool(spec.required),
                    "CompareMode": spec.compare,
                    "ValueRole": spec.value_role,
                    "Original": a_val or "Not available",
                    "Candidate": b_val or "Not available",
                    "Status": status,
                    "Evidence": note,
                }
            )
        # Leading family-mismatch row is explicit and never inferred as a match.
        rows.insert(
            0,
            {
                "Attribute": "Component family",
                "Key": "family",
                "Required": True,
                "CompareMode": "exact",
                "ValueRole": "identity",
                "Original": get_family_profile(family_meta["family_a"]).display_name,
                "Candidate": get_family_profile(family_meta["family_b"]).display_name,
                "Status": "Different",
                "Evidence": (
                    "Part A and Part B resolve to different component families; "
                    "family-specific electrical attributes are not compared as equivalents."
                ),
            }
        )
        counts["Different"] += 1
        comparison = {
            "family": "General",
            "family_display_name": get_family_profile("General").display_name,
            "scoring_mode": get_family_profile("General").scoring_mode,
            "requires_pinout_for_dropin": False,
            "rows": rows,
            "counts": counts,
        }

    rows = list(comparison.get("rows") or [])
    rows, datasheet_identity, review_warnings = merge_verified_datasheet_rows(
        rows,
        family=str(comparison.get("family") or family),
        document_a=document_a,
        document_b=document_b,
        manufacturer_a=str(part_a.get("manufacturer") or part_a.get("requested_manufacturer") or ""),
        manufacturer_b=str(part_b.get("manufacturer") or part_b.get("requested_manufacturer") or ""),
        mpn_a=mpn_a,
        mpn_b=mpn_b,
    )
    rows = _apply_fixture_labels(
        rows,
        part_a=part_a,
        part_b=part_b,
        verified_a=bool((datasheet_identity.get("part_a") or {}).get("verified")),
        verified_b=bool((datasheet_identity.get("part_b") or {}).get("verified")),
    )
    counts = {
        "Match": 0,
        "Listing agreement": 0,
        "Different": 0,
        "Needs data": 0,
        "Conflicting": 0,
    }
    for row in rows:
        status = str(row.get("Status") or "Needs data")
        if status not in counts:
            # Unknown labels stay Needs data; Listing agreement is tracked.
            if "listing agreement" in status.casefold():
                status = "Listing agreement"
            else:
                status = "Needs data"
        counts[status] += 1
    confidence = engineering_confidence_from_rows(
        rows,
        requires_pinout_for_dropin=bool(comparison.get("requires_pinout_for_dropin")),
    )
    assessment = build_engineering_evidence_assessment(
        counts,
        comparison_rows=rows,
        family=str(comparison.get("family") or family),
    )
    finding = derive_overall_finding(
        matches=int(confidence.get("matches") or 0),
        differences=int(confidence.get("differences") or 0),
        needs_data=int(confidence.get("needs_data") or 0),
        evidence_status=str(confidence.get("engineering_evidence_status") or ""),
        family_mismatch=bool(family_meta["family_mismatch"]),
        requires_pinout_for_dropin=bool(comparison.get("requires_pinout_for_dropin")),
        pinout_matched=_pinout_matched(rows),
        required_missing=int(confidence.get("required_missing") or 0),
        required_differences=int(confidence.get("required_differences") or 0),
    )

    card_a = public_part_card(part_a, family=str(family_meta["family_a"]))
    card_b = public_part_card(part_b, family=str(family_meta["family_b"]))
    if part_a_mpn and not card_a["mpn"]:
        card_a["mpn"] = _normalize_mpn(part_a_mpn)
    if part_b_mpn and not card_b["mpn"]:
        card_b["mpn"] = _normalize_mpn(part_b_mpn)
    if _part_is_catalog_fixture(part_a):
        card_a["lifecycle_status"] = _fixture_label(card_a.get("lifecycle_status"))
        card_a["catalog_fixture"] = True
    if _part_is_catalog_fixture(part_b):
        card_b["lifecycle_status"] = _fixture_label(card_b.get("lifecycle_status"))
        card_b["catalog_fixture"] = True

    evidence_sources = {
        "part_a": list((document_a or {}).get("evidence_sources") or []),
        "part_b": list((document_b or {}).get("evidence_sources") or []),
    }
    fixture_kpi = _fixture_kpi_summary(rows)
    verified_a = bool((datasheet_identity.get("part_a") or {}).get("verified"))
    verified_b = bool((datasheet_identity.get("part_b") or {}).get("verified"))
    package_dimension_a = (
        extract_datasheet_dimension_evidence(
            document_a,
            expected_package=_expected_package_for_dimension_evidence(
                part_a, rows, value_column="Original"
            ),
        )
        if verified_a else []
    )
    package_dimension_b = (
        extract_datasheet_dimension_evidence(
            document_b,
            expected_package=_expected_package_for_dimension_evidence(
                part_b, rows, value_column="Candidate"
            ),
        )
        if verified_b else []
    )
    package_dimension_conflicts = compare_datasheet_dimension_evidence(
        package_dimension_a, package_dimension_b
    )
    asymmetry_note = ""
    if verified_b and not verified_a:
        asymmetry_note = (
            "One-sided evidence: Part B has manufacturer-verified values; "
            "Part A does not. Rows with Part B values and empty Part A remain Needs validation."
        )
    elif verified_a and not verified_b:
        asymmetry_note = (
            "One-sided evidence: Part A has manufacturer-verified values; "
            "Part B does not. Rows with Part A values and empty Part B remain Needs validation."
        )

    user_rows = user_facing_compare_rows(
        rows,
        evidence_sources=evidence_sources,
        part_a_context=part_a,
        part_b_context=part_b,
    )
    # Customer-facing counts/summary come from provenance-aware Assessments.
    # Raw Status Match/Different/Needs data stay in count_aliases for internals.
    assessment_counts = {
        "compatible": 0,
        "listing_agreement": 0,
        "material_difference": 0,
        "catalog_difference": 0,
        "needs_data": 0,
        "conflicting": 0,
    }
    for row in user_rows:
        label = str(row.get("Assessment") or "").strip()
        if label == FINDING_COMPATIBLE:
            assessment_counts["compatible"] += 1
        elif label == FINDING_LISTING_AGREEMENT:
            assessment_counts["listing_agreement"] += 1
        elif label == FINDING_MATERIAL:
            assessment_counts["material_difference"] += 1
        elif label == FINDING_CATALOG_DIFFERENCE:
            assessment_counts["catalog_difference"] += 1
        elif label == FINDING_CONFLICTING:
            assessment_counts["conflicting"] += 1
        else:
            assessment_counts["needs_data"] += 1

    raw_evidence_status = str(
        assessment.get("engineering_evidence_status")
        or confidence.get("engineering_evidence_status")
        or ""
    )
    provenance_status = _provenance_aware_evidence_status(assessment_counts)
    provenance_summary = _provenance_aware_evidence_summary(assessment_counts)
    customer_counts = _customer_counts_from_assessments(assessment_counts)
    # Overall finding must not outrank honest row assessments. Catalog-only or
    # unknown-evidence rows never mint a Compatible fit verdict. Material is
    # kept only when a row assessment truly carries authoritative evidence.
    if user_rows:
        row_assessments = {
            str(row.get("Assessment") or "").strip() for row in user_rows
        }
        if finding == FINDING_COMPATIBLE and FINDING_COMPATIBLE not in row_assessments:
            if FINDING_MATERIAL in row_assessments:
                finding = FINDING_MATERIAL
            elif FINDING_LISTING_AGREEMENT in row_assessments:
                finding = FINDING_LISTING_AGREEMENT
            elif FINDING_CATALOG_DIFFERENCE in row_assessments:
                finding = FINDING_NEEDS_VERIFICATION
            else:
                finding = FINDING_NEEDS_VERIFICATION
        elif (
            finding == FINDING_MATERIAL
            and FINDING_MATERIAL not in row_assessments
            and not bool(family_meta["family_mismatch"])
        ):
            # Cross-family stays Material from derive_overall_finding. Catalog-only
            # parametric diffs demote to Needs verification / listing agreement.
            if FINDING_CATALOG_DIFFERENCE in row_assessments:
                finding = FINDING_NEEDS_VERIFICATION
            elif FINDING_LISTING_AGREEMENT in row_assessments:
                finding = FINDING_LISTING_AGREEMENT
            else:
                finding = FINDING_NEEDS_VERIFICATION
    notes = [
        "Engineering compatibility is separate from any supplier substitute relationship.",
        "Missing attributes stay missing; Cadivor does not infer a match.",
        "Values are used only when a retrieved source names the entered manufacturer and exact MPN.",
        fixture_kpi["note"],
        (
            "Synthetic [Test fixture] markers are applied only when a part record "
            "explicitly sets catalog_fixture/evidence_fixture. The production "
            "lookup_part_for_compare path strips those flags and clears fixture "
            "Mounting/Lifecycle values, so stubs cannot enter the normal "
            "supplier-evidence path as live catalog data."
        ),
    ]
    if asymmetry_note:
        notes.append(asymmetry_note)
    access_blockers = summarize_exact_mpn_access_blockers(
        evidence_sources=evidence_sources,
        datasheet_identity=datasheet_identity,
        mpn_a=mpn_a,
        mpn_b=mpn_b,
        manufacturer_a=str(part_a.get("manufacturer") or part_a.get("requested_manufacturer") or ""),
        manufacturer_b=str(part_b.get("manufacturer") or part_b.get("requested_manufacturer") or ""),
    )
    if access_blockers.get("unverified_mpns"):
        notes.append(
            "Exact-MPN values stay unverified until a permitted manufacturer page, "
            "authorized-distributor API, or identity-verified upload cites them. "
            "See access_blockers for the remaining configuration path."
        )
    return {
        "part_a": card_a,
        "part_b": card_b,
        "family": str(comparison.get("family") or family),
        "family_display_name": str(
            comparison.get("family_display_name")
            or get_family_profile(family).display_name
        ),
        "family_mismatch": bool(family_meta["family_mismatch"]),
        "finding": finding,
        # Provenance-aware customer summary/status; raw parametric text/status
        # remain available via *_raw / internal_status_counts for diagnostics.
        "engineering_evidence_summary": provenance_summary
        or assessment.get("engineering_evidence_summary", ""),
        "engineering_evidence_summary_raw": assessment.get(
            "engineering_evidence_summary", ""
        ),
        "engineering_evidence_status": provenance_status,
        "engineering_evidence_status_raw": raw_evidence_status,
        # Additive Assessment buckets. catalog_difference lives under breakdown.
        "counts": customer_counts,
        # Raw internal Status buckets (Match/Different/…) preserved for ranking.
        "count_aliases": {
            "Match": int(counts.get("Match") or 0),
            "Listing agreement": int(counts.get("Listing agreement") or 0),
            "Different": int(counts.get("Different") or 0),
            "Needs data": int(counts.get("Needs data") or 0),
            "Conflicting": int(counts.get("Conflicting") or 0),
        },
        "internal_status_counts": {
            "Match": int(counts.get("Match") or 0),
            "Listing agreement": int(counts.get("Listing agreement") or 0),
            "Different": int(counts.get("Different") or 0),
            "Needs data": int(counts.get("Needs data") or 0),
            "Conflicting": int(counts.get("Conflicting") or 0),
        },
        "rows": user_rows,
        "diagnostic_rows": diagnostic_comparison_rows(rows),
        "datasheet_identity": datasheet_identity,
        "datasheet_extraction_coverage": {
            "part_a": _datasheet_extraction_coverage(document_a),
            "part_b": _datasheet_extraction_coverage(document_b),
        },
        "evidence_sources": evidence_sources,
        "package_dimension_evidence": {
            "part_a": package_dimension_a,
            "part_b": package_dimension_b,
            "conflicts": package_dimension_conflicts,
        },
        "access_blockers": access_blockers,
        "review_warnings": review_warnings,
        "fixture_kpi": fixture_kpi,
        "evidence_asymmetry_note": asymmetry_note,
        "fixture_production_isolation": {
            "production_lookup_strips_fixture_flags": True,
            "production_lookup_clears_fixture_mounting_lifecycle": True,
            "fixture_flags": list(_PRODUCTION_FIXTURE_KEYS),
            "fixture_value_fields": list(_PRODUCTION_FIXTURE_VALUE_FIELDS),
            "note": (
                "Mounting and Lifecycle [Test fixture] stubs contribute to visible "
                "KPI totals only when explicitly flagged on in-process test parts. "
                "lookup_part_for_compare strips fixture flags and clears fixture "
                "Mounting/Lifecycle values so synthetic stubs cannot enter the "
                "normal production evidence path as unlabeled catalog data."
            ),
        },
        "supplier_substitute_claim": False,
        "notes": notes,
    }


_PRODUCTION_FIXTURE_KEYS = (
    "catalog_fixture",
    "evidence_fixture",
    "test_fixture",
    "FixtureRow",
)

# Mounting / lifecycle stubs used by evidence scripts. If a production lookup
# payload arrives already marked as a test fixture, clear these fields entirely—
# stripping the marker keys alone would still let synthetic values look like
# live supplier catalog evidence.
_PRODUCTION_FIXTURE_VALUE_FIELDS = (
    "mounting_style",
    "Mounting Style",
    "Mounting",
    "mounting",
    "lifecycle_status",
    "Lifecycle",
    "lifecycle",
    "lifecycle_evidence",
    "lifecycle_conflict",
)


def _value_has_fixture_prefix(value: object) -> bool:
    return str(value or "").strip().casefold().startswith("[test fixture]")


def _part_arrived_as_test_fixture(part: Mapping[str, Any] | None) -> bool:
    data = dict(part or {})
    if any(bool(data.get(key)) for key in ("catalog_fixture", "evidence_fixture", "test_fixture")):
        return True
    for key in _PRODUCTION_FIXTURE_VALUE_FIELDS:
        if _value_has_fixture_prefix(data.get(key)):
            return True
    return False


def _sanitize_production_lookup_part(part: Mapping[str, Any] | None) -> dict[str, Any]:
    """Block synthetic fixture Mounting/Lifecycle values from production lookup.

    Evidence scripts may set catalog_fixture and [Test fixture] stubs. The normal
    Compare Parts lookup path must not keep those stubs as unlabeled catalog data.
    """
    data = dict(part or {})
    arrived_as_fixture = _part_arrived_as_test_fixture(data)
    for key in _PRODUCTION_FIXTURE_KEYS:
        data.pop(key, None)
    if arrived_as_fixture:
        for key in _PRODUCTION_FIXTURE_VALUE_FIELDS:
            data.pop(key, None)
    for key, value in list(data.items()):
        if _value_has_fixture_prefix(value):
            data.pop(key, None)
    return data


def _strip_test_fixture_flags(part: Mapping[str, Any] | None) -> dict[str, Any]:
    """Backward-compatible alias for production fixture sanitization."""
    return _sanitize_production_lookup_part(part)


def _unresolved_compare_identity_part(
    part_number: str,
    *,
    requested_manufacturer: str = "",
    resolved_manufacturer: str = "",
    identity_status: str = "unresolved",
    identity_choices: list[dict[str, str]] | None = None,
    gap: str = "",
) -> dict[str, Any]:
    """Fail-closed stub: never borrow another brand's attributes."""
    mpn = str(part_number or "").strip()
    requested = str(requested_manufacturer or "").strip()
    resolved = str(resolved_manufacturer or "").strip()
    status = str(identity_status or "unresolved").strip() or "unresolved"
    detail = str(gap or "").strip() or (
        f"Manufacturer identity for {mpn} is unresolved. "
        "Cadivor will not silently substitute another brand's attributes."
    )
    return {
        "manufacturer_part_number": mpn,
        "mpn": mpn,
        "searched_part_number": mpn,
        "requested_mpn": mpn,
        # Never stamp an unverified or mismatched brand as identity.
        "manufacturer": "",
        "requested_manufacturer": requested,
        "resolved_manufacturer": resolved,
        "identity_verified": False,
        "identity_status": status,
        "identity_choices": list(identity_choices or []),
        "identity_gap": detail,
        "supplier_data_verified": False,
        "description": "",
        "package": "",
        "lifecycle_status": "Unknown",
        "datasheet_url": "",
        "product_detail_url": "",
    }


def _verify_compare_lookup_identity(
    part_number: str,
    result: Mapping[str, Any] | None,
    *,
    requested_manufacturer: str = "",
) -> dict[str, Any]:
    """Treat manufacturer text as a lookup constraint, not proof.

    When a brand is requested, the returned source manufacturer must match.
    When no brand is requested and the MPN has dual-source evidence, stay
    explicitly unresolved instead of silently picking a stock winner.
    Each side is verified independently (Part B is not assumed to match Part A).
    """
    requested = str(part_number or "").strip()
    requested_mfr = str(requested_manufacturer or "").strip()
    payload = dict(result or {})
    resolved_mfr = str(payload.get("manufacturer") or "").strip()

    try:
        from apps.api.manufacturer_identity import (
            manufacturers_match,
            multi_brand_choices_for_mpn,
        )
    except Exception:  # noqa: BLE001
        manufacturers_match = None  # type: ignore[assignment]
        multi_brand_choices_for_mpn = None  # type: ignore[assignment]

    choices: list[dict[str, str]] = []
    if callable(multi_brand_choices_for_mpn):
        try:
            choices = list(multi_brand_choices_for_mpn(requested) or [])
        except Exception:  # noqa: BLE001
            choices = []

    if requested_mfr:
        matched = False
        if resolved_mfr and callable(manufacturers_match):
            try:
                matched = bool(
                    manufacturers_match(requested_mfr, resolved_mfr, mpn=requested)
                )
            except Exception:  # noqa: BLE001
                matched = resolved_mfr.casefold() == requested_mfr.casefold()
        elif resolved_mfr:
            matched = resolved_mfr.casefold() == requested_mfr.casefold()
        if matched:
            payload["requested_manufacturer"] = requested_mfr
            payload["resolved_manufacturer"] = resolved_mfr
            payload["identity_verified"] = True
            payload["identity_status"] = "verified"
            payload["identity_choices"] = choices
            return payload
        gap = (
            f"Could not verify {requested} as {requested_mfr}. "
            "Typed manufacturer text alone is not identity proof, and Cadivor "
            "will not use another brand's attributes for this comparison."
        )
        if resolved_mfr:
            gap = (
                f"Requested {requested_mfr} for {requested}, but the supplier "
                f"source resolved to {resolved_mfr}. Comparison stays Needs "
                "verification without borrowing the other brand's values."
            )
        return _unresolved_compare_identity_part(
            requested,
            requested_manufacturer=requested_mfr,
            resolved_manufacturer=resolved_mfr,
            identity_status="unresolved",
            identity_choices=choices,
            gap=gap,
        )

    # No brand constraint: dual-source MPNs must not silently pick a winner.
    if len(choices) >= 2:
        return _unresolved_compare_identity_part(
            requested,
            requested_manufacturer="",
            resolved_manufacturer=resolved_mfr,
            identity_status="ambiguous",
            identity_choices=choices,
            gap=(
                f"More than one manufacturer identity is listed for {requested}. "
                "Select the intended identity before comparing. Cadivor will not "
                "silently substitute another brand."
            ),
        )

    # Unconstrained single-source (or unknown) lookups stay open. Do not treat a
    # missing manufacturer label as identity failure — that path is for requested
    # brand mismatches and dual-source ambiguity only.
    payload["requested_manufacturer"] = ""
    payload["resolved_manufacturer"] = resolved_mfr
    payload["identity_verified"] = bool(resolved_mfr)
    payload["identity_status"] = "resolved" if resolved_mfr else "unconstrained"
    payload["identity_choices"] = choices
    return payload


def _identity_blocks_compare(side: Mapping[str, Any] | None) -> bool:
    """Fail closed only for ambiguous dual-source or failed brand verification."""
    status = str((side or {}).get("identity_status") or "").strip()
    return status in {"ambiguous", "unresolved"}


def lookup_part_for_compare(
    part_number: str,
    manufacturer: str = "",
) -> dict[str, Any]:
    """Retrieve normalized supplier data without requiring Octopart.

    ``manufacturer`` is a lookup constraint. The returned source brand must
    verify against it; mismatches and dual-source ambiguity fail closed.
    """
    from integrations.supplier_aggregator import get_best_part_data

    requested = str(part_number or "").strip()
    requested_mfr = str(manufacturer or "").strip()
    if not requested:
        return {}
    try:
        result = get_best_part_data(requested, manufacturer=requested_mfr) or {}
    except TypeError:
        result = get_best_part_data(requested) or {}
    health = result.get("provider_health") if isinstance(result.get("provider_health"), dict) else {}
    # Strip diagnostics / raw provider payloads before they can reach the UI layer.
    sanitized = {
        key: value
        for key, value in result.items()
        if not str(key).startswith("diagnostic_")
        and key
        not in {
            "provider_health",
            "all_supplier_results",
            "octopart_sellers",
            "error",
            "failure_category",
            *_PRODUCTION_FIXTURE_KEYS,
        }
    }
    # Defense in depth: never promote synthetic fixture Mounting/Lifecycle stubs.
    sanitized = _sanitize_production_lookup_part(sanitized)
    sanitized = _verify_compare_lookup_identity(
        requested,
        sanitized,
        requested_manufacturer=requested_mfr,
    )
    if health and sanitized.get("identity_status") not in {"unresolved", "ambiguous"}:
        sanitized["catalog_search"] = {
            "configured_count": health.get("configured_count"),
            "successful_count": health.get("successful_count"),
            "failed_count": health.get("failed_count"),
            "part_not_found_count": health.get("part_not_found_count"),
            "failed_sources": list(health.get("failed_sources") or []),
            "available_sources": list(health.get("available_sources") or []),
            "not_configured_sources": list(health.get("not_configured_sources") or []),
            "summary_message": health.get("summary_message") or "",
        }
    return sanitized


def _datasheet_from_upload_payload(
    upload: Any,
    *,
    manufacturer: str,
    mpn: str,
) -> dict[str, Any] | None:
    """Normalize a Streamlit UploadedFile or {bytes, filename} into evidence."""
    if upload is None:
        return None
    if isinstance(upload, Mapping) and "pages" in upload:
        return dict(upload)
    payload = b""
    filename = ""
    if isinstance(upload, Mapping):
        raw = upload.get("bytes")
        if raw is None:
            raw = upload.get("file_bytes")
        payload = bytes(raw or b"")
        filename = str(upload.get("filename") or upload.get("name") or "").strip()
    else:
        getter = getattr(upload, "getvalue", None)
        if callable(getter):
            payload = bytes(getter() or b"")
        elif isinstance(upload, (bytes, bytearray)):
            payload = bytes(upload)
        else:
            return None
        filename = str(getattr(upload, "name", "") or "").strip()
    if not payload:
        return None
    return document_from_uploaded_datasheet(
        payload,
        filename=filename or "datasheet.pdf",
        manufacturer=manufacturer,
        mpn=mpn,
    )


def _public_compare_supplier_evidence(part: Mapping[str, Any]) -> dict[str, Any]:
    """Expose only exact-identity supplier fields needed by a qualification matrix."""
    from src.normalizer import normalize_part_number

    requested_mpn = str(part.get("manufacturer_part_number") or part.get("mpn") or "").strip()
    verified = bool(part.get("supplier_data_verified"))
    output: dict[str, Any] = {
        "identity_status": str(part.get("identity_status") or ("verified" if verified else "unresolved")),
        "supplier_data_verified": verified,
    }
    if not verified:
        return output

    def secure_url(value: Any) -> str:
        url = str(value or "").strip()
        return url if url.startswith("https://") else ""

    for key in (
        "manufacturer", "description", "lifecycle_status", "package",
        "unit_price_currency", "currency", "unit_price", "stock_total",
        "total_market_stock", "supplier_count", "lead_time_weeks",
        "product_detail_url", "datasheet_url", "retrieved_at",
    ):
        if part.get(key) is not None:
            output[key] = part.get(key)
    for key in ("product_detail_url", "datasheet_url"):
        if key in output:
            output[key] = secure_url(output[key])

    def clean_rows(value: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for row in value if isinstance(value, list) else []:
            if not isinstance(row, Mapping):
                continue
            row_mpn = str(row.get("mpn") or row.get("manufacturer_part_number") or requested_mpn).strip()
            if normalize_part_number(row_mpn) != normalize_part_number(requested_mpn):
                continue
            item = {key: row.get(key) for key in keys if row.get(key) is not None}
            if "product_url" in item:
                item["product_url"] = secure_url(item["product_url"])
            if "source_url" in item:
                item["source_url"] = secure_url(item["source_url"])
            cleaned.append(item)
        return cleaned

    output["supplier_offers"] = clean_rows(
        part.get("supplier_offers"),
        ("mpn", "distributor", "unit_price", "currency", "price_break_quantity",
         "minimum_order_quantity", "pack_quantity", "packaging", "stock",
         "product_url", "retrieved_at", "lead_time_weeks"),
    )
    output["stock_evidence"] = clean_rows(
        part.get("stock_evidence"),
        ("source", "manufacturer", "mpn", "stock", "retrieved_at", "product_url"),
    )
    output["lead_time_evidence"] = clean_rows(
        part.get("lead_time_evidence"),
        ("source", "manufacturer", "mpn", "weeks", "retrieved_at", "product_url"),
    )
    output["lifecycle_evidence"] = clean_rows(
        part.get("lifecycle_evidence"),
        ("source", "status", "lifecycle_status", "retrieved_at", "product_url"),
    )
    raw_compliance = part.get("compliance_evidence")
    compliance: dict[str, Any] = {}
    if isinstance(raw_compliance, Mapping):
        for kind, evidence in raw_compliance.items():
            if not isinstance(evidence, Mapping):
                continue
            compliance[str(kind)] = {
                key: evidence.get(key)
                for key in ("reported_value", "source", "source_url", "evidence_class", "retrieved_at", "conflict", "partial")
                if evidence.get(key) is not None
            }
            if "source_url" in compliance[str(kind)]:
                compliance[str(kind)]["source_url"] = secure_url(compliance[str(kind)]["source_url"])
    output["compliance_evidence"] = compliance
    return output


def run_compare_parts(
    part_a_mpn: str,
    part_b_mpn: str,
    *,
    manufacturer_a: str = "",
    manufacturer_b: str = "",
    datasheets: Mapping[str, Any] | None = None,
    datasheet_uploads: Mapping[str, Any] | None = None,
    extract_linked_datasheets: bool = True,
) -> dict[str, Any]:
    """End-to-end Compare Parts run used by the authenticated page.

    ``manufacturer_a`` / ``manufacturer_b`` are independent lookup constraints.
    Each side is verified against its own requested identity — Part B is never
    assumed to match Part A.
    """
    a = str(part_a_mpn or "").strip()
    b = str(part_b_mpn or "").strip()
    mfr_a = str(manufacturer_a or "").strip()
    mfr_b = str(manufacturer_b or "").strip()
    if not a or not b:
        return {
            "status": STATUS_FAILED,
            "error": "Enter both Part A and Part B manufacturer part numbers.",
            "part_a": a,
            "part_b": b,
            "manufacturer_a": mfr_a,
            "manufacturer_b": mfr_b,
        }
    if _normalize_mpn(a) == _normalize_mpn(b):
        return {
            "status": STATUS_FAILED,
            "error": "Part A and Part B must be different manufacturer part numbers.",
            "part_a": a,
            "part_b": b,
            "manufacturer_a": mfr_a,
            "manufacturer_b": mfr_b,
        }
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="compare-part-lookup") as executor:
        future_a = executor.submit(lookup_part_for_compare, a, mfr_a)
        future_b = executor.submit(lookup_part_for_compare, b, mfr_b)
        data_a = future_a.result()
        data_b = future_b.result()
    supplied: dict[str, Any] = {}
    if isinstance(datasheets, Mapping):
        if isinstance(datasheets.get("a"), Mapping):
            supplied["a"] = datasheets["a"]
        if isinstance(datasheets.get("b"), Mapping):
            supplied["b"] = datasheets["b"]
    uploads = datasheet_uploads if isinstance(datasheet_uploads, Mapping) else {}
    if "a" not in supplied and uploads.get("a") is not None:
        built = _datasheet_from_upload_payload(
            uploads.get("a"),
            manufacturer=str(data_a.get("manufacturer") or mfr_a or ""),
            mpn=a,
        )
        if built is not None:
            supplied["a"] = built
    if "b" not in supplied and uploads.get("b") is not None:
        built = _datasheet_from_upload_payload(
            uploads.get("b"),
            manufacturer=str(data_b.get("manufacturer") or mfr_b or ""),
            mpn=b,
        )
        if built is not None:
            supplied["b"] = built
    def _comparison_query_part(
        part: Mapping[str, Any],
        mpn: str,
        requested_manufacturer: str,
    ) -> dict[str, Any] | Mapping[str, Any]:
        if not _identity_blocks_compare(part):
            return part
        # Do not carry any supplier fields or linked URLs from an unresolved
        # record. The entered manufacturer is only a source-search constraint;
        # the retrieved document must still verify both exact MPN and brand.
        return {
            "manufacturer_part_number": mpn,
            "requested_manufacturer": requested_manufacturer,
            "identity_status": str(part.get("identity_status") or "unresolved"),
            "identity_verified": False,
            "identity_gap": str(part.get("identity_gap") or ""),
        }

    compare_data_a = _comparison_query_part(data_a, a, mfr_a)
    compare_data_b = _comparison_query_part(data_b, b, mfr_b)
    # If supplier identity is unresolved, an explicit manufacturer lets us
    # search that manufacturer's exact-MPN sources. Without the constraint,
    # do not search from a guessed brand. User-uploaded exact-MPN evidence can
    # still be checked by _comparison_document.
    extract_a = extract_linked_datasheets and (
        not _identity_blocks_compare(data_a) or bool(mfr_a)
    )
    extract_b = extract_linked_datasheets and (
        not _identity_blocks_compare(data_b) or bool(mfr_b)
    )
    document_inputs = (
        (compare_data_a, supplied.get("a"), a, extract_a),
        (compare_data_b, supplied.get("b"), b, extract_b),
    )
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="compare-part-document") as executor:
        documents = list(
            executor.map(
                lambda item: _comparison_document(
                    item[0],
                    item[1] if isinstance(item[1], Mapping) else None,
                    extract_linked=bool(item[3]),
                    mpn=item[2],
                ),
                document_inputs,
            )
        )
    comparison = build_parts_comparison(
        compare_data_a,
        compare_data_b,
        part_a_mpn=a,
        part_b_mpn=b,
        datasheet_a=documents[0],
        datasheet_b=documents[1],
        extract_linked_datasheets=False,
    )
    supplier_identity_blocked = _identity_blocks_compare(data_a) or _identity_blocks_compare(
        data_b
    )
    datasheet_identity = comparison.get("datasheet_identity")
    if not isinstance(datasheet_identity, Mapping):
        datasheet_identity = {}
    has_verified_datasheet = any(
        bool((datasheet_identity.get(side) or {}).get("verified"))
        for side in ("part_a", "part_b")
        if isinstance(datasheet_identity.get(side), Mapping)
    )
    # A manufacturer PDF can independently verify an exact part when no
    # distributor catalog has it. Keep the unresolved side fail-closed unless
    # such a document actually passes the exact-MPN and manufacturer checks.
    identity_blocked = supplier_identity_blocked and not has_verified_datasheet
    if identity_blocked:
        # Never allow Compatible when either side's manufacturer identity failed.
        comparison["finding"] = FINDING_NEEDS_VERIFICATION
        comparison["overall_finding"] = FINDING_NEEDS_VERIFICATION
        gaps = [
            str(side.get("identity_gap") or "").strip()
            for side in (data_a, data_b)
            if _identity_blocks_compare(side)
        ]
        note = " ".join(gap for gap in gaps if gap) or (
            "Manufacturer identity is unresolved or ambiguous. "
            "Comparison stays Needs verification."
        )
        warnings = list(comparison.get("review_warnings") or [])
        warnings.append(note)
        comparison["review_warnings"] = warnings

        # When both entered MPN patterns independently identify the same
        # family, keep a blank family-specific checklist visible. Rebuild it
        # from the typed identifiers alone so no unresolved supplier values
        # can leak into the matrix; every field remains unverified until exact
        # manufacturer evidence is attached.
        family_a = infer_family_id({"manufacturer_part_number": a})
        family_b = infer_family_id({"manufacturer_part_number": b})
        if family_a == family_b and family_a != get_family_profile("General").id:
            safe_matrix = build_parts_comparison(
                {"manufacturer_part_number": a},
                {"manufacturer_part_number": b},
                part_a_mpn=a,
                part_b_mpn=b,
                extract_linked_datasheets=False,
            )
            for key in (
                "family", "family_display_name", "family_mismatch", "finding",
                "rows", "counts", "count_aliases", "diagnostic_rows",
                "scoring_mode", "requires_pinout_for_dropin",
            ):
                if key in safe_matrix:
                    comparison[key] = safe_matrix[key]
            for row in comparison.get("rows") or []:
                if not isinstance(row, dict):
                    continue
                evidence = str(row.get("Evidence") or "").strip()
                row["Evidence"] = (
                    f"{evidence} " if evidence else ""
                ) + (
                    "Manufacturer identity is unresolved; no supplier attributes "
                    "were used. Attach the exact manufacturer datasheets to compare this field."
                )
        else:
            # Do not present family fields based on a one-sided or ambiguous
            # MPN guess, and never reuse rows that came from failed identity.
            comparison["rows"] = []
            comparison["diagnostic_rows"] = []
            if isinstance(comparison.get("counts"), dict):
                comparison["counts"] = {
                    "compatible": 0,
                    "listing_agreement": 0,
                    "material_difference": 0,
                    "needs_data": 0,
                    "conflicting": 0,
                    "breakdown": {"catalog_difference": 0},
                }
        comparison["engineering_evidence_summary"] = (
            f"Engineering evidence: incomplete — manufacturer identity unresolved. {note}"
        )
        comparison["engineering_evidence_status"] = "incomplete"
    supplier_data_missing = (
        not comparison["part_a"]["found"]
        and not comparison["part_b"]["found"]
        and not has_verified_datasheet
    )
    error = ""
    if identity_blocked:
        error = str(
            data_a.get("identity_gap")
            or data_b.get("identity_gap")
            or "Manufacturer identity could not be verified for this comparison."
        )
    elif supplier_data_missing:
        error = (
            "Cadivor could not retrieve supplier data for these parts. The comparison below "
            "shows the fields that still need evidence; it does not infer compatibility."
        )
    return {
        "status": STATUS_FAILED if (supplier_data_missing or identity_blocked) else STATUS_COMPLETED,
        "part_a": a,
        "part_b": b,
        "manufacturer_a": mfr_a,
        "manufacturer_b": mfr_b,
        "comparison": comparison,
        "error": error,
        "identity_blocked": identity_blocked,
        "supplier_evidence": {
            "part_a": _public_compare_supplier_evidence(data_a),
            "part_b": _public_compare_supplier_evidence(data_b),
        },
    }


def submit_compare_parts(
    part_a_mpn: str,
    part_b_mpn: str,
    *,
    datasheets: Mapping[str, Any] | None = None,
    datasheet_uploads: Mapping[str, Any] | None = None,
):
    """Run the two-part lookup and document search outside Streamlit's UI run."""
    return _COMPARE_PARTS_EXECUTOR.submit(
        run_compare_parts,
        part_a_mpn,
        part_b_mpn,
        datasheets=datasheets,
        datasheet_uploads=datasheet_uploads,
    )


def run_compare_parts_many(
    part_mpns: list[str] | tuple[str, ...],
    *,
    datasheets: list[Mapping[str, Any] | None] | None = None,
    extract_linked_datasheets: bool = True,
) -> dict[str, Any]:
    """Compare two or three parts side by side, using Part A as the baseline.

    Each entered MPN is retrieved once. Part B and optional Part C are compared
    independently with Part A, so the table never implies that one candidate was
    validated against another candidate.
    """
    parts = [str(value or "").strip() for value in part_mpns or ()]
    while parts and not parts[-1]:
        parts.pop()
    token = [_normalize_mpn(value) for value in parts]
    if len(parts) < 2:
        return {
            "status": STATUS_FAILED,
            "error": "Enter Part A and Part B. You can add a third part before comparing.",
            "part_numbers": parts,
        }
    if len(parts) > 3:
        return {
            "status": STATUS_FAILED,
            "error": "Compare up to three parts at a time.",
            "part_numbers": parts,
        }
    if any(not value for value in token):
        return {
            "status": STATUS_FAILED,
            "error": "Enter a manufacturer part number for each selected part.",
            "part_numbers": parts,
        }
    if len(set(token)) != len(token):
        return {
            "status": STATUS_FAILED,
            "error": "Each comparison slot must use a different manufacturer part number.",
            "part_numbers": parts,
        }

    # Independent part lookups were serialized before document search started.
    # Supplier integrations already use bounded HTTP requests and their own
    # per-supplier concurrency, so compare the selected two or three parts in
    # parallel while retaining the entered order in the returned matrix.
    with ThreadPoolExecutor(
        max_workers=min(len(parts), 3),
        thread_name_prefix="compare-part-lookup",
    ) as executor:
        retrieved = list(executor.map(lookup_part_for_compare, parts))
    supplied_documents = list(datasheets or [])

    def supplied_document(index: int) -> Mapping[str, Any] | None:
        if index < len(supplied_documents) and isinstance(supplied_documents[index], Mapping):
            return supplied_documents[index]
        return None

    # Resolve linked evidence once per entered part. In a three-part compare,
    # Part A is shared by both pairwise matrices; searching its linked pages
    # again for Part C needlessly doubled its network latency.
    if extract_linked_datasheets:
        document_inputs = [
            (retrieved[index], supplied_document(index), parts[index])
            for index in range(len(parts))
        ]
        with ThreadPoolExecutor(
            max_workers=min(len(parts), 3),
            thread_name_prefix="compare-part-document",
        ) as executor:
            resolved_documents = list(
                executor.map(
                    lambda item: _comparison_document(
                        item[0],
                        item[1],
                        extract_linked=True,
                        mpn=item[2],
                    ),
                    document_inputs,
                )
            )
    else:
        resolved_documents = [supplied_document(index) for index in range(len(parts))]

    pair_comparisons = [
        build_parts_comparison(
            retrieved[0],
            retrieved[index],
            part_a_mpn=parts[0],
            part_b_mpn=parts[index],
            datasheet_a=resolved_documents[0],
            datasheet_b=resolved_documents[index],
            extract_linked_datasheets=False,
        )
        for index in range(1, len(parts))
    ]
    cards = [pair_comparisons[0]["part_a"]] + [
        comparison["part_b"] for comparison in pair_comparisons
    ]
    supplier_data_missing = not any(card.get("found") for card in cards)

    by_pair: list[dict[str, dict[str, Any]]] = []
    attribute_order: list[str] = []
    for comparison in pair_comparisons:
        current: dict[str, dict[str, Any]] = {}
        for row in comparison.get("rows") or []:
            if not isinstance(row, dict):
                continue
            label = str(row.get("Attribute") or "").strip()
            if not label:
                continue
            key = label.casefold()
            current[key] = row
            if key not in attribute_order:
                attribute_order.append(key)
        by_pair.append(current)

    rows: list[dict[str, Any]] = []
    for key in attribute_order:
        pair_a_b = by_pair[0].get(key, {})
        pair_a_c = by_pair[1].get(key, {}) if len(by_pair) > 1 else {}
        label = str(pair_a_b.get("Attribute") or pair_a_c.get("Attribute") or "").strip()
        assessments = []
        evidence = []
        for slot, row in (("Part B", pair_a_b), ("Part C", pair_a_c)):
            assessment = str(row.get("Assessment") or "").strip()
            if assessment:
                assessments.append(f"{slot}: {assessment}")
            evidence_text = str(row.get("Evidence") or "").strip()
            if evidence_text and evidence_text not in evidence:
                evidence.append(evidence_text)
        rows.append(
            {
                "Attribute": label,
                "Part A": str(pair_a_b.get("Part A") or pair_a_c.get("Part A") or ""),
                "Part B": str(pair_a_b.get("Part B") or ""),
                "Part C": str(pair_a_c.get("Part B") or ""),
                "Assessment": " · ".join(assessments),
                "Evidence": " · ".join(evidence),
            }
        )

    counts = {
        "compatible": sum(int(item.get("counts", {}).get("compatible") or 0) for item in pair_comparisons),
        "material_difference": sum(int(item.get("counts", {}).get("material_difference") or 0) for item in pair_comparisons),
        "needs_data": sum(int(item.get("counts", {}).get("needs_data") or 0) for item in pair_comparisons),
    }
    findings = {str(item.get("finding") or FINDING_NEEDS_DATA) for item in pair_comparisons}
    if FINDING_MATERIAL in findings:
        finding = FINDING_MATERIAL
    elif FINDING_NEEDS_DATA in findings:
        finding = FINDING_NEEDS_DATA
    else:
        finding = FINDING_COMPATIBLE

    first = pair_comparisons[0]
    comparison_result = {
        "part_a": cards[0],
        "part_b": cards[1],
        "part_c": cards[2] if len(cards) > 2 else {},
        "family": first.get("family", "General"),
        "family_display_name": first.get("family_display_name", "General components"),
        "family_mismatch": any(bool(item.get("family_mismatch")) for item in pair_comparisons),
        "finding": finding,
        "engineering_evidence_summary": "Part B and any added Part C are assessed independently against Part A using available evidence.",
        "engineering_evidence_status": "pairwise",
        "counts": counts,
        "rows": rows,
        "supplier_substitute_claim": False,
        "datasheet_identity": first.get("datasheet_identity") or {},
        "review_warnings": list(first.get("review_warnings") or []),
        "notes": [
            "Part B and any added Part C are each compared with Part A.",
            "Missing attributes stay missing; Cadivor does not infer a match.",
            "Datasheet values are used only when the extracted text names the entered manufacturer and exact MPN.",
        ],
    }
    return {
        # Keep the completed matrix even when every supplier lookup misses.
        # The UI needs to show the requested MPNs, evidence gaps, and a
        # fail-closed assessment instead of returning to an empty form.
        "status": STATUS_FAILED if supplier_data_missing else STATUS_COMPLETED,
        "part_a": parts[0],
        "part_b": parts[1],
        "part_c": parts[2] if len(parts) > 2 else "",
        "part_numbers": parts,
        "comparison": comparison_result,
        "error": (
            "Cadivor could not retrieve supplier data for these parts. The comparison below shows the fields that still need evidence; it does not infer compatibility."
            if supplier_data_missing
            else ""
        ),
    }



def generate_parts_comparison_pdf(comparison: Mapping[str, Any]) -> bytes:
    """Build a concise downloadable PDF using the same user-facing fields as the screen."""
    from io import BytesIO

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buffer = BytesIO()
    part_a = dict(comparison.get("part_a") or {})
    part_b = dict(comparison.get("part_b") or {})
    finding = str(comparison.get("finding") or FINDING_NEEDS_DATA)
    rows = list(comparison.get("rows") or [])

    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=42,
        leftMargin=42,
        topMargin=48,
        bottomMargin=42,
        title=f"Cadivor Parts Comparison: {part_a.get('mpn')} vs {part_b.get('mpn')}",
        author="Cadivor",
    )
    styles = getSampleStyleSheet()
    title = styles["Title"].clone("cp_title")
    title.fontName = "Helvetica-Bold"
    title.fontSize = 18
    title.leading = 22
    title.textColor = colors.HexColor("#0B1220")
    title.alignment = 0
    body = styles["BodyText"].clone("cp_body")
    body.fontName = "Helvetica"
    body.fontSize = 9
    body.leading = 12
    body.textColor = colors.HexColor("#334155")
    section = styles["Heading2"].clone("cp_section")
    section.fontName = "Helvetica-Bold"
    section.fontSize = 12
    section.textColor = colors.HexColor("#0F172A")

    story = [
        Paragraph("Cadivor Parts Comparison", title),
        Spacer(1, 8),
        Paragraph(
            f"<b>Finding:</b> {finding}",
            body,
        ),
        Paragraph(
            str(comparison.get("engineering_evidence_summary") or ""),
            body,
        ),
        Spacer(1, 10),
        Paragraph("Part identity", section),
        Paragraph(
            (
                f"<b>Part A:</b> {part_a.get('mpn') or '—'} · "
                f"{part_a.get('manufacturer') or '—'} · "
                f"{part_a.get('family_display_name') or '—'} · "
                f"Package {part_a.get('package') or '—'} · "
                f"Lifecycle {part_a.get('lifecycle_status') or '—'}"
                f"{' · conflicting supplier records' if part_a.get('lifecycle_conflict') else ''}"
            ),
            body,
        ),
        Paragraph(
            (
                f"<b>Part B:</b> {part_b.get('mpn') or '—'} · "
                f"{part_b.get('manufacturer') or '—'} · "
                f"{part_b.get('family_display_name') or '—'} · "
                f"Package {part_b.get('package') or '—'} · "
                f"Lifecycle {part_b.get('lifecycle_status') or '—'}"
                f"{' · conflicting supplier records' if part_b.get('lifecycle_conflict') else ''}"
            ),
            body,
        ),
        Spacer(1, 10),
        Paragraph("Attribute comparison", section),
    ]

    table_data = [[
        "Attribute",
        "Current",
        "Candidate",
        "Unit",
        "Sources",
        "Class / condition",
        "Assessment",
        "Evidence",
    ]]
    for row in rows[:40]:
        sources = (
            f"A: {row.get('Part A source') or 'Not stated'} · "
            f"B: {row.get('Part B source') or 'Not stated'}"
        )
        value_class = (
            f"{row.get('Part A value class') or 'unknown'} → "
            f"{row.get('Part B value class') or 'unknown'}"
            f" · {row.get('Test condition') or 'Not stated'}"
        )
        table_data.append(
            [
                Paragraph(str(row.get("Attribute") or ""), body),
                Paragraph(str(row.get("Part A") or row.get("Original") or ""), body),
                Paragraph(str(row.get("Part B") or row.get("Candidate") or ""), body),
                Paragraph(str(row.get("Unit") or ""), body),
                Paragraph(sources, body),
                Paragraph(value_class, body),
                Paragraph(str(row.get("Assessment") or ""), body),
                Paragraph(str(row.get("Evidence") or ""), body),
            ]
        )
    table = Table(table_data, colWidths=[62, 62, 62, 36, 78, 72, 70, 90])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 12))
    story.append(
        Paragraph(
            "Engineering compatibility is separate from supplier substitute relationships. "
            "Missing data was not inferred as a match.",
            body,
        )
    )
    document.build(story)
    return buffer.getvalue()


# Re-export for page/admin gating tests.
__all__ = [
    "FINDING_COMPATIBLE",
    "FINDING_MATERIAL",
    "FINDING_CATALOG_DIFFERENCE",
    "FINDING_LISTING_AGREEMENT",
    "FINDING_NEEDS_DATA",
    "FINDING_NEEDS_VERIFICATION",
    "USER_FACING_COMPARE_COLUMNS",
    "COMPARE_PARTS_PART_A_WIDGET_KEY",
    "COMPARE_PARTS_PART_B_WIDGET_KEY",
    "build_parts_comparison",
    "claim_compare_parts_submit",
    "derive_overall_finding",
    "generate_parts_comparison_pdf",
    "lookup_part_for_compare",
    "map_status_to_assessment",
    "public_part_card",
    "resolve_compare_parts_submitted_mpn",
    "run_compare_parts",
    "user_facing_compare_rows",
    "user_may_view_comparison_diagnostics",
    "user_facing_comparison_rows",
]
