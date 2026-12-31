"""Adapters that expose Cadivor's established supplier and replacement engines.

This module deliberately calls the same aggregator, risk engine, and
Alternative Finder pipeline used by the original authenticated workflow. It
does not invent supplier values when providers are missing or unavailable.
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Mapping

import pandas as pd
from integrations import supplier_telemetry as telemetry
from apps.api.bom_discovery_identity import identity as discovery_identity, priority as discovery_priority


def production_analysis_enabled() -> bool:
    """Use the established supplier engine on production unless explicitly off."""
    configured = (os.environ.get("CADIVOR_ANALYSIS_MODE") or "").strip().lower()
    if configured in {"synthetic", "synthetic-preview", "preview"}:
        return False
    if configured in {"legacy", "supplier", "production"}:
        return True
    from apps.api.sandbox_auth import is_production_runtime

    return is_production_runtime()


def configured_supplier_count() -> int:
    """Count configured provider credentials without returning secret values."""
    nexar_client_id = (
        os.environ.get("NEXAR_CLIENT_ID") or os.environ.get("OCTOPART_CLIENT_ID") or ""
    ).strip()
    nexar_client_secret = (
        os.environ.get("NEXAR_CLIENT_SECRET") or os.environ.get("OCTOPART_CLIENT_SECRET") or ""
    ).strip()
    configured = (
        bool((os.environ.get("MOUSER_API_KEY") or "").strip()),
        bool((os.environ.get("DIGIKEY_CLIENT_ID") or "").strip())
        and bool((os.environ.get("DIGIKEY_CLIENT_SECRET") or "").strip()),
        bool((os.environ.get("NEWARK_API_KEY") or "").strip()),
        bool(nexar_client_id) and bool(nexar_client_secret) and os.getenv("CADIVOR_NEXAR_SAAS_LICENSE_APPROVED") == "1",
    )
    return sum(configured)


def _number(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        import math

        number = float(value)
        if math.isfinite(number):
            return int(number) if number.is_integer() else number
    except (TypeError, ValueError):
        return None
    return None


def _candidate_lead_time_fields(
    candidate: Mapping[str, Any],
    *,
    exact_source: bool,
    lifecycle_status: str,
    lifecycle_evidence: list[Any],
    lifecycle_conflict: bool,
) -> dict[str, Any]:
    """Keep a supplier lead time only when the listing can still be ordered."""
    if not exact_source:
        return {
            "lead_time_weeks": None,
            "lead_time_source": "",
            "lead_time_status": "not-returned",
        }
    from src.alternative_classification import candidate_lead_time_block_reason

    raw_value = candidate.get("lead_time_weeks")
    if raw_value in (None, ""):
        raw_value = candidate.get("Lead Time Weeks")
    value = _number(raw_value)
    reason = candidate_lead_time_block_reason(
        lifecycle_status,
        lifecycle_evidence,
        lifecycle_conflict=lifecycle_conflict,
    )
    if reason:
        status = f"withheld-{reason}"
        value = None
    else:
        status = "reported" if value is not None else "not-returned"
    return {
        "lead_time_weeks": value,
        "lead_time_source": (
            str(candidate.get("lead_time_source") or candidate.get("Supplier") or "")
            if value is not None else ""
        ),
        "lead_time_status": status,
    }


def _is_distributor_label(value: Any) -> bool:
    compact = "".join(char for char in str(value or "").casefold() if char.isalnum())
    return compact in {
        "digikey", "digikeyelectronics", "mouser", "mouserelectronics",
        "newark", "element14", "farnell", "nexarsupply",
    }


def _part_data_for_row(
    row: Mapping[str, Any], *, force_refresh: bool = False, supplier_retry_limit: int = 0
) -> dict[str, Any]:
    from src.bom_parser import bom_metadata_text
    from integrations.supplier_aggregator import get_best_part_data, refresh_best_part_data

    mpn = str(row.get("mpn") or row.get("mpn_normalized") or "").strip()
    uploaded_manufacturer = bom_metadata_text(
        row.get("manufacturer"), row.get("manufacturer_name"), row.get("mfr"), row.get("mfg")
    )
    try:
        import inspect

        try:
            parameters = inspect.signature(get_best_part_data).parameters.values()
        except (TypeError, ValueError):
            parameters = ()
        supports_retry_limit = any(
            parameter.name == "supplier_retry_limit"
            or parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
        lookup_kwargs: dict[str, Any] = {}
        if uploaded_manufacturer:
            lookup_kwargs["manufacturer"] = uploaded_manufacturer
        if supports_retry_limit:
            lookup_kwargs["supplier_retry_limit"] = supplier_retry_limit
        if any(parameter.name == "risk_hint" for parameter in parameters):
            lookup_kwargs["risk_hint"] = row.get("risk_level") or row.get("Risk Level")
        lookup = refresh_best_part_data if force_refresh else get_best_part_data
        result = lookup(mpn, **lookup_kwargs)
    except Exception:
        result = {
            "mpn": mpn,
            "manufacturer_part_number": mpn,
            "lifecycle_status": "Unknown",
            "stock_total": None,
            "total_market_stock": None,
            "supplier_count": None,
            "supplier_data_verified": False,
            "stock_data_complete": False,
            "provider_health": {
                "has_verified_data": False,
                "summary_message": "Supplier data could not be verified during this analysis.",
            },
        }
    if not isinstance(result, dict):
        result = {}
    part = dict(result)
    part["mpn"] = mpn
    part["searched_part_number"] = mpn
    part["quantity"] = row.get("quantity", 0)
    part["bom_manufacturer"] = uploaded_manufacturer
    part["requested_manufacturer"] = uploaded_manufacturer
    part["supplier_manufacturer"] = str(part.get("manufacturer") or "").strip()
    uploaded_description = bom_metadata_text(
        row.get("description"), row.get("part_description"), row.get("component_description")
    )
    if uploaded_manufacturer and part.get("supplier_data_verified"):
        part["manufacturer_source"] = str(part.get("source") or "authorized supplier")
    elif uploaded_manufacturer:
        # Keep the BOM's original value visible, but never label it as supplier
        # verified. The supplier lookup above was constrained to this brand.
        part["manufacturer"] = uploaded_manufacturer
        part["manufacturer_source"] = "BOM upload (not supplier-verified)"
    elif part.get("supplier_manufacturer"):
        part["manufacturer_source"] = str(part.get("source") or "authorized supplier")
    if uploaded_description:
        part["description"] = uploaded_description
    return part


def _part_analysis(
    row: Mapping[str, Any],
    *,
    part_data: Mapping[str, Any] | None = None,
    search_alternatives: bool = True,
    force_refresh: bool = False,
    reuse_original_data: bool = False,
    discovery_budget_seconds: float | None = None,
    single_fallback: bool = False,
    risk_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from integrations.provider_health import unverified_supplier_reason_replacements
    from integrations.stock_coercion import stock_evidence_note
    from src.alternate_candidate_evidence import normalize_candidate_evidence
    from src.risk_engine import calculate_risk

    part = dict(part_data) if isinstance(part_data, Mapping) else _part_data_for_row(row)
    if reuse_original_data:
        part["_discovery_required_units"] = max(1, int(row.get("required_units") or 1))
    mpn = str(row.get("mpn") or row.get("mpn_normalized") or "").strip()
    normalized = str(row.get("mpn_normalized") or mpn).strip()
    requested_manufacturer = str(part.get("bom_manufacturer") or "").strip()
    if search_alternatives:
        import time
        from contextlib import nullcontext
        from integrations.supplier_request_manager import supplier_time_budget

        started = time.monotonic()
        try:
            if force_refresh:
                from src.alternative_engine import refresh_suggest_alternatives_v2 as search
            else:
                from src.alternative_engine import suggest_alternatives_v2 as search
            budget = supplier_time_budget(discovery_budget_seconds) if discovery_budget_seconds is not None else nullcontext()
            with budget:
                alternatives = search(
                    normalized,
                    original_manufacturer=requested_manufacturer,
                    include_family_search=False,
                    original_data=part,
                    supplier_retry_limit=0,
                    **({"reuse_original_data": True} if force_refresh and reuse_original_data else {}),
                    **({"single_fallback": True} if single_fallback else {}),
                ) or []
            search_status = "Candidates returned" if alternatives else "No candidate returned; search coverage is incomplete"
            if discovery_budget_seconds is not None and time.monotonic() - started >= discovery_budget_seconds:
                search_status = "Discovery time budget reached; results may be incomplete"
        except TimeoutError:
            alternatives = []
            search_status = "Discovery time budget reached; results may be incomplete"
        except Exception:
            alternatives = []
            search_status = "Search unavailable; supplier coverage is incomplete"
    else:
        alternatives = []
        if not bool(part.get("supplier_data_verified")):
            search_status = "Not searched: exact supplier evidence could not be verified."
        elif not bool(part.get("stock_data_complete")):
            search_status = "Not searched: supplier coverage is incomplete."
        else:
            search_status = "Not searched: low risk with complete supplier coverage."
    risk = dict(risk_result) if risk_result is not None else calculate_risk(part)
    reasons = list(risk.get("risk_reasons") or [])
    verified = bool(part.get("supplier_data_verified"))
    if not bool(part.get("stock_data_complete")) and part.get("total_market_stock") is not None:
        note = "Supplier inventory coverage is incomplete; BOM quantity coverage is not confirmed"
        if note not in reasons:
            reasons.append(note)
    if not verified:
        replacements = unverified_supplier_reason_replacements()
        reasons = [replacements.get(reason, reason) for reason in reasons]
        if not any("could not be verified" in str(reason).lower() for reason in reasons):
            reasons.insert(0, "Some supplier data could not be verified during this analysis")

    stock = part.get("total_market_stock")
    if stock is None:
        stock = part.get("stock_total")
    price = part.get("unit_price")
    if price is None:
        price = part.get("price")
    if price is None:
        price = part.get("best_price")
    if price is None:
        price = part.get("minimum_price")
    price_number = _number(price)
    # Legacy supplier clients use 0.0 as a missing-price sentinel. A zero
    # supplier price is not a verified quote, so store it as unknown.
    if price_number is not None and price_number <= 0:
        price = None
    lifecycle = part.get("lifecycle_status") or "Unknown"
    supplier = part.get("source") or ""
    evidence_class = "live-authorized-supplier" if verified else "missing"
    explicit_price_source = str(part.get("price_source") or "").strip()
    offers = part.get("supplier_offers") if isinstance(part.get("supplier_offers"), list) else []
    lead_time_evidence = part.get("lead_time_evidence") if isinstance(part.get("lead_time_evidence"), list) else []
    stock_evidence = part.get("stock_evidence") if isinstance(part.get("stock_evidence"), list) else []
    lifecycle_evidence = part.get("lifecycle_evidence") if isinstance(part.get("lifecycle_evidence"), list) else []
    matching_price_offer = None
    price_currency = part.get("unit_price_currency") or part.get("currency") or ""
    price_quantity = row.get("effective_quantity") or row.get("quantity") or row.get("Quantity")
    if verified and offers:
        import math

        from src.saved_bom_cost import (
            normalize_currency_code,
            price_number,
            select_supplier_offer,
        )

        # Stock selection and price selection are independent. Compare every
        # current, exact-MPN authorized offer whose quantity break applies, then
        # keep the lowest one in a single currency. Never compare amounts in
        # different currencies as if they were equivalent.
        candidates = []
        seen_price_points: set[tuple[str, str, float]] = set()
        for offer in offers:
            if not isinstance(offer, dict):
                continue
            distributor = str(
                offer.get("distributor") or offer.get("source") or offer.get("supplier") or ""
            ).strip()
            currency = normalize_currency_code(offer.get("currency"))
            amount = price_number(offer.get("unit_price", offer.get("price")))
            if not distributor or not currency or amount is None:
                continue
            key = (distributor.casefold(), currency, float(amount))
            if key in seen_price_points:
                continue
            seen_price_points.add(key)
            candidate = select_supplier_offer(
                offers,
                mpn=normalized,
                supplier=distributor,
                unit_price=amount,
                currency=currency,
                quantity=price_quantity,
                require_current=True,
            )
            if candidate is not None:
                candidates.append(candidate)

        candidate_currencies = {
            str(candidate.get("currency") or "").upper()
            for candidate in candidates
            if candidate.get("currency")
        }
        preferred_currency = normalize_currency_code(price_currency)
        if preferred_currency not in candidate_currencies:
            preferred_currency = ""
        if not preferred_currency and price is not None:
            raw_price = price_number(price)
            matching_currencies = {
                str(candidate.get("currency") or "").upper()
                for candidate in candidates
                if raw_price is not None
                and math.isclose(
                    float(candidate.get("unit_price") or 0),
                    float(raw_price),
                    rel_tol=1e-8,
                    abs_tol=1e-8,
                )
            }
            if len(matching_currencies) == 1:
                preferred_currency = next(iter(matching_currencies))
        if not preferred_currency and len(candidate_currencies) == 1:
            preferred_currency = next(iter(candidate_currencies))

        comparable_offers = [
            candidate for candidate in candidates
            if preferred_currency
            and str(candidate.get("currency") or "").upper() == preferred_currency
        ]
        if comparable_offers:
            matching_price_offer = min(
                comparable_offers,
                key=lambda candidate: (
                    float(candidate.get("unit_price") or 0),
                    str(candidate.get("distributor") or "").casefold(),
                    -float(candidate.get("price_break_quantity") or 0),
                ),
            )
            price = matching_price_offer.get("unit_price")
            price_currency = matching_price_offer.get("currency") or price_currency
    if "synthetic" in explicit_price_source.casefold() or "preview" in explicit_price_source.casefold():
        price_source = explicit_price_source
    elif price is None:
        price_source = "missing"
    elif matching_price_offer is not None:
        price_source = str(
            matching_price_offer.get("distributor") or explicit_price_source or supplier
        )
    else:
        # A live exact-part identity alone is not a supplier price quote.
        price_source = "reported-unverified"
    lifecycle_sources = sorted({
        str(item.get("source") or "").strip()
        for item in lifecycle_evidence
        if isinstance(item, dict) and str(item.get("source") or "").strip()
    })
    lifecycle_source = ", ".join(lifecycle_sources) or str(
        part.get("lifecycle_source") or (supplier if verified else evidence_class)
    )
    stock_sources = list(part.get("stock_data_sources") or [])
    stock_retrieval_times = [
        str(item.get("retrieved_at") or "").strip()
        for item in stock_evidence
        if isinstance(item, dict) and str(item.get("retrieved_at") or "").strip()
    ]
    lead_time_retrieval = str(part.get("lead_time_retrieved_at") or "").strip()
    if not lead_time_retrieval:
        lead_time_retrieval = next(
            (
                str(item.get("retrieved_at") or "").strip()
                for item in lead_time_evidence
                if isinstance(item, dict)
                and str(item.get("source") or "").casefold()
                == str(part.get("lead_time_source") or "").casefold()
                and str(item.get("weeks") if item.get("weeks") is not None else "")
                == str(part.get("lead_time_weeks") if part.get("lead_time_weeks") is not None else "")
            ),
            "",
        )
    matching_price_offer = matching_price_offer or {}
    stock_source = (
        ", ".join(str(item) for item in stock_sources if item)
        if stock_sources
        else (evidence_class if stock is not None and verified else ("missing" if stock is None else "synthetic-preview"))
    )
    price_type = str(part.get("price_type") or "").strip()
    if price_source == "reported-unverified":
        price_type = "unverified"
    elif not price_type:
        if price is None:
            price_type = "not-recorded"
        elif "synthetic" in price_source.casefold() or "preview" in price_source.casefold():
            price_type = "synthetic-estimate"
        elif matching_price_offer.get("price_break_quantity") not in (None, ""):
            price_type = "quantity-break"
        elif matching_price_offer:
            price_type = "distributor-list"
        else:
            price_type = "recorded"
    candidates = normalize_candidate_evidence(alternatives, original_mpn=normalized)
    candidate_mpns = [
        str(candidate.get("Alternative Part") or candidate.get("manufacturer_part_number") or "").strip()
        for candidate in alternatives if isinstance(candidate, dict)
    ]
    candidate_mpns = [candidate for candidate in candidate_mpns if candidate]
    provider_health = part.get("provider_health") if isinstance(part.get("provider_health"), dict) else {}
    coverage = str(provider_health.get("summary_message") or "Supplier data could not be verified during this analysis")
    try:
        configured_source_count = int(provider_health.get("configured_count") or 0)
        successful_source_count = int(provider_health.get("successful_count") or 0)
        no_match_source_count = int(provider_health.get("no_match_count") or provider_health.get("part_not_found_count") or 0)
        responded_source_count = max(
            int(provider_health.get("responded_count") or 0),
            successful_source_count + no_match_source_count,
        )
        failed_source_count = int(provider_health.get("failed_count") or 0)
    except (TypeError, ValueError):
        configured_source_count = successful_source_count = no_match_source_count = responded_source_count = 0
        failed_source_count = 1
    supplier_coverage_complete = bool(
        configured_source_count > 0
        and failed_source_count == 0
        and responded_source_count == configured_source_count
    )
    checked_source_summary = "No supplier sources configured"
    if configured_source_count:
        checked_source_summary = (
            f"{responded_source_count}/{configured_source_count} supplier queries responded; "
            f"{successful_source_count} exact match(es), {no_match_source_count} no match(es), "
            f"{failed_source_count} unavailable"
        )
    supplier_query_details = []
    for provider in part.get("all_supplier_results") or []:
        if not isinstance(provider, dict):
            continue
        source_name = str(provider.get("source") or "Supplier").strip()
        status = str(provider.get("provider_status") or "UNKNOWN").strip().upper()
        if status == "AVAILABLE":
            label = "Exact MPN and manufacturer match"
        elif status == "PART_NOT_FOUND" and isinstance(provider.get("identity_mismatch"), dict):
            label = "Exact MPN found under a different manufacturer"
        elif status == "PART_NOT_FOUND":
            label = "No exact MPN match returned"
        elif status == "NOT_CONFIGURED":
            label = "Not configured"
        elif status == "SKIPPED_BY_POLICY":
            label = "Not checked because two authorized distributors verified the part"
        else:
            label = "Supplier unavailable"
        detail = str(provider.get("error") or "").strip()
        identity_mismatch = provider.get("identity_mismatch")
        listing_url = ""
        if isinstance(identity_mismatch, dict):
            requested_manufacturer = str(
                identity_mismatch.get("requested_manufacturer") or ""
            ).strip()
            supplier_manufacturer = str(
                identity_mismatch.get("supplier_manufacturer") or ""
            ).strip()
            mismatch_mpn = str(
                identity_mismatch.get("mpn") or mpn
            ).strip()
            if requested_manufacturer and supplier_manufacturer:
                detail = (
                    f"{mismatch_mpn} is listed by {supplier_manufacturer}; "
                    f"the BOM specifies {requested_manufacturer}. It was excluded "
                    "from verified supplier evidence."
                )
            listing_url = str(identity_mismatch.get("listing_url") or "").strip()
        supplier_query_details.append({
            "source": source_name,
            "status": status,
            "label": label,
            "detail": detail,
            "listing_url": listing_url,
        })
    category = next((
        str(part.get(key) or row.get(key) or "").strip()
        for key in ("category", "primary_category", "product_category", "Category")
        if str(part.get(key) or row.get(key) or "").strip()
    ), "")
    package = next((
        str(part.get(key) or row.get(key) or "").strip()
        for key in (
            "package", "Package", "Package / Case", "package_case", "case_package",
            "supplier_device_package", "footprint", "Footprint",
        )
        if str(part.get(key) or row.get(key) or "").strip()
    ), "")
    return {
        "MPN": mpn,
        "mpn": mpn,
        "Normalized MPN": normalized,
        "mpn_normalized": normalized,
        "Manufacturer": str(part.get("manufacturer") or ""),
        "manufacturer": str(part.get("manufacturer") or ""),
        "BOM Manufacturer": str(part.get("bom_manufacturer") or ""),
        "bom_manufacturer": str(part.get("bom_manufacturer") or ""),
        "Supplier Manufacturer": str(part.get("supplier_manufacturer") or ""),
        "supplier_manufacturer": str(part.get("supplier_manufacturer") or ""),
        "Manufacturer Source": str(part.get("manufacturer_source") or ""),
        "manufacturer_source": str(part.get("manufacturer_source") or ""),
        "Manufacturer Identity Status": str(part.get("identity_status") or ("matched" if verified else "unverified")),
        "Manufacturer Part Number": str(part.get("manufacturer_part_number") or ""),
        "manufacturer_part_number": str(part.get("manufacturer_part_number") or ""),
        "Description": str(part.get("description") or row.get("description") or row.get("part_description") or ""),
        "description": str(part.get("description") or row.get("description") or row.get("part_description") or ""),
        "Category": category or str(part.get("architecture") or ""),
        "category": category or str(part.get("architecture") or ""),
        "Package": package,
        "package": package,
        "Package / Case": package,
        "package_case": package,
        "Quantity": row.get("quantity", 0),
        "quantity": row.get("quantity", 0),
        "Parent MPN": row.get("parent_mpn") or "",
        "parent_mpn": row.get("parent_mpn") or "",
        "Line Type": row.get("line_type") or "part",
        "line_type": row.get("line_type") or "part",
        "Quantity per Parent": row.get("quantity_per_parent", row.get("quantity", 0)),
        "quantity_per_parent": row.get("quantity_per_parent", row.get("quantity", 0)),
        "Effective Quantity": row.get("effective_quantity", row.get("quantity", 0)),
        "effective_quantity": row.get("effective_quantity", row.get("quantity", 0)),
        "Best Source": str(supplier),
        "source": str(supplier),
        "identity_source": evidence_class,
        "evidence_source": evidence_class,
        "evidence_class": evidence_class,
        "identity_evidence": dict(part.get("identity_evidence") or {})
        if isinstance(part.get("identity_evidence"), dict) else {},
        "price_source": price_source,
        "price_type": price_type,
        "Price Retrieved At": str(
            matching_price_offer.get("retrieved_at")
            or (part.get("retrieved_at") if price is not None and verified else "")
        ),
        "price_retrieved_at": str(
            matching_price_offer.get("retrieved_at")
            or (part.get("retrieved_at") if price is not None and verified else "")
        ),
        "lifecycle_source": lifecycle_source,
        "stock_source": stock_source,
        "Supplier Count": _number(part.get("supplier_count")),
        "supplier_count": _number(part.get("supplier_count")),
        "Supplier Coverage": coverage,
        "Supplier Sources Checked": checked_source_summary,
        "supplier_sources_checked": checked_source_summary,
        "Supplier Query Details": supplier_query_details,
        "supplier_query_details": supplier_query_details,
        "Supplier Coverage Complete": supplier_coverage_complete,
        "supplier_coverage_complete": supplier_coverage_complete,
        "provider_health": dict(provider_health),
        "Total Market Stock": _number(stock),
        "Stock Available": _number(stock),
        "Stock": _number(stock),
        "stock": _number(stock),
        "stock_available": _number(stock),
        "stock_total": _number(part.get("stock_total")),
        "total_market_stock": _number(part.get("total_market_stock")),
        "Stock Data Sources": list(part.get("stock_data_sources") or []),
        "Stock Data Complete": bool(part.get("stock_data_complete")),
        "stock_data_complete": bool(part.get("stock_data_complete")),
        "Stock Coverage Note": stock_evidence_note(
            stock, part.get("stock_data_sources") or [],
            complete=bool(part.get("stock_data_complete")),
            matching_supplier_count=part.get("supplier_count"),
        ),
        "Unit Price": _number(price),
        "unit_price": _number(price),
        "Unit Price Currency": str(price_currency),
        "unit_price_currency": str(price_currency),
        "Lead Time Weeks": _number(part.get("lead_time_weeks")),
        "Lead Time Source": str(part.get("lead_time_source") or ""),
        "Lead Time Retrieved At": lead_time_retrieval,
        "Lead Time Evidence": lead_time_evidence,
        "Stock Evidence": stock_evidence,
        "Stock Retrieved At": max(stock_retrieval_times, default=""),
        "stock_retrieved_at": max(stock_retrieval_times, default=""),
        "Stock Aggregation": (
            "Sum of exact-MPN supplier stock; verify each source before procurement"
            if stock is not None and len(stock_sources) > 1
            else "Single supplier value"
            if stock is not None and stock_sources
            else "Not available"
        ),
        "Lifecycle": str(lifecycle),
        "Lifecycle Status": str(lifecycle),
        "lifecycle_status": str(lifecycle),
        "Lifecycle Evidence": lifecycle_evidence,
        "Lifecycle Retrieved At": max(
            (
                str(item.get("retrieved_at") or "").strip()
                for item in lifecycle_evidence
                if isinstance(item, dict) and str(item.get("retrieved_at") or "").strip()
            ),
            default="",
        ),
        "lifecycle_retrieved_at": max(
            (
                str(item.get("retrieved_at") or "").strip()
                for item in lifecycle_evidence
                if isinstance(item, dict) and str(item.get("retrieved_at") or "").strip()
            ),
            default="",
        ),
        "Lifecycle Conflict": bool(part.get("lifecycle_conflict")),
        "lifecycle_conflict": bool(part.get("lifecycle_conflict")),
        # Compliance declarations and formal lifecycle notices are passed
        # through only when the authorized source returned them. Identity
        # verification alone does not establish a compliance declaration.
        "compliance_evidence": dict(part.get("compliance_evidence") or {})
        if isinstance(part.get("compliance_evidence"), dict) else {},
        "rohs_status": str(part.get("rohs_status") or ""),
        "rohs_source_url": str(part.get("rohs_source_url") or ""),
        "rohs_evidence_class": str(part.get("rohs_evidence_class") or ""),
        "reach_status": str(part.get("reach_status") or ""),
        "reach_source_url": str(part.get("reach_source_url") or ""),
        "reach_evidence_class": str(part.get("reach_evidence_class") or ""),
        "pfas_status": str(part.get("pfas_status") or ""),
        "pfas_source_url": str(part.get("pfas_source_url") or ""),
        "pfas_evidence_class": str(part.get("pfas_evidence_class") or ""),
        "pcn_number": str(part.get("pcn_number") or part.get("pcn_id") or ""),
        "pcn_date": str(part.get("pcn_date") or ""),
        "pcn_status": str(part.get("pcn_status") or ""),
        "pcn_url": str(part.get("pcn_url") or ""),
        "pcn_evidence_class": str(part.get("pcn_evidence_class") or ""),
        "pcn_evidence": dict(part.get("pcn_evidence") or {})
        if isinstance(part.get("pcn_evidence"), dict) else {},
        "last_time_buy_date": str(part.get("last_time_buy_date") or ""),
        "end_of_life_date": str(part.get("end_of_life_date") or part.get("eol_date") or ""),
        "estimated_eol_years": _number(part.get("estimated_eol_years")),
        "lifecycle_event_evidence": dict(part.get("lifecycle_event_evidence") or {})
        if isinstance(part.get("lifecycle_event_evidence"), dict) else {},
        "Product URL": str(part.get("product_detail_url") or part.get("product_url") or part.get("source_url") or ""),
        "product_url": str(part.get("product_detail_url") or part.get("product_url") or part.get("source_url") or ""),
        "Product URL Source": str(part.get("product_detail_url_source") or supplier or ""),
        "product_url_source": str(part.get("product_detail_url_source") or supplier or ""),
        "Datasheet URL": str(part.get("datasheet_url") or part.get("datasheet") or ""),
        "datasheet_url": str(part.get("datasheet_url") or part.get("datasheet") or ""),
        "Supplier Offers": list(part.get("supplier_offers") or []),
        "Photo": str(part.get("image_url") or ""),
        "Has Alternates": bool(candidate_mpns),
        "Alternate Count": len(candidate_mpns),
        "Alternate Search Status": (
            str(part.get("alternate_search_status") or search_status)
            if search_alternatives else search_status
        ),
        "discovery_status": search_status,
        "Alternative Part Numbers": ", ".join(candidate_mpns),
        "Alternate Candidates": candidates,
        "alternate_candidates": candidates,
        "Supplier Data Verified": verified,
        "supplier_data_verified": verified,
        "Sourcing Updated At": str(part.get("retrieved_at") or part.get("updated_at") or ""),
        "retrieved_at": str(part.get("retrieved_at") or part.get("updated_at") or ""),
        "Risk Score": risk.get("risk_score"),
        "risk_score": risk.get("risk_score"),
        "Risk Level": risk.get("risk_level") or "Needs verification",
        "risk_level": risk.get("risk_level") or "Needs verification",
        "Risk Reasons": "; ".join(str(reason) for reason in reasons) or (
            "Supplier evidence is insufficient to assign a risk score"
            if risk.get("risk_level") == "Needs verification"
            else "No elevated risk indicators in the recorded evidence"
        ),
        "risk_reasons": reasons,
        "assessment_basis": part.get("assessment_basis") or "",
        "assessment_basis_note": part.get("assessment_basis_note") or "",
    }


def _needs_alternative_search(
    part: Mapping[str, Any], *, risk_result: Mapping[str, Any] | None = None
) -> bool:
    """Search alternates when verified evidence shows an actionable risk."""
    if not bool(part.get("supplier_data_verified")):
        # An unverified exact identity cannot support a meaningful alternate
        # search. Preserve the verification warning in the report and avoid
        # repeating slow supplier lookups for the same unsupported MPN.
        return False

    from src.risk_engine import calculate_risk

    risk = risk_result if risk_result is not None else calculate_risk(dict(part))
    risk_level = str(risk.get("risk_level") or "").casefold()
    lifecycle = str(part.get("lifecycle_status") or "").casefold()
    obsolete = any(term in lifecycle for term in ("obsolete", "end of life", "eol", "discontinued"))
    return risk_level == "high" or obsolete


def analyze_rows(
    frame: pd.DataFrame,
    *,
    progress_callback: Callable[..., None] | None = None,
    deferred_work: list[dict[str, Any]] | None = None,
    force_supplier_refresh: bool = False,
    resume_work: list[dict[str, Any]] | None = None,
    resume_snapshot: dict | None = None,
) -> list[dict[str, Any]]:
    """Check exact evidence once per identity and optionally defer alternate discovery."""
    records = [row.to_dict() for _, row in frame.iterrows()]
    total = len(records)
    if not records:
        return []

    supplier_parts: list[dict[str, Any] | None] = [None] * total
    completed_supplier_checks = 0
    active_supplier_checks: set[int] = set()
    progress_lock = threading.Lock()

    def load_supplier_evidence(index: int, row: Mapping[str, Any]) -> dict[str, Any] | None:
        nonlocal completed_supplier_checks
        label = str(row.get("mpn") or row.get("mpn_normalized") or f"component {index + 1}").strip()[:64]
        with progress_lock:
            active_supplier_checks.add(index)
            completed_snapshot = completed_supplier_checks
            active_snapshot = len(active_supplier_checks)
        if progress_callback:
            progress_callback(
                stage="suppliers",
                processed=completed_snapshot,
                total=total,
                active_count=active_snapshot,
                status_message=(
                    f"Checking exact supplier evidence for {label}; "
                    f"{active_snapshot} component checks are active."
                ),
            )
        try:
            from integrations.supplier_request_manager import supplier_primary_query_only
            key = discovery_identity(row)
            if resume_snapshot and key in resume_snapshot["parts"] and key not in resume_snapshot["deferred"]:
                return resume_snapshot["parts"][key], False
            with telemetry.capture_deferrals() as reasons, supplier_primary_query_only():
                part = _part_data_for_row(row, force_refresh=True) if force_supplier_refresh else _part_data_for_row(row)
                return part, bool(reasons)
        except Exception:
            return None, False
        finally:
            with progress_lock:
                active_supplier_checks.discard(index)

    groups: dict[str, list[int]] = {}
    for index, row in enumerate(records):
        key = discovery_identity(row)
        # Blank identities must never share a lookup.
        if not str(row.get("mpn") or row.get("mpn_normalized") or "").strip():
            key = f"missing:{index}"
        groups.setdefault(key, []).append(index)

    telemetry.primary_bom_counts(total, len(groups))

    # Row workers may wait on the independently paced provider queues. Keep
    # enough work in flight to overlap a Newark fallback with preferred-source
    # checks. Provider semaphores and shared rate limits remain authoritative.
    try:
        configured_workers = int(os.getenv("CADIVOR_BOM_SUPPLIER_WORKERS", "12"))
    except ValueError:
        configured_workers = 12
    workers = min(max(1, min(configured_workers, 16)), len(groups))
    from integrations.mouser_client import mouser_primary_batches
    from integrations.supplier_aggregator import mouser_prefetch_scope, prefetch_mouser_primary
    from src.bom_parser import bom_metadata_text
    snapshot_parts = {}
    deferred_keys = set()
    prefetched_mouser = {}
    with mouser_primary_batches(), mouser_prefetch_scope(prefetched_mouser), ThreadPoolExecutor(max_workers=workers) as executor:
        def prefetch_row(row):
            mpn = str(row.get("mpn") or row.get("mpn_normalized") or "").strip()
            maker = bom_metadata_text(
                row.get("manufacturer"), row.get("manufacturer_name"), row.get("mfr"), row.get("mfg")
            )
            return prefetch_mouser_primary(mpn, maker, force_refresh=force_supplier_refresh)

        # Finish the batched Mouser pass before spending any fallback quota.
        primary = [
            telemetry.submit(executor, prefetch_row, records[indices[0]])
            for indices in groups.values()
            if not (resume_snapshot and discovery_identity(records[indices[0]]) in resume_snapshot["parts"]
                    and discovery_identity(records[indices[0]]) not in resume_snapshot["deferred"])
        ]
        for future in as_completed(primary):
            try:
                entry = future.result()
                if entry:
                    key, value = entry
                    prefetched_mouser[key] = value
            except Exception:
                # The normal lookup path can recover or record the failure.
                pass
        futures = {
            telemetry.submit(executor, load_supplier_evidence, indices[0], records[indices[0]]): indices
            for indices in groups.values()
        }
        for future in as_completed(futures):
            indices = futures[future]
            try:
                part, was_deferred = future.result()
            except Exception:
                part, was_deferred = None, False
            key = discovery_identity(records[indices[0]])
            if part is not None:
                snapshot_parts[key] = part
            if was_deferred:
                deferred_keys.add(key)
            for index in indices:
                if part is not None:
                    # Keep line-specific quantities, descriptions and hierarchy intact.
                    row = records[index]
                    item = dict(part)
                    mpn = str(row.get("mpn") or row.get("mpn_normalized") or "").strip()
                    item.update(mpn=mpn, searched_part_number=mpn, quantity=row.get("quantity", 0))
                    if row.get("description"):
                        item["description"] = row["description"]
                    supplier_parts[index] = item
            with progress_lock:
                completed_supplier_checks += len(indices)
                completed_snapshot = completed_supplier_checks
                active_snapshot = len(active_supplier_checks)
            label = str(records[indices[0]].get("mpn") or f"component {indices[0] + 1}")[:64]
            if progress_callback:
                progress_callback(
                    stage="suppliers", processed=completed_snapshot, total=total,
                    active_count=active_snapshot,
                    status_message=f"Supplier evidence checked for {completed_snapshot}/{total} components (latest: {label}).",
                )

    if resume_work is not None and deferred_keys:
        resume_work.append({"rows": records, "parts": snapshot_parts, "deferred": sorted(deferred_keys)})

    results: list[dict[str, Any] | None] = [None] * total
    alternate_indices: list[int] = []
    from src.risk_engine import calculate_risk

    risk_by_index: dict[int, dict[str, Any]] = {}
    for index, (row, part) in enumerate(zip(records, supplier_parts)):
        if part is None:
            results[index] = _part_analysis_failure(row)
        else:
            # Scoring is evidence-aware and depends on each line's quantity.
            # Reuse it within this row for routing and rendering.
            risk = calculate_risk(part)
            risk_by_index[index] = risk
            if _needs_alternative_search(part, risk_result=risk):
                alternate_indices.append(index)
            else:
                results[index] = _part_analysis(
                    row, part_data=part, search_alternatives=False, risk_result=risk,
                )

    if deferred_work is not None:
        unique: dict[str, dict[str, Any]] = {}
        for index in alternate_indices:
            row, part = records[index], supplier_parts[index] or {}
            result = _part_analysis(row, part_data=part, search_alternatives=False,
                                    risk_result=risk_by_index[index])
            result["Alternate Search Status"] = "Queued for background discovery"
            result["discovery_status"] = "Queued for background discovery"
            results[index] = result
            key = discovery_identity(row)
            if key not in unique:
                unique[key] = {"key": key, "row": dict(row), "part": dict(part),
                               "priority": discovery_priority(part, risk_result=risk_by_index[index])}
        deferred_work.extend(sorted(unique.values(), key=lambda item: item["priority"]))
        if progress_callback:
            progress_callback(stage="finalizing", processed=total, total=total,
                              status_message="Saving the report. Alternate discovery will continue in the background.")
        return [row for row in results if row is not None]

    if progress_callback:
        if alternate_indices:
            progress_callback(
                stage="finalizing",
                processed=total,
                total=total,
                active_count=0,
                status_message=(
                    f"Supplier checks complete. Searching authorized alternates for "
                    f"{len(alternate_indices)} components with risk or incomplete evidence."
                ),
            )
        else:
            progress_callback(
                stage="finalizing",
                processed=total,
                total=total,
                active_count=0,
                status_message=(
                    f"Supplier checks complete for all {total} components. "
                    "Calculating the report summary."
                ),
            )

    if alternate_indices:
        active_alternate_checks: set[int] = set()
        alternate_lock = threading.Lock()

        def build_flagged_part(index: int) -> dict[str, Any]:
            with alternate_lock:
                active_alternate_checks.add(index)
                active_count = len(active_alternate_checks)
                completed_alternates = sum(
                    1 for item in alternate_indices if results[item] is not None
                )
            if progress_callback:
                progress_callback(
                    stage="finalizing",
                    processed=total,
                    total=total,
                    active_count=active_count,
                    status_message=(
                        f"Searching alternates for risk-flagged components: "
                        f"{completed_alternates}/{len(alternate_indices)} complete; "
                        f"{active_count} searches active."
                    ),
                )
            try:
                return _part_analysis(
                    records[index],
                    part_data=supplier_parts[index] or {},
                    search_alternatives=True,
                    risk_result=risk_by_index[index],
                )
            finally:
                with alternate_lock:
                    active_alternate_checks.discard(index)

        with ThreadPoolExecutor(max_workers=min(5, len(alternate_indices))) as executor:
            futures = {
                telemetry.submit(executor, build_flagged_part, index): index
                for index in alternate_indices
            }
            completed_alternates = 0
            for future in as_completed(futures):
                index = futures[future]
                try:
                    results[index] = future.result()
                except Exception:
                    results[index] = _part_analysis_failure(records[index])
                completed_alternates += 1
                if progress_callback:
                    progress_callback(
                        stage="finalizing",
                        processed=total,
                        total=total,
                        active_count=len(active_alternate_checks),
                        status_message=(
                            f"Alternate searches complete for {completed_alternates}/"
                            f"{len(alternate_indices)} flagged components."
                        ),
                    )

    return [row for row in results if row is not None]


def _part_analysis_failure(row: Mapping[str, Any]) -> dict[str, Any]:
    mpn = str(row.get("mpn") or row.get("mpn_normalized") or "").strip()
    quantity = row.get("quantity", 0)
    return {
        "MPN": mpn, "mpn": mpn,
        "Normalized MPN": str(row.get("mpn_normalized") or mpn),
        "mpn_normalized": str(row.get("mpn_normalized") or mpn),
        "Manufacturer": str(row.get("manufacturer") or ""),
        "manufacturer": str(row.get("manufacturer") or ""),
        "Manufacturer Part Number": "",
        "manufacturer_part_number": "",
        "Description": str(row.get("description") or ""),
        "description": str(row.get("description") or ""),
        "Quantity": quantity, "quantity": quantity,
        "Parent MPN": row.get("parent_mpn") or "", "parent_mpn": row.get("parent_mpn") or "",
        "Line Type": row.get("line_type") or "part", "line_type": row.get("line_type") or "part",
        "Quantity per Parent": row.get("quantity_per_parent", quantity),
        "quantity_per_parent": row.get("quantity_per_parent", quantity),
        "Effective Quantity": row.get("effective_quantity", quantity),
        "effective_quantity": row.get("effective_quantity", quantity),
        "Lifecycle": "Unknown", "Lifecycle Status": "Unknown", "lifecycle_status": "Unknown",
        "Risk Score": None, "risk_score": None,
        "Risk Level": "Needs verification", "risk_level": "Needs verification",
        "Risk Reasons": "Part analysis failed; risk could not be assessed from supplier evidence",
        "risk_reasons": ["Part analysis failed; risk could not be assessed from supplier evidence"],
        "Supplier Data Verified": False, "supplier_data_verified": False,
        "Supplier Sources Checked": "Supplier lookup failed",
        "supplier_sources_checked": "Supplier lookup failed",
        "Supplier Coverage Complete": False,
        "supplier_coverage_complete": False,
        "Stock Data Complete": False, "stock_data_complete": False,
        "Alternate Search Status": "Search unavailable",
        "Alternate Candidates": [], "alternate_candidates": [],
        "evidence_source": "missing", "evidence_class": "missing", "source": "",
    }


def find_replacements(mpn: str, manufacturer: str = "") -> dict[str, Any]:
    """Run the same Alternative Finder state machine used by the legacy UI."""
    from apps.api.manufacturer_identity import (
        choices_from_manufacturer_labels,
        distinct_manufacturer_labels,
        manufacturers_match,
        multi_brand_choices_for_mpn,
    )
    from src.alternative_finder_search import run_alternative_finder_search

    state: dict[str, Any] = {}
    requested_manufacturer = str(manufacturer or "").strip()
    status = run_alternative_finder_search(
        state,
        mpn,
        requested_manufacturer=requested_manufacturer,
    )
    result = state.get("alternative_finder_result")
    result = result if isinstance(result, dict) else {}
    original = result.get("original_data") if isinstance(result.get("original_data"), dict) else {}
    identity_blocked = False
    identity_review_only = False
    status_hint = str(original.get("identity_status") or "").strip()
    if status_hint == "ambiguous":
        identity_blocked = True
        original = dict(original)
        original["manufacturer"] = ""
        original["identity_verified"] = False
        original["identity_status"] = "ambiguous"
        if not original.get("identity_choices"):
            labels = distinct_manufacturer_labels(
                original.get("all_supplier_results") or [],
                fallback=original.get("resolved_manufacturer")
                or original.get("manufacturer"),
            )
            original["identity_choices"] = multi_brand_choices_for_mpn(mpn) or (
                choices_from_manufacturer_labels(mpn, labels) if labels else []
            )
    elif requested_manufacturer:
        resolved = str(original.get("manufacturer") or original.get("Manufacturer") or "").strip()
        identity_review_only = bool(
            original.get("identity_review_only")
            and status_hint == "unresolved"
            and not resolved
            and not original.get("identity_verified")
        )
        if status_hint == "manufacturer_mismatch" or (
            status_hint == "unresolved" and not identity_review_only
        ) or (
            resolved
            and not manufacturers_match(requested_manufacturer, resolved, mpn=mpn)
        ):
            # A known conflicting supplier identity must remain a hard stop.
            identity_blocked = True
            original = dict(original)
            original["identity_status"] = (
                status_hint
                if status_hint in {"manufacturer_mismatch", "unresolved"}
                else ("manufacturer_mismatch" if resolved else "unresolved")
            )
            original["requested_manufacturer"] = requested_manufacturer
            original["resolved_manufacturer"] = resolved
            original["manufacturer"] = ""
            original["identity_verified"] = False
            original["identity_review_only"] = False
        elif not resolved:
            # This path is enabled only by the search engine's explicit review-only
            # marker. Preserve leads, while keeping source identity unverified.
            identity_blocked = not identity_review_only
            original = dict(original)
            original["manufacturer"] = ""
            original["requested_manufacturer"] = requested_manufacturer
            original["identity_status"] = "unresolved"
            original["identity_verified"] = False
            original["identity_review_only"] = identity_review_only
        else:
            original = dict(original)
            original["identity_status"] = "matched"
            original["requested_manufacturer"] = requested_manufacturer
            original["identity_verified"] = True
    elif not requested_manufacturer:
        # No brand selected: if supplier hits span multiple manufacturers for this
        # MPN, require an explicit choice before any candidates are returned.
        labels = distinct_manufacturer_labels(
            original.get("all_supplier_results") or [],
            fallback=original.get("manufacturer") or original.get("Manufacturer"),
        )
        known = multi_brand_choices_for_mpn(mpn)
        if len(labels) > 1 or len(known) > 1:
            identity_blocked = True
            original = dict(original)
            original["manufacturer"] = ""
            original["identity_verified"] = False
            original["identity_status"] = "ambiguous"
            original["identity_choices"] = known or choices_from_manufacturer_labels(
                mpn, labels
            )
            original["resolved_manufacturer"] = str(
                original.get("resolved_manufacturer")
                or (labels[0] if labels else "")
            )
    candidates_raw = (
        []
        if identity_blocked
        else (result.get("candidates") if isinstance(result.get("candidates"), list) else [])
    )
    discovery = result.get("discovery_metadata") if isinstance(result.get("discovery_metadata"), dict) else {}
    if identity_review_only:
        discovery = dict(discovery)
        discovery["identity_review_only"] = True
        discovery["source_identity_verified"] = False

    def _project_candidate(
        candidate: dict[str, Any],
        *,
        family_bucket: str = "relevant",
    ) -> dict[str, Any]:
        candidate_mpn = str(candidate.get("Alternative Part") or candidate.get("manufacturer_part_number") or "").strip()
        classification = str(candidate.get("Classification") or candidate.get("Category") or "Unverified candidate")
        disposition = str(candidate.get("Candidate Disposition") or "Discovery lead only")
        identity_flag = (
            candidate.get("Source Identity Verified")
            if "Source Identity Verified" in candidate
            else candidate.get("source_identity_verified", candidate.get("supplier_data_verified"))
        )
        exact_source = (
            identity_flag is True
            or str(identity_flag or "").strip().casefold() in {"1", "true", "yes", "verified"}
        ) and not identity_review_only
        missing = [
            "datasheet-backed electrical, package, thermal, and qualification review",
        ]
        if not exact_source:
            missing.insert(0, "exact source MPN verification")
        lifecycle_status = str(candidate.get("Lifecycle") or "Unknown").strip() or "Unknown"
        lifecycle_evidence = list(
            candidate.get("Lifecycle Evidence")
            or candidate.get("lifecycle_evidence")
            or []
        )
        lifecycle_conflict = bool(
            candidate.get("Lifecycle Conflict")
            or candidate.get("lifecycle_conflict")
        )
        if family_bucket == "unfiltered":
            missing.insert(0, "component family / function match with the original part")
        elif family_bucket == "unclassified":
            missing.insert(0, "component family classification from datasheet or authorized listing")
        if lifecycle_conflict:
            missing.insert(0, "reconcile conflicting supplier lifecycle records")
        elif not lifecycle_status or lifecycle_status.casefold() in {"unknown", "not stated"}:
            missing.insert(0, "lifecycle status from authorized sources")
        fit = "supplier-listed candidate; qualification required"
        if family_bucket == "unfiltered":
            fit = "not qualified — different component family from the original"
        elif family_bucket == "unclassified":
            fit = "not qualified — component family not classified from available evidence"
        elif lifecycle_conflict or not lifecycle_status or lifecycle_status.casefold() in {"unknown", "not stated"}:
            fit = "not qualified — lifecycle evidence incomplete or conflicting"
        if identity_review_only:
            classification = "Needs verification"
            fit = "not qualified — source manufacturer identity is unverified"
            missing.insert(0, "confirm the source manufacturer against an authorized source")
        drop_in_flag = candidate.get(
            "drop_in_verified",
            candidate.get("Drop-In Verified", candidate.get("compatibility_verified")),
        )
        raw_drop_in_verified = (
            drop_in_flag is True
            or str(drop_in_flag or "").strip().casefold() in {"1", "true", "yes", "verified", "approved"}
            or str(candidate.get("drop_in_status") or candidate.get("Drop-In Status") or "").strip().casefold()
            in {"verified", "approved", "qualified", "drop-in verified"}
        )
        drop_in_verified = bool(raw_drop_in_verified and exact_source and not identity_review_only)
        stock_value = _number(candidate.get("Stock", candidate.get("stock_total")))
        price_value = _number(candidate.get("Unit Price", candidate.get("unit_price")))
        if price_value is not None and price_value <= 0:
            price_value = None
        compliance = candidate.get("compliance_evidence")
        lead_time_fields = _candidate_lead_time_fields(
            candidate,
            exact_source=exact_source,
            lifecycle_status=lifecycle_status,
            lifecycle_evidence=lifecycle_evidence,
            lifecycle_conflict=lifecycle_conflict,
        )
        return {
            "mpn": candidate_mpn,
            "manufacturer": str(candidate.get("Manufacturer") or ""),
            "description": str(candidate.get("description") or ""),
            "rationale": (
                f"Catalog lead only. The source manufacturer identity for {mpn} is unverified; "
                "confirm it against an authorized source before assessing this lead."
                if identity_review_only
                else str(candidate.get("Recommendation") or candidate.get("Compatibility Notes") or disposition)
            ),
            "fit": fit,
            "classification": classification,
            "primary_category": str(
                candidate.get("primary_category")
                or candidate.get("Primary Category")
                or candidate.get("Category")
                or ""
            ),
            "package": str(
                candidate.get("package")
                or candidate.get("Package")
                or candidate.get("package_case")
                or candidate.get("Footprint")
                or ""
            ),
            "drop_in_verified": drop_in_verified,
            "drop_in_status": str(
                candidate.get("drop_in_status")
                or candidate.get("Drop-In Status")
                or ("Verified" if drop_in_verified else "")
            ),
            "compatibility_verdict": str(
                candidate.get("compatibility_verdict")
                or candidate.get("Compatibility Verdict")
                or ""
            ),
            "comparison_rows": [
                dict(item)
                for item in candidate.get("comparison_rows", candidate.get("Comparison Rows", []))
                if isinstance(item, dict)
            ] if isinstance(candidate.get("comparison_rows", candidate.get("Comparison Rows", [])), list) else [],
            "comparison_family": str(candidate.get("comparison_family") or candidate.get("Comparison Family") or ""),
            "missing_evidence": missing,
            "evidence_class": "live-authorized-supplier" if exact_source else "missing",
            "source": str(candidate.get("Evidence Source") or candidate.get("Supplier") or ""),
            "lifecycle_status": lifecycle_status,
            "lifecycle_evidence": lifecycle_evidence,
            "lifecycle_conflict": lifecycle_conflict,
            "product_url": str(candidate.get("Product URL") or candidate.get("Source URL") or ""),
            "datasheet_url": str(candidate.get("Datasheet URL") or ""),
            "stock": stock_value if exact_source else None,
            "unit_price": price_value if exact_source else None,
            "currency": str(candidate.get("unit_price_currency") or candidate.get("currency") or candidate.get("Currency") or ""),
            **lead_time_fields,
            "retrieved_at": str(candidate.get("Retrieved At") or candidate.get("retrieved_at") or ""),
            "field_sources": dict(candidate.get("field_sources") or {}) if isinstance(candidate.get("field_sources"), dict) else {},
            "compliance_evidence": dict(compliance or {}) if exact_source and isinstance(compliance, dict) else {},
            "recommendation_score": candidate.get("Recommendation Score"),
            "source_identity_verified": exact_source,
            "discovery_channel": str(candidate.get("discovery_channel") or ""),
            "compare_href_query": f"part_a={mpn}&part_b={candidate_mpn}",
        }

    original_for_family = {
        **original,
        "manufacturer_part_number": str(original.get("manufacturer_part_number") or mpn).strip(),
        "description": original.get("description") or "",
        "primary_category": original.get("primary_category") or original.get("Category") or "",
    }
    # Re-partition presentation rows; also surface AF-search unclassified/unfiltered leads.
    # Deduplicate by canonical MPN across all buckets while retaining per-supplier offers.
    relevant_raw: list[dict[str, Any]] = []
    unclassified_raw: list[dict[str, Any]] = []
    unfiltered_raw: list[dict[str, Any]] = []
    from src.alternative_classification import (
        classify_candidate_family_bucket,
        normalize_mpn_for_comparison,
    )

    _BUCKET_PRIORITY = {"relevant": 0, "unclassified": 1, "unfiltered": 2}
    seen_by_key: dict[str, dict[str, Any]] = {}

    def _offer_from_candidate(candidate: dict[str, Any], projected: dict[str, Any]) -> dict[str, Any]:
        return {
            "source": projected.get("source") or str(candidate.get("Supplier") or ""),
            "product_url": projected.get("product_url") or "",
            "datasheet_url": projected.get("datasheet_url") or "",
            "lifecycle_status": projected.get("lifecycle_status") or "Unknown",
            "lifecycle_conflict": bool(projected.get("lifecycle_conflict")),
            "evidence_class": projected.get("evidence_class") or "missing",
            "stock": projected.get("stock"),
            "unit_price": projected.get("unit_price"),
            "currency": projected.get("currency") or "",
            "lead_time_weeks": projected.get("lead_time_weeks"),
            "lead_time_source": projected.get("lead_time_source") or "",
            "lead_time_status": projected.get("lead_time_status") or "not-returned",
            "retrieved_at": projected.get("retrieved_at") or "",
            "field_sources": dict(projected.get("field_sources") or {}),
            "compliance_evidence": dict(projected.get("compliance_evidence") or {}),
            "recommendation_score": projected.get("recommendation_score"),
        }

    def _merge_into_existing(
        existing: dict[str, Any],
        projected: dict[str, Any],
        *,
        bucket: str,
        candidate: dict[str, Any],
    ) -> None:
        offers = list(existing.get("supplier_offers") or [])
        offer = _offer_from_candidate(candidate, projected)
        offer_key = (
            str(offer.get("source") or "").casefold(),
            str(offer.get("product_url") or "").casefold(),
        )
        if offer_key != ("", "") and not any(
            (
                str(row.get("source") or "").casefold(),
                str(row.get("product_url") or "").casefold(),
            )
            == offer_key
            for row in offers
        ):
            offers.append(offer)
        existing["supplier_offers"] = offers

        existing_life = str(existing.get("lifecycle_status") or "").strip()
        new_life = str(projected.get("lifecycle_status") or "").strip()
        known = {
            value.casefold()
            for value in (existing_life, new_life)
            if value and value.casefold() not in {"unknown", "not stated", ""}
        }
        if (
            bool(projected.get("lifecycle_conflict"))
            or bool(existing.get("lifecycle_conflict"))
            or len(known) > 1
        ):
            existing["lifecycle_conflict"] = True
            evidence = list(existing.get("lifecycle_evidence") or [])
            for item in projected.get("lifecycle_evidence") or []:
                if item not in evidence:
                    evidence.append(item)
            if existing_life and new_life and existing_life.casefold() != new_life.casefold():
                note = f"Conflicting lifecycle records: {existing_life} vs {new_life}"
                if note not in evidence:
                    evidence.append(note)
            existing["lifecycle_evidence"] = evidence
            missing = list(existing.get("missing_evidence") or [])
            conflict_note = "reconcile conflicting supplier lifecycle records"
            if conflict_note not in missing:
                missing.insert(0, conflict_note)
            existing["missing_evidence"] = missing
            existing["fit"] = "not qualified — lifecycle evidence incomplete or conflicting"

        # Prefer a more specific family bucket when the same MPN appears again.
        current_bucket = str(existing.get("_bucket") or "unclassified")
        if _BUCKET_PRIORITY.get(bucket, 9) < _BUCKET_PRIORITY.get(current_bucket, 9):
            existing["_bucket"] = bucket
            for key in (
                "fit",
                "classification",
                "rationale",
                "evidence_class",
                "source",
                "product_url",
                "datasheet_url",
                "recommendation_score",
                "source_identity_verified",
            ):
                if projected.get(key) not in (None, ""):
                    existing[key] = projected.get(key)

    def _ingest(candidate: dict[str, Any], *, force_bucket: str | None = None) -> None:
        candidate_mpn = str(
            candidate.get("Alternative Part") or candidate.get("manufacturer_part_number") or ""
        ).strip()
        key = normalize_mpn_for_comparison(candidate_mpn)
        orig_key = normalize_mpn_for_comparison(mpn)
        if not candidate_mpn or not key or key == orig_key:
            return
        family_row = {
            **candidate,
            "manufacturer_part_number": candidate_mpn,
            "description": candidate.get("description") or candidate.get("Description") or "",
            "primary_category": candidate.get("primary_category") or candidate.get("Category") or "",
            "Category": candidate.get("Category") or "",
        }
        try:
            bucket = force_bucket or classify_candidate_family_bucket(
                original_for_family, family_row
            )
        except Exception:
            bucket = "unclassified"
        if bucket not in {"relevant", "unfiltered"}:
            bucket = "unclassified"
        projected = _project_candidate(family_row, family_bucket=bucket)
        existing = seen_by_key.get(key)
        if existing is not None:
            _merge_into_existing(existing, projected, bucket=bucket, candidate=candidate)
            return
        projected["_bucket"] = bucket
        projected["supplier_offers"] = [_offer_from_candidate(candidate, projected)]
        seen_by_key[key] = projected

    for candidate in candidates_raw:
        if isinstance(candidate, dict):
            _ingest(
                candidate,
                force_bucket="unclassified" if identity_review_only else None,
            )
    for candidate in discovery.get("unclassified_leads") or []:
        if isinstance(candidate, dict):
            _ingest(candidate, force_bucket="unclassified")
    for candidate in discovery.get("unfiltered_leads") or []:
        if isinstance(candidate, dict):
            _ingest(candidate, force_bucket="unfiltered")

    for projected in seen_by_key.values():
        bucket = str(projected.pop("_bucket", "unclassified") or "unclassified")
        if bucket == "relevant":
            relevant_raw.append(projected)
        elif bucket == "unfiltered":
            unfiltered_raw.append(projected)
        else:
            unclassified_raw.append(projected)

    candidates = relevant_raw
    unclassified_leads = unclassified_raw
    unfiltered_leads = unfiltered_raw
    separated_leads = unclassified_leads or unfiltered_leads

    provider_status = discovery.get("providers") if isinstance(discovery.get("providers"), dict) else {}
    missing = []
    if not original.get("supplier_data_verified"):
        missing.append("exact authorized-distributor lookup for the requested part")
    for provider, state_row in provider_status.items():
        if not isinstance(state_row, dict):
            continue
        if any(str(state_row.get(key) or "").casefold() in {"not_configured", "error", "timeout"} for key in ("lookup", "catalog", "substitutions")):
            message = str(state_row.get("message") or f"{provider} search coverage is incomplete")
            if message not in missing:
                missing.append(message)
    if not candidates and not separated_leads:
        missing.append("supplier-listed replacement candidates")
    elif not candidates and separated_leads:
        missing.append(
            "same-family replacement candidates (unclassified/cross-family leads were separated)"
        )
    missing.append("datasheet-backed fit scoring")

    from src.alternative_finder_state import resolve_search_outcome, search_outcome_label

    if identity_review_only:
        search_outcome = resolve_search_outcome(
            [],
            has_incomplete_evidence=True,
            discovery=discovery,
            catalog_lead_count=len(unclassified_leads) + len(unfiltered_leads),
        )
    else:
        search_outcome = str(
            status.get("search_outcome") or result.get("search_outcome") or "failure"
        )
    return {
        "status": str(status.get("status") or result.get("status") or "failed"),
        "search_outcome": search_outcome,
        # Recompute from projected candidates so "Verified…" never appears when
        # no Compatible / verified-fit row is present in the API payload.
        "search_outcome_label": search_outcome_label(
            search_outcome,
            candidates=[] if identity_review_only else candidates,
        ),
        "requested_mpn": str(mpn).strip(),
        "identity_review_only": bool(original.get("identity_review_only")),
        "original": {
            "mpn": str(original.get("manufacturer_part_number") or mpn).strip(),
            "manufacturer": str(original.get("manufacturer") or ""),
            "description": str(original.get("description") or ""),
            "lifecycle_status": str(original.get("lifecycle_status") or "Unknown"),
            "lifecycle_evidence": list(original.get("lifecycle_evidence") or []),
            "lifecycle_conflict": bool(original.get("lifecycle_conflict")),
            "source": str(original.get("source") or ""),
            "supplier_data_verified": bool(original.get("supplier_data_verified")),
            "identity_status": str(original.get("identity_status") or ""),
            "identity_verified": bool(original.get("identity_verified")),
            "identity_review_only": bool(original.get("identity_review_only")),
            "requested_manufacturer": str(original.get("requested_manufacturer") or ""),
            "resolved_manufacturer": str(original.get("resolved_manufacturer") or ""),
            "identity_choices": list(original.get("identity_choices") or []),
            "all_supplier_results": list(original.get("all_supplier_results") or []),
            "risk": result.get("original_risk") if isinstance(result.get("original_risk"), dict) else {},
        },
        "candidates": candidates,
        "unclassified_leads": unclassified_leads,
        "unfiltered_leads": unfiltered_leads,
        "discovery": discovery,
        "missing_evidence": missing,
        "mode": "legacy-supplier-engine",
        "live_lookups_enabled": configured_supplier_count() > 0,
        "gap": (
            "Candidate parts are research leads, not approved substitutes. Confirm identity, electrical limits, package, lifecycle, and qualification requirements against current manufacturer documentation."
            if candidates or separated_leads
            else "No verified replacement was found in this search. Check current manufacturer documentation and authorized distributors before changing the design."
        ),
    }
