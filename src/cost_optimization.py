"""Cadivor Milestone 21.0 — Cost Optimization.

Uses saved BOM component records to identify priced spend, purchasing
leverage, missing cost data, and estimated cost-reduction opportunities. Part
photos are optional and appear when saved records contain a trusted image URL.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import html
import math
from typing import Any, Callable, Dict, Iterable, List

import pandas as pd
import streamlit as st

from src.ui.cadivor_design_system import cadivor_engineering_dataframe
from src.part_images import part_image_markup, part_image_source


def _verified_stock(row: Dict[str, Any], mpn: str) -> int | None:
    """Reconcile stock only from exact, timestamped authorized supplier rows."""
    from datetime import datetime
    from integrations.stock_coercion import parse_stock_total
    from src.normalizer import normalize_part_number

    observations = _first(row, "stock_evidence", "Stock Evidence", default=[]) or []
    if isinstance(observations, dict):
        observations = [observations]
    trusted = []
    authorized = {"digikey", "digikeyelectronics", "mouser", "mouserelectronics", "newark", "element14", "farnell", "nexarsupply"}
    for item in observations if isinstance(observations, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        source = "".join(ch for ch in str(item.get("source") or item.get("supplier") or "").casefold() if ch.isalnum())
        try:
            retrieved = datetime.fromisoformat(str(item.get("retrieved_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if (
            source not in authorized
            or not item.get("mpn")
            or normalize_part_number(str(item.get("mpn"))) != normalize_part_number(mpn)
            or retrieved.tzinfo is None
        ):
            continue
        quantity = parse_stock_total(item.get("stock", item.get("stock_total")))
        if quantity is not None:
            trusted.append(int(quantity))
    reported = parse_stock_total(_first(row, "stock_available", "Stock Available", "Total Market Stock", "total_market_stock", "stock"))
    if trusted and reported is not None and sum(trusted) == reported:
        return int(reported)
    return None


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    value = str(value).strip()
    return value or default


def _number(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_money(value: Any, currency: str = "") -> str:
    amount = _number(value, 0.0)
    code = _text(currency).upper()
    if code == "USD":
        return "$" + format(amount, ",.2f")
    return f"{code or 'Currency not recorded'} {amount:,.2f}"


def _first(row: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return default


def _select_user_entered_quote(
    quotes: Iterable[Dict[str, Any]],
    *,
    mpn: str,
    quantity: int,
    preferred_currency: str = "",
) -> Dict[str, Any] | None:
    """Choose an applicable uploaded price without treating it as verified."""
    from datetime import date
    from src.normalizer import normalize_part_number

    wanted_mpn = normalize_part_number(mpn)
    today = date.today().isoformat()
    candidates: list[Dict[str, Any]] = []
    for quote in quotes:
        if not isinstance(quote, dict):
            continue
        if normalize_part_number(str(quote.get("requested_mpn") or "")) != wanted_mpn:
            continue
        if normalize_part_number(str(quote.get("offered_mpn") or "")) != wanted_mpn:
            continue
        if quote.get("identity_status") not in {"exact_part", "manufacturer_unconfirmed"}:
            continue
        valid_until = str(quote.get("valid_until") or "").strip()
        if valid_until and valid_until < today:
            continue
        minimum_order = _optional_number(quote.get("minimum_order_quantity"))
        purchase_quantity = max(int(quantity), int(math.ceil(minimum_order or 0)))
        pack_quantity = _optional_number(quote.get("pack_quantity"))
        if pack_quantity is not None:
            pack_size = max(1, int(math.ceil(pack_quantity)))
            purchase_quantity = ((purchase_quantity + pack_size - 1) // pack_size) * pack_size
        breaks = quote.get("price_breaks") if isinstance(quote.get("price_breaks"), list) else []
        applicable_breaks: list[tuple[int, float]] = []
        for price_break in breaks:
            if not isinstance(price_break, dict):
                continue
            try:
                threshold = int(float(price_break.get("quantity")))
                price = float(price_break.get("unit_price"))
            except (TypeError, ValueError, OverflowError):
                continue
            if threshold > 0 and threshold <= purchase_quantity and price > 0:
                applicable_breaks.append((threshold, price))
        if not applicable_breaks:
            try:
                threshold = int(float(quote.get("price_break_quantity") or 1))
                price = float(quote.get("unit_price"))
            except (TypeError, ValueError, OverflowError):
                continue
            if threshold <= 0 or threshold > purchase_quantity or price <= 0:
                continue
            applicable_breaks.append((threshold, price))
        threshold, price = max(applicable_breaks, key=lambda item: item[0])
        currency = str(quote.get("currency") or "").strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            continue
        candidates.append({
            **quote,
            "mpn": str(quote.get("offered_mpn") or mpn),
            "distributor": str(quote.get("supplier") or "User price sheet").strip(),
            "unit_price": price,
            "currency": currency,
            "price_break_quantity": threshold,
            "required_quantity": int(quantity),
            "purchase_quantity": int(purchase_quantity),
            "extra_quantity": max(0, int(purchase_quantity) - int(quantity)),
            "retrieved_at": str(quote.get("created_at") or ""),
            "product_url": str(quote.get("source_url") or ""),
            "source_kind": "user-entered",
        })
    if not candidates:
        return None
    preferred = str(preferred_currency or "").strip().upper()
    currencies = {candidate["currency"] for candidate in candidates}
    if preferred in currencies:
        candidates = [candidate for candidate in candidates if candidate["currency"] == preferred]
    elif len(currencies) > 1:
        # Never silently choose or convert between currencies.
        return None
    candidates.sort(key=lambda candidate: (float(candidate["unit_price"]), str(candidate.get("created_at") or "")))
    return candidates[0]


def _latest_user_quote_records(quotes: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the latest saved quote set for each supplier and currency.

    Rows from one spreadsheet import share a batch id, so all of its price
    tiers survive together while a newer upload supersedes that supplier's
    older sheet rows. Separately recorded suppliers remain comparable.
    """
    groups: Dict[tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for index, quote in enumerate(quotes or []):
        if not isinstance(quote, dict):
            continue
        supplier = _text(quote.get("supplier"), "User price sheet").casefold()
        currency = _text(quote.get("currency")).upper()
        batch = _text(quote.get("import_batch_id"))
        group_id = f"batch:{batch}" if batch else f"record:{_text(quote.get('quote_id') or quote.get('id'), str(index))}"
        groups[(supplier, currency, group_id)].append(quote)

    latest_by_source: Dict[tuple[str, str], tuple[str, List[Dict[str, Any]]]] = {}
    for (supplier, currency, _), records in groups.items():
        created = max((_text(row.get("created_at")) for row in records), default="")
        key = (supplier, currency)
        current = latest_by_source.get(key)
        if current is None or created > current[0]:
            latest_by_source[key] = (created, records)
        elif created == current[0]:
            latest_by_source[key] = (created, current[1] + records)
    return [record for _, records in latest_by_source.values() for record in records]


def _lifecycle_guardrail(value: Any) -> str:
    status = _text(value, "Unknown").casefold()
    if any(term in status for term in ("obsolete", "eol", "end of life", "nrnd", "not recommended", "discontinued")):
        return f"Lifecycle risk · {_text(value, 'Unknown')}"
    if status in {"active", "production", "in production", "preferred"}:
        return "Active"
    return "Lifecycle needs verification"


def _compliance_guardrail(part: Dict[str, Any], mpn: str) -> str:
    """Require exact-MPN, current supplier declarations for a verified label."""
    from datetime import datetime, timezone
    from src.normalizer import normalize_part_number

    root = part.get("compliance_evidence")
    root = root if isinstance(root, dict) else {}
    now = datetime.now(timezone.utc)
    values: list[str] = []
    for key in ("rohs", "reach"):
        item = root.get(key) if isinstance(root.get(key), dict) else {}
        value = _text(item.get("reported_value") or item.get("status") or part.get(f"{key}_status"))
        if not value:
            return "RoHS / REACH needs verification"
        if any(term in value.casefold() for term in ("non-compliant", "not compliant", "restricted", "exceed")):
            return f"Compliance risk · {key.upper()} {value}"
        item_mpn = _text(item.get("mpn"), mpn)
        try:
            retrieved = datetime.fromisoformat(str(item.get("retrieved_at") or "").replace("Z", "+00:00"))
        except ValueError:
            return "RoHS / REACH needs verification"
        if (
            item.get("evidence_class") != "live-authorized-supplier"
            or normalize_part_number(item_mpn) != normalize_part_number(mpn)
            or retrieved.tzinfo is None
            or (now - retrieved.astimezone(timezone.utc)).total_seconds() < 0
            or (now - retrieved.astimezone(timezone.utc)).total_seconds() > 24 * 60 * 60
            or item.get("conflict") is True
            or item.get("partial") is True
        ):
            return "RoHS / REACH needs verification"
        values.append(value)
    return "RoHS / REACH verified"


def _current_supplier_snapshot(value: Any) -> bool:
    """Return true only for a timezone-aware supplier record no older than one day."""
    from datetime import datetime, timezone

    try:
        retrieved = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    if retrieved.tzinfo is None:
        return False
    age = (datetime.now(timezone.utc) - retrieved.astimezone(timezone.utc)).total_seconds()
    return 0 <= age <= 24 * 60 * 60


def _verified_drop_in_candidate(candidate: Dict[str, Any], mpn: str) -> bool:
    """Require explicit fit approval plus fresh, exact-source lifecycle evidence."""
    lifecycle = _lifecycle_guardrail(
        candidate.get("lifecycle_status") or candidate.get("lifecycle") or candidate.get("Lifecycle")
    )
    identity_verified = (
        candidate.get("source_identity_verified") is True
        or candidate.get("supplier_data_verified") is True
    )
    return bool(
        candidate.get("drop_in_verified") is True
        and identity_verified
        and lifecycle == "Active"
        and candidate.get("lifecycle_conflict") is not True
        and _current_supplier_snapshot(candidate.get("retrieved_at"))
        and _compliance_guardrail(candidate, mpn) == "RoHS / REACH verified"
    )


def _stock_guardrail(stock: Any, quantity: int) -> str:
    amount = _optional_number(stock)
    if amount is None:
        return "Stock needs verification"
    if amount < quantity:
        return f"Stock short · {int(amount):,} available for {quantity:,} needed"
    return f"Stock covers order · {int(amount):,} available"


def _guardrail_level(
    lifecycle: str,
    compliance: str,
    stock: str,
    supplier_coverage: str = "",
    lead_time: str = "",
) -> str:
    if "risk" in lifecycle.casefold() or "risk" in compliance.casefold():
        return "Risk"
    if (
        "needs verification" in lifecycle.casefold()
        or "needs verification" in compliance.casefold()
        or "needs verification" in stock.casefold()
        or "short" in stock.casefold()
        or "single" in supplier_coverage.casefold()
        or "needs verification" in lead_time.casefold()
        or "penalty" in lead_time.casefold()
    ):
        return "Needs verification"
    return "Clear"


def _worst_lead(offer: Dict[str, Any] | None, evidence: Dict[str, Any] | None = None) -> float | None:
    evidence = evidence if isinstance(evidence, dict) else {}
    values = [
        _optional_number(item.get("weeks"))
        for item in evidence.get("lead_time_evidence", [])
        if isinstance(item, dict)
    ]
    values = [value for value in values if value is not None]
    if values:
        return max(values)
    return _optional_number((offer or {}).get("lead_time_weeks"))


def build_cost_optimization(
    analyses: Iterable[Dict[str, Any]],
    parts: Iterable[Dict[str, Any]],
    build_quantity: int = 100,
    target_unit_cost: float | None = None,
    user_entered_quotes: Iterable[Dict[str, Any]] = (),
    decision_records: Iterable[Dict[str, Any]] = (),
    portfolio_analyses: Iterable[Dict[str, Any]] = (),
    portfolio_parts: Iterable[Dict[str, Any]] = (),
    portfolio_quotes: Iterable[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    analyses = list(analyses or [])
    parts = list(parts or [])
    decision_records = [row for row in (decision_records or []) if isinstance(row, dict)]
    portfolio_analyses = [row for row in (portfolio_analyses or []) if isinstance(row, dict)]
    portfolio_parts = [row for row in (portfolio_parts or []) if isinstance(row, dict)]
    portfolio_quotes = [row for row in (portfolio_quotes or []) if isinstance(row, dict)]
    build_qty = max(1, int(build_quantity or 1))
    target = _optional_number(target_unit_cost)

    analysis_lookup = {
        _text(row.get("id")): _text(
            row.get("project_name") or row.get("name") or row.get("filename"),
            "Saved BOM",
        )
        for row in analyses
    }

    from src.saved_bom_cost import normalize_saved_offers, select_supplier_offer
    from src.normalizer import normalize_part_number
    from src.alternate_candidate_evidence import normalize_candidate_evidence

    quote_lookup: Dict[tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for quote in user_entered_quotes or []:
        if not isinstance(quote, dict):
            continue
        quote_lookup[(
            _text(quote.get("analysis_id")),
            normalize_part_number(str(quote.get("requested_mpn") or "")),
            _text(quote.get("requested_manufacturer")).casefold(),
        )].append(quote)
    portfolio_quote_lookup: Dict[tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for quote in portfolio_quotes:
        if not isinstance(quote, dict):
            continue
        portfolio_quote_lookup[(
            _text(quote.get("analysis_id")),
            normalize_part_number(str(quote.get("requested_mpn") or "")),
            _text(quote.get("requested_manufacturer")).casefold(),
        )].append(quote)

    def effective_purchase_quantity(offer: Dict[str, Any], required_quantity: int) -> int:
        """Apply recorded MOQ and order multiple before evaluating price tiers."""
        required = max(0, int(required_quantity))
        minimum = _optional_number(
            offer.get("minimum_order_quantity")
            or offer.get("min_order_quantity")
            or offer.get("minimum_order")
            or offer.get("moq")
        )
        pack = _optional_number(
            offer.get("pack_quantity")
            or offer.get("order_multiple")
            or offer.get("order_increment")
            or offer.get("package_quantity")
            or offer.get("reel_quantity")
            or offer.get("standard_pack_quantity")
        )
        purchase = max(required, int(math.ceil(minimum or 0)))
        if pack:
            pack_size = max(1, int(math.ceil(pack)))
            purchase = ((purchase + pack_size - 1) // pack_size) * pack_size
        return purchase

    def select_cost_offer(
        offers: Iterable[Dict[str, Any]],
        *,
        mpn: str,
        quantity: int,
        supplier: str = "",
        currency: str = "",
    ) -> Dict[str, Any] | None:
        """Select a current exact-MPN offer by total invoice after MOQ/pack rules."""
        offer_rows = [offer for offer in offers if isinstance(offer, dict)]
        offered_currencies = {
            str(offer.get("currency") or "").strip().upper()
            for offer in offer_rows
            if (not supplier or str(offer.get("distributor") or "").casefold() == supplier.casefold())
            and str(offer.get("currency") or "").strip()
        }
        wanted_currency = str(currency or "").strip().upper()
        if wanted_currency:
            offered_currencies = {value for value in offered_currencies if value == wanted_currency}
        elif len(offered_currencies) > 1:
            return None
        resolved_currency = wanted_currency or next(iter(offered_currencies), "")
        candidates = []
        for offer in offer_rows:
            offer_supplier = str(offer.get("distributor") or "")
            if resolved_currency and str(offer.get("currency") or "").upper() != resolved_currency:
                continue
            purchase_quantity = effective_purchase_quantity(offer, quantity)
            selected = select_supplier_offer(
                [offer],
                mpn=mpn,
                supplier=supplier or offer_supplier,
                unit_price=offer.get("unit_price"),
                currency=resolved_currency or offer.get("currency"),
                quantity=purchase_quantity,
            )
            if not selected or selected.get("quantity_break_applies") is not True:
                continue
            selected["required_quantity"] = max(0, int(quantity))
            selected["purchase_quantity"] = purchase_quantity
            selected["extra_quantity"] = max(0, purchase_quantity - int(quantity))
            candidates.append(selected)
        if not candidates:
            return None
        candidates.sort(key=lambda item: (
            float(item.get("unit_price") or 0) * int(item.get("purchase_quantity") or quantity),
            float(item.get("unit_price") or 0),
            int(item.get("price_break_quantity") or 0),
        ))
        return candidates[0]

    def identity(part_number: str, manufacturer: str, index: int) -> tuple[str, str]:
        normalized_mpn = normalize_part_number(part_number)
        if not normalized_mpn or normalized_mpn in {"UNKNOWN", "N/A"}:
            normalized_mpn = f"__row_{index}"
        return normalized_mpn, manufacturer.casefold()

    demand_by_identity: Dict[tuple[str, str], int] = defaultdict(int)
    for index, row in enumerate(parts):
        part_number = _text(_first(row, "mpn", "MPN", "part_number"), "Unknown")
        manufacturer = _text(row.get("manufacturer"), "Unknown")
        qty = max(0, int(_number(_first(
            row, "effective_quantity", "Effective Quantity", "quantity", "Quantity", "qty", "required_quantity"
        ), 0)))
        demand_by_identity[identity(part_number, manufacturer, index)] += qty * build_qty

    normalized: List[Dict[str, Any]] = []
    for index, row in enumerate(parts):
        analysis_id = _text(row.get("analysis_id"))
        raw_qty = _number(_first(
            row, "effective_quantity", "Effective Quantity", "quantity", "Quantity", "qty", "required_quantity"
        ), 0)
        qty = max(0, int(raw_qty))
        part_number = _text(_first(row, "mpn", "MPN", "part_number"), "Unknown")
        manufacturer = _text(row.get("manufacturer"), "Unknown")
        order_qty = demand_by_identity[identity(part_number, manufacturer, index)]
        raw_offers = _first(row, "supplier_offers", "Supplier Offers", default=[])
        offers = normalize_saved_offers(raw_offers, mpn=part_number)

        all_verified_offers = []
        for offer in offers:
            verified = select_supplier_offer(
                [offer],
                mpn=part_number,
                supplier=str(offer.get("distributor") or ""),
                unit_price=offer.get("unit_price"),
                currency=offer.get("currency"),
                quantity=None,
            )
            if verified:
                all_verified_offers.append(verified)

        quantity_offers = []
        for supplier_name in dict.fromkeys(str(item.get("distributor") or "") for item in all_verified_offers):
            selected = select_cost_offer(
                all_verified_offers,
                mpn=part_number,
                supplier=supplier_name,
                quantity=order_qty,
                currency=str(_first(row, "unit_price_currency", "Unit Price Currency", "currency", "Currency") or "").upper(),
            )
            if selected:
                quantity_offers.append(selected)

        selected_supplier = _text(_first(
            row, "price_source", "Price Source", "primary_supplier", "supplier", "best_source"
        ))
        raw_price = _first(row, "unit_price", "Unit Price", "price", "best_price")
        raw_currency = _text(_first(
            row, "unit_price_currency", "Unit Price Currency", "currency", "Currency"
        )).upper()
        current_quote = select_cost_offer(
            all_verified_offers,
            mpn=part_number,
            supplier=selected_supplier,
            currency=raw_currency,
            quantity=order_qty,
        )
        if current_quote is None and not selected_supplier:
            current_quote = select_cost_offer(
                all_verified_offers,
                mpn=part_number,
                quantity=order_qty,
                currency=raw_currency,
            )

        report_manufacturer = _text(row.get("manufacturer")).casefold()
        part_user_quotes = _latest_user_quote_records(
            quote_lookup.get((analysis_id, normalize_part_number(part_number), report_manufacturer), [])
        )
        manual_quote = _select_user_entered_quote(
            part_user_quotes,
            mpn=part_number,
            quantity=order_qty,
            preferred_currency=raw_currency,
        )
        if manual_quote:
            # A user-uploaded sheet is explicit price input for this saved BOM.
            # Keep its provenance separate from API-verified supplier offers.
            current_quote = manual_quote

        unit_price = float(current_quote["unit_price"]) if current_quote else 0.0
        currency = str(current_quote.get("currency") or "") if current_quote else ""
        verified_supplier = str(current_quote.get("distributor") or "") if current_quote else ""
        price_evidence = (
            (
                "User-entered price · manufacturer unconfirmed"
                if current_quote.get("identity_status") == "manufacturer_unconfirmed"
                else "User-entered price · supplier not independently verified"
            )
            if current_quote and current_quote.get("source_kind") == "user-entered"
            else "Supplier Snapshot" if current_quote else "Not recorded"
        )
        suppliers = len({
            str(offer.get("distributor") or "").casefold()
            for offer in quantity_offers
        })
        stock_value = _verified_stock(row, part_number)
        stock = int(stock_value) if stock_value is not None else None
        from src.risk_engine import calculate_risk

        scored_risk = calculate_risk(row).get("risk_score")
        risk_score = int(scored_risk) if scored_risk is not None else None
        description = _text(
            _first(row, "description", "Description", "part_description", "product_description"),
            "",
        )
        category = _text(
            _first(row, "category_raw", "category", "part_category", "component_category", "device_type"),
            "",
        )
        package = _text(_first(
            row,
            "package", "package_type", "package type", "package_case",
            "case_package", "case", "supplier_device_package", "footprint",
        ))
        alternate_candidates = normalize_candidate_evidence(
            _first(row, "alternate_candidates", "Alternate Candidates", default=[]),
            original_mpn=part_number,
        )
        image_context = {"description": description, "category": category, "manufacturer": manufacturer}
        for key in (
            "package", "package_type", "package type", "package_case",
            "case_package", "case", "mounting_type", "mounting type",
            "mount_type", "mounting", "through_hole", "is_through_hole",
            "tht", "is_tht", "surface_mount", "is_surface_mount", "smd", "smt",
            "architecture", "device_type",
        ):
            value = row.get(key)
            if value is not None and str(value).strip():
                image_context[key] = value
        image_url = part_image_source(
            _first(row, "image_url", "Image URL", "photo_url"),
            part_number,
            size=48,
            part=image_context,
        )
        normalized.append({
            "Analysis ID": analysis_id,
            "Project": analysis_lookup.get(analysis_id, _text(row.get("project_name"), "Saved BOM")),
            "Part Number": part_number,
            "Description": description,
            "Component Category": category,
            "Image URL": image_url,
            "Image Context": image_context,
            "Manufacturer": manufacturer,
            "Package": package,
            "primary_category": category,
            "alternate_candidates": alternate_candidates,
            "Supplier": verified_supplier or "Not verified",
            "Price Source": verified_supplier or "",
            "Price Retrieved At": (
                str(current_quote.get("retrieved_at") or "")
                if current_quote and current_quote.get("source_kind") != "user-entered" else ""
            ),
            "Price Date": (
                str(current_quote.get("price_date") or "")
                if current_quote and current_quote.get("source_kind") == "user-entered"
                else str(current_quote.get("retrieved_at") or "") if current_quote else ""
            ),
            "Price Recorded At": (
                str(current_quote.get("created_at") or current_quote.get("retrieved_at") or "")
                if current_quote else ""
            ),
            "Price Evidence": price_evidence,
            "Price Source URL": str(current_quote.get("product_url") or "") if current_quote else "",
            "_User Entered Quotes": part_user_quotes,
            "Quantity per Build": qty,
            "Required Order Quantity": order_qty,
            "Order Quantity": int(_optional_number(current_quote.get("purchase_quantity")) or order_qty) if current_quote else order_qty,
            "Extra Quantity": max(0, int(_optional_number(current_quote.get("purchase_quantity")) or order_qty) - order_qty) if current_quote else 0,
            "Unit Price": unit_price if current_quote else None,
            "Currency": currency,
            "Extended Cost per Build": unit_price * qty if current_quote else None,
            "Extended Cost at Build Quantity": unit_price * qty * build_qty if current_quote else None,
            "Supplier Sources": suppliers,
            "Available Stock": stock,
            "Lifecycle": _text(row.get("lifecycle_status"), "Unknown"),
            "Lifecycle Guardrail": _lifecycle_guardrail(row.get("lifecycle_status")),
            "Compliance Guardrail": _compliance_guardrail(row, part_number),
            "compliance_evidence": row.get("compliance_evidence") if isinstance(row.get("compliance_evidence"), dict) else {},
            "Supplier Data Verified": row.get("supplier_data_verified") is True,
            "Risk Score": risk_score,
            "Verified Offers": quantity_offers,
            "All Verified Offers": all_verified_offers,
            "_Identity": identity(part_number, manufacturer, index),
        })

    # User-entered MOQ and pack rules can require buying more than build
    # demand. Attribute the surplus invoice amount once per exact part group,
    # rather than multiplying it across duplicate BOM lines.
    normalized_by_identity: Dict[tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in normalized:
        normalized_by_identity[row["_Identity"]].append(row)
    for grouped_rows in normalized_by_identity.values():
        surplus = max((int(row.get("Extra Quantity") or 0) for row in grouped_rows), default=0)
        if surplus <= 0:
            continue
        priced_group = next(
            (row for row in grouped_rows if row.get("Unit Price") is not None and row.get("Currency")),
            None,
        )
        if not priced_group:
            continue
        extra_cost = float(priced_group["Unit Price"]) * surplus
        grouped_rows[0]["Extended Cost per Build"] = float(grouped_rows[0].get("Extended Cost per Build") or 0) + extra_cost / build_qty
        grouped_rows[0]["Extended Cost at Build Quantity"] = float(grouped_rows[0].get("Extended Cost at Build Quantity") or 0) + extra_cost
        grouped_rows[0]["Surplus Stock Cost at Build Quantity"] = extra_cost
        grouped_rows[0]["Extra Quantity"] = surplus

    priced = [
        row for row in normalized
        if row["Unit Price"] is not None and row["Unit Price"] > 0 and row["Currency"]
    ]
    missing_price = [row for row in normalized if row not in priced]
    currencies = {row["Currency"] for row in priced}
    priced_per_build = {
        code: sum(float(row["Extended Cost per Build"] or 0) for row in priced if row["Currency"] == code)
        for code in sorted(currencies)
    }
    priced_run_cost = {
        code: total * build_qty for code, total in priced_per_build.items()
    }
    current_cost_per_build = next(iter(priced_per_build.values())) if len(priced_per_build) == 1 else None
    complete_cost_per_build = (
        current_cost_per_build
        if len(priced) == len(normalized) and len(currencies) == 1
        else None
    )
    production_run_cost = (
        next(iter(priced_run_cost.values()))
        if len(priced) == len(normalized) and len(currencies) == 1
        else None
    )
    pricing_coverage = round((len(priced) / max(1, len(normalized))) * 100) if normalized else 0

    grouped: Dict[tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in normalized:
        grouped[row["_Identity"]].append(row)

    portfolio_report_by_id = {
        str(item.get("id") or item.get("analysis_id") or "").strip(): item
        for item in portfolio_analyses
        if str(item.get("id") or item.get("analysis_id") or "").strip()
    }
    portfolio_parts_by_identity: Dict[tuple[str, str], Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for portfolio_row in portfolio_parts:
        portfolio_id = str(portfolio_row.get("analysis_id") or "").strip()
        report_row = portfolio_report_by_id.get(portfolio_id)
        if not report_row:
            continue
        part_mpn = normalize_part_number(str(_first(portfolio_row, "mpn", "MPN", "part_number") or ""))
        manufacturer_key = str(portfolio_row.get("manufacturer") or "").strip().casefold()
        if not part_mpn:
            continue
        bom_key = str(report_row.get("bom_id") or portfolio_id)
        portfolio_parts_by_identity[(part_mpn, manufacturer_key)][bom_key].append(portfolio_row)

    opportunities: List[Dict[str, Any]] = []
    for rows in grouped.values():
        reference = rows[0]
        required_qty = sum(int(row["Quantity per Build"]) for row in rows) * build_qty
        if required_qty <= 0:
            continue
        valid_rows = [row for row in rows if row["Unit Price"] is not None and row["Currency"]]
        if not valid_rows:
            continue
        quote_sources = {str(row["Supplier"]).casefold() for row in valid_rows if row["Supplier"] != "Not verified"}
        quote_currencies = {str(row["Currency"]) for row in valid_rows}
        if len(quote_sources) != 1 or len(quote_currencies) != 1 or len(valid_rows) != len(rows):
            continue
        current_sources = {str(row["Supplier"]).casefold() for row in valid_rows}
        current_currencies = {str(row["Currency"]).upper() for row in valid_rows}
        # A blended supplier/currency baseline is ambiguous. Do not imply a
        # savings opportunity until those same-part BOM lines share one basis.
        if len(current_sources) != 1 or len(current_currencies) != 1:
            continue
        current_source = valid_rows[0]["Supplier"]
        current_currency = valid_rows[0]["Currency"]
        current_offers = [offer for row in rows for offer in row["All Verified Offers"]]
        risk_scores = [int(row["Risk Score"]) for row in rows if row["Risk Score"] is not None]
        risk_score = max(risk_scores) if risk_scores else None
        lifecycle_values = list(dict.fromkeys(str(row.get("Lifecycle") or "Unknown") for row in rows))
        lifecycle_risk = any(
            any(term in value.casefold() for term in ("obsolete", "replacement", "nrnd", "not recommended", "eol"))
            for value in lifecycle_values
        )
        stock_values = [int(row["Available Stock"]) for row in rows if row["Available Stock"] is not None]
        recorded_stock = min(stock_values) if stock_values else None
        quote_source_count = max((int(row["Supplier Sources"] or 0) for row in rows), default=0)
        risk_context_parts = []
        if lifecycle_risk:
            risk_context_parts.append("Lifecycle: " + ", ".join(lifecycle_values))
        elif any(value.casefold() in {"", "unknown", "not reported", "n/a"} for value in lifecycle_values):
            risk_context_parts.append("Lifecycle status unknown")
        else:
            risk_context_parts.append("Recorded lifecycle: " + ", ".join(lifecycle_values))
        if recorded_stock is None:
            risk_context_parts.append("Stock availability not verified")
        elif recorded_stock < required_qty:
            risk_context_parts.append(f"Recorded stock {recorded_stock:,} is below order quantity {required_qty:,}")
        else:
            risk_context_parts.append(f"Recorded stock {recorded_stock:,} covers order quantity")
        risk_context_parts.append(f"{quote_source_count} current authorized price source(s) recorded")
        if risk_score is not None:
            risk_context_parts.append(f"Saved BOM risk score {risk_score}")
        manual_current = any(str(row.get("Price Evidence") or "").startswith("User-entered") for row in rows)
        if manual_current:
            risk_context_parts.append(
                "Cost baseline includes a user-entered price; Cadivor has not independently verified it"
            )
        risk_context = "; ".join(risk_context_parts)
        if lifecycle_risk or (risk_score is not None and risk_score >= 70):
            risk_label = "High risk"
        elif (
            recorded_stock is None
            or risk_score is None
            or any(value.casefold() in {"", "unknown", "not reported", "n/a"} for value in lifecycle_values)
        ):
            risk_label = "Needs verification"
        elif risk_score >= 40 or recorded_stock < required_qty:
            risk_label = "Review"
        else:
            risk_label = "No elevated signal recorded"
        def opportunity_risk(offer: Dict[str, Any], purchase_qty: int) -> tuple[str, str]:
            """Add exact-source inventory/lead-time evidence to the BOM risk context."""
            offer_stock = _optional_number(offer.get("stock"))
            offer_lead = _optional_number(offer.get("lead_time_weeks"))
            details = [risk_context]
            if offer_stock is None:
                details.append(f"{offer.get('distributor') or current_source} stock not recorded at this price snapshot")
            elif offer_stock < purchase_qty:
                details.append(
                    f"{offer.get('distributor') or current_source} reported stock "
                    f"{int(offer_stock):,} is below purchase quantity {purchase_qty:,}"
                )
            else:
                details.append(
                    f"{offer.get('distributor') or current_source} reported stock "
                    f"{int(offer_stock):,} covers purchase quantity {purchase_qty:,}"
                )
            if offer_lead is not None:
                details.append(f"Saved supplier lead time: {offer_lead:g} weeks")
            if manual_current:
                label = "Needs verification"
            elif lifecycle_risk or (risk_score is not None and risk_score >= 70):
                label = "High risk"
            elif risk_label == "Needs verification" or offer_stock is None:
                label = "Needs verification"
            elif risk_label == "Review" or offer_stock < purchase_qty:
                label = "Review"
            else:
                label = "No elevated signal recorded"
            return label, "; ".join(details)

        source_offer = select_cost_offer(
            current_offers,
            mpn=reference["Part Number"],
            supplier=current_source,
            currency=current_currency,
            quantity=required_qty,
        )
        if not source_offer and manual_current:
            source_offer = next(
                (
                    offer for row in rows
                    for offer in [
                        _select_user_entered_quote(
                            quote_lookup.get((str(row.get("Analysis ID") or ""), normalize_part_number(str(row.get("Part Number") or "")), str(row.get("Manufacturer") or "").casefold()), []),
                            mpn=str(row.get("Part Number") or ""),
                            quantity=required_qty,
                            preferred_currency=current_currency,
                        )
                    ]
                    if offer and str(offer.get("distributor") or "").casefold() == current_source.casefold()
                ),
                None,
            )
        if not source_offer:
            continue
        baseline_price = float(source_offer["unit_price"])
        current_purchase_qty = int(_optional_number(source_offer.get("purchase_quantity")) or required_qty)
        baseline_total = baseline_price * current_purchase_qty
        seen = set()
        seen_alternate_mpns: set[str] = set()

        def opportunity_metrics(
            offer: Dict[str, Any],
            purchase_qty: int,
            *,
            target_evidence: Dict[str, Any] | None = None,
            target_mpn: str | None = None,
        ) -> Dict[str, Any]:
            evidence = target_evidence if isinstance(target_evidence, dict) else reference
            mpn = target_mpn or str(reference["Part Number"])
            lifecycle = _lifecycle_guardrail(
                evidence.get("lifecycle_status") or evidence.get("lifecycle") or evidence.get("Lifecycle")
            )
            lifecycle_verified = (
                evidence.get("Supplier Data Verified") is True
                or evidence.get("supplier_data_verified") is True
            )
            if lifecycle == "Active" and not lifecycle_verified:
                lifecycle = "Lifecycle needs verification"
            compliance = _compliance_guardrail(evidence, mpn)
            current_stock = source_offer.get("stock")
            target_stock = offer.get("stock")
            stock = _stock_guardrail(target_stock, purchase_qty)
            current_lead = _worst_lead(source_offer)
            target_lead = _worst_lead(offer, evidence)
            lead_delta = target_lead - current_lead if current_lead is not None and target_lead is not None else None
            recorded_sources = _optional_number(evidence.get("supplier_count"))
            if recorded_sources is None:
                recorded_sources = float(quote_source_count if evidence is reference else 1)
            supplier_coverage = (
                "Single supplier source"
                if recorded_sources <= 1
                else f"{int(recorded_sources)} supplier sources recorded"
            )
            if lead_delta is None:
                lead_guardrail = "Lead-time needs verification"
            elif lead_delta > 0:
                lead_guardrail = f"Lead-time penalty +{lead_delta:g} weeks"
            elif lead_delta < 0:
                lead_guardrail = f"Lead-time improvement {lead_delta:g} weeks"
            else:
                lead_guardrail = "No lead-time penalty"
            level = _guardrail_level(lifecycle, compliance, stock, supplier_coverage, lead_guardrail)
            return {
                "Current Lead Time Weeks": current_lead,
                "Target Lead Time Weeks": target_lead,
                "Lead Time Delta Weeks": lead_delta,
                "Current Stock": current_stock,
                "Target Stock": target_stock,
                "Current Minimum Order Quantity": source_offer.get("minimum_order_quantity"),
                "Current Pack Quantity": source_offer.get("pack_quantity"),
                "Target Minimum Order Quantity": offer.get("minimum_order_quantity"),
                "Target Pack Quantity": offer.get("pack_quantity"),
                "Current Packaging": source_offer.get("packaging"),
                "Target Packaging": offer.get("packaging"),
                "Lifecycle Guardrail": lifecycle,
                "Compliance Guardrail": compliance,
                "Stock Guardrail": stock,
                "Supplier Coverage Guardrail": supplier_coverage,
                "Lead Time Guardrail": lead_guardrail,
                "Guardrail Level": level,
                "Guardrail Summary": " · ".join((lifecycle, compliance, stock, supplier_coverage, lead_guardrail)),
            }

        offers_by_source: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for offer in current_offers:
            offers_by_source[str(offer.get("distributor") or "")].append(offer)

        for supplier, supplier_offers in offers_by_source.items():
            if supplier.casefold() == current_source.casefold():
                continue
            alternate_quote = select_cost_offer(
                supplier_offers,
                mpn=reference["Part Number"],
                supplier=supplier,
                currency=current_currency,
                quantity=required_qty,
            )
            if not alternate_quote:
                continue
            alternate_purchase_qty = int(alternate_quote.get("purchase_quantity") or required_qty)
            savings = baseline_total - float(alternate_quote["unit_price"]) * alternate_purchase_qty
            if savings <= 0:
                continue
            current_packaging = str(source_offer.get("packaging") or "").strip()
            target_packaging = str(alternate_quote.get("packaging") or "").strip()
            packaging_variant = (
                bool(current_packaging and target_packaging)
                and current_packaging.casefold() != target_packaging.casefold()
            )
            alternate_risk_label, alternate_risk_context = opportunity_risk(alternate_quote, alternate_purchase_qty)
            key = ("source", supplier.casefold(), float(alternate_quote["unit_price"]))
            if key in seen:
                continue
            seen.add(key)
            opportunities.append({
                **opportunity_metrics(alternate_quote, alternate_purchase_qty),
                "Part Number": reference["Part Number"],
                "Recommended Part Number": reference["Part Number"],
                "Analysis ID": reference["Analysis ID"],
                "Project": reference["Project"],
                "Description": reference["Description"],
                "Component Category": reference["Component Category"],
                "Image URL": reference["Image URL"],
                "Image Context": reference["Image Context"],
                "Manufacturer": reference["Manufacturer"],
                "Category": "Packaging variant" if packaging_variant else "Cheaper authorized source",
                "Lever": "Packaging variant savings" if packaging_variant else "Distributor arbitrage",
                "Supplier": supplier,
                "Current Supplier": current_source,
                "Projects": 1,
                "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                "Required Order Quantity": required_qty,
                "Current Unit Price": baseline_price,
                "Estimated Target Price": float(alternate_quote["unit_price"]),
                "Estimated Run Savings": savings,
                "Current Build Cost": baseline_total,
                "Optimized Build Cost": float(alternate_quote["unit_price"]) * alternate_purchase_qty,
                "Savings Rate": savings / baseline_total if baseline_total else 0,
                "Currency": current_currency,
                "Current Price Retrieved At": source_offer.get("retrieved_at"),
                "Current Price Evidence": "User-entered price · not independently verified" if manual_current else "Supplier Snapshot",
                "Target Price Retrieved At": alternate_quote.get("retrieved_at"),
                "Target Price Evidence": "Supplier Snapshot",
                "Price Source URL": alternate_quote.get("product_url"),
                "Extra Quantity": max(0, alternate_purchase_qty - required_qty),
                "Recommended Purchase Quantity": alternate_purchase_qty,
                "Risk Score": risk_score,
                "Risk Label": alternate_risk_label,
                "Risk Context": alternate_risk_context,
                "Reason": (
                    (
                        f"Same exact MPN, different recorded pack style ({current_packaging} → {target_packaging}). "
                        if packaging_variant else ""
                    )
                    + f"{supplier} has a current exact-MPN saved price of {current_currency} "
                    f"{float(alternate_quote['unit_price']):,.4g} at purchase quantity {alternate_purchase_qty:,}, "
                    f"versus {current_source} at {current_currency} {baseline_price:,.4g}. "
                    "Confirm the supplier quote, freight, tax, MOQ, and availability before acting."
                ),
            })

        # A spreadsheet can contain one row per price tier (using
        # minimum_quantity). Expose a volume break from those records too, but
        # label it Needs verification because the uploaded source is not an
        # independently checked distributor quote.
        if manual_current:
            seen_manual_quotes: set[str] = set()
            manual_tiers: dict[tuple[int, float, str], Dict[str, Any]] = {}
            for row in rows:
                for quote in row.get("_User Entered Quotes") or []:
                    if not isinstance(quote, dict):
                        continue
                    quote_key = str(quote.get("quote_id") or quote.get("id") or "")
                    if quote_key and quote_key in seen_manual_quotes:
                        continue
                    if quote_key:
                        seen_manual_quotes.add(quote_key)
                    if str(quote.get("supplier") or "").casefold() != current_source.casefold():
                        continue
                    if str(quote.get("currency") or "").upper() != current_currency:
                        continue
                    breaks = quote.get("price_breaks") if isinstance(quote.get("price_breaks"), list) else []
                    if not breaks:
                        breaks = [{
                            "quantity": quote.get("price_break_quantity") or 1,
                            "unit_price": quote.get("unit_price"),
                        }]
                    for price_break in breaks:
                        if not isinstance(price_break, dict):
                            continue
                        try:
                            threshold = int(float(price_break.get("quantity")))
                            tier_price = float(price_break.get("unit_price"))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if threshold <= current_purchase_qty or tier_price <= 0:
                            continue
                        applicable = _select_user_entered_quote(
                            [quote],
                            mpn=reference["Part Number"],
                            quantity=threshold,
                            preferred_currency=current_currency,
                        )
                        if not applicable or int(applicable.get("price_break_quantity") or 0) != threshold:
                            continue
                        tier_price = float(applicable["unit_price"])
                        actual_purchase_qty = int(_optional_number(applicable.get("purchase_quantity")) or threshold)
                        manual_tiers[(actual_purchase_qty, tier_price, current_source.casefold())] = applicable

            for (purchase_qty, tier_price, _), offer in manual_tiers.items():
                savings = baseline_total - tier_price * purchase_qty
                unit_discount = (baseline_price - tier_price) / baseline_price if baseline_price else 0
                near_tier = abs(purchase_qty - required_qty) <= max(1, math.ceil(required_qty * 0.25))
                if savings <= 0 and not (near_tier and unit_discount >= 0.10):
                    continue
                label, context = opportunity_risk(offer, purchase_qty)
                reason = (
                    f"The uploaded quote lists {current_currency} {tier_price:,.4g} per unit at "
                    f"{purchase_qty:,} units. Estimated net invoice savings are {current_currency} {savings:,.2f}; "
                    "the price and order terms are user-entered and have not been independently verified."
                    if savings > 0 else
                    f"The uploaded quote lists a {unit_discount:.1%} lower unit price at {purchase_qty:,} units, "
                    f"but buying that tier is estimated to cost {current_currency} {abs(savings):,.2f} more than "
                    "the build-quantity invoice. The price and order terms are user-entered and unverified."
                )
                opportunities.append({
                    **opportunity_metrics(offer, purchase_qty),
                    "Part Number": reference["Part Number"],
                    "Recommended Part Number": reference["Part Number"],
                    "Analysis ID": reference["Analysis ID"],
                    "Project": reference["Project"],
                    "Description": reference["Description"],
                    "Component Category": reference["Component Category"],
                    "Image URL": reference["Image URL"],
                    "Image Context": reference["Image Context"],
                    "Manufacturer": reference["Manufacturer"],
                    "Category": "Price break",
                    "Lever": "Price-break sweet spot",
                    "Supplier": current_source,
                    "Current Supplier": current_source,
                    "Projects": 1,
                    "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                    "Required Order Quantity": required_qty,
                    "Current Unit Price": baseline_price,
                    "Estimated Target Price": tier_price,
                    "Estimated Run Savings": savings,
                    "Current Build Cost": baseline_total,
                    "Optimized Build Cost": tier_price * purchase_qty,
                    "Savings Rate": savings / baseline_total if baseline_total else 0,
                    "Currency": current_currency,
                    "Current Price Retrieved At": source_offer.get("retrieved_at"),
                    "Current Price Evidence": "User-entered price · not independently verified",
                    "Target Price Retrieved At": offer.get("retrieved_at"),
                    "Target Price Evidence": "User-entered price · not independently verified",
                    "Price Source URL": offer.get("product_url"),
                    "Extra Quantity": max(0, purchase_qty - required_qty),
                    "Recommended Purchase Quantity": purchase_qty,
                    "Risk Score": risk_score,
                    "Risk Label": label,
                    "Risk Context": context,
                    "Reason": reason,
                })

        for offer in current_offers:
            supplier = str(offer.get("distributor") or "").strip()
            if not supplier or str(offer.get("currency") or "").upper() != current_currency:
                continue
            threshold = _optional_number(offer.get("price_break_quantity"))
            tier_price = _optional_number(offer.get("unit_price"))
            if threshold is None or tier_price is None or threshold <= 0 or tier_price <= 0:
                continue
            threshold_quantity = int(math.ceil(threshold))
            # A tier at or below the BOM demand is already part of the
            # distributor price at the required quantity. It is not a
            # buy-up scenario; any source change belongs under arbitrage.
            if threshold_quantity <= required_qty:
                continue
            purchase_qty = effective_purchase_quantity(offer, max(required_qty, threshold_quantity))
            if purchase_qty > 10_000_000:
                continue
            verified_tier = select_supplier_offer(
                [offer],
                mpn=reference["Part Number"],
                supplier=supplier,
                unit_price=tier_price,
                currency=current_currency,
                quantity=purchase_qty,
            )
            if (
                not verified_tier
                or verified_tier.get("quantity_break_applies") is not True
                or int(float(verified_tier.get("price_break_quantity") or 0)) != threshold_quantity
                or not math.isclose(float(verified_tier.get("unit_price") or 0), tier_price, rel_tol=1e-8, abs_tol=1e-8)
            ):
                continue
            tier_price = float(verified_tier["unit_price"])
            optimized_total = tier_price * purchase_qty
            savings = baseline_total - optimized_total
            unit_discount = (baseline_price - tier_price) / baseline_price if baseline_price else 0
            near_tier = abs(threshold_quantity - required_qty) <= max(1, math.ceil(required_qty * 0.25))
            # A materially lower unit price can still be useful near a tier
            # threshold even when spare inventory raises this invoice. Keep
            # that tradeoff visible as a negative net saving (added cost).
            if savings <= 0 and not (near_tier and unit_discount >= 0.10):
                continue
            break_risk_label, break_risk_context = opportunity_risk(verified_tier, purchase_qty)
            key = ("break", supplier.casefold(), threshold_quantity, purchase_qty, tier_price)
            if key in seen:
                continue
            seen.add(key)
            if savings > 0:
                reason = (
                    f"Ordering {purchase_qty:,} units from {supplier} reaches the saved exact-MPN "
                    f"price break at {current_currency} {tier_price:,.4g}; after "
                    f"{purchase_qty - required_qty:,} extra units, estimated net invoice savings are "
                    f"{current_currency} {savings:,.2f}. Confirm the break and stock with the supplier."
                )
            else:
                reason = (
                    f"Ordering {purchase_qty:,} units from {supplier} reaches a {unit_discount:.1%} "
                    f"lower unit price near the {threshold_quantity:,}-unit tier, but the estimated "
                    f"invoice is {current_currency} {abs(savings):,.2f} higher than buying the exact "
                    f"build quantity. The scenario leaves {purchase_qty - required_qty:,} extra units."
                )
            opportunities.append({
                **opportunity_metrics(verified_tier, purchase_qty),
                "Part Number": reference["Part Number"],
                "Recommended Part Number": reference["Part Number"],
                "Analysis ID": reference["Analysis ID"],
                "Project": reference["Project"],
                "Description": reference["Description"],
                "Component Category": reference["Component Category"],
                "Image URL": reference["Image URL"],
                "Image Context": reference["Image Context"],
                "Manufacturer": reference["Manufacturer"],
                "Category": "Price break",
                "Lever": "Price-break sweet spot",
                "Supplier": supplier,
                "Current Supplier": current_source,
                "Projects": 1,
                "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                "Required Order Quantity": required_qty,
                "Current Unit Price": baseline_price,
                "Estimated Target Price": tier_price,
                "Estimated Run Savings": savings,
                "Current Build Cost": baseline_total,
                "Optimized Build Cost": optimized_total,
                "Savings Rate": savings / baseline_total if baseline_total else 0,
                "Currency": current_currency,
                "Current Price Retrieved At": source_offer.get("retrieved_at"),
                "Current Price Evidence": "User-entered price · not independently verified" if manual_current else "Supplier Snapshot",
                "Target Price Retrieved At": verified_tier.get("retrieved_at"),
                "Target Price Evidence": "Supplier Snapshot",
                "Price Source URL": verified_tier.get("product_url"),
                "Extra Quantity": max(0, purchase_qty - required_qty),
                "Recommended Purchase Quantity": purchase_qty,
                "Risk Score": risk_score,
                "Risk Label": break_risk_label,
                "Risk Context": break_risk_context,
                "Reason": reason,
            })

        # A previously approved engineering alternate is eligible for a cost
        # scenario only when its signed EDR belongs to this exact saved report
        # and the snapshot contains exact-MPN supplier offers. Fit approval is
        # not inferred from price data; missing lifecycle/compliance evidence
        # remains visible in the guardrails below.
        for decision in decision_records:
            if (
                str(decision.get("decision") or "").casefold() != "approve_alternate"
                or str(decision.get("analysis_id") or "") != str(reference["Analysis ID"] or "")
                or normalize_part_number(str(decision.get("part_a") or ""))
                != normalize_part_number(str(reference["Part Number"] or ""))
            ):
                continue
            snapshot = decision.get("comparison_snapshot")
            if isinstance(snapshot, str):
                try:
                    import json
                    snapshot = json.loads(snapshot)
                except (TypeError, ValueError):
                    snapshot = None
            if not isinstance(snapshot, dict):
                continue
            candidate_mpns = decision.get("decision_candidate_mpns")
            if not isinstance(candidate_mpns, list) or not candidate_mpns:
                candidate_mpns = [decision.get("part_b")]
            candidate_snapshots = snapshot.get("candidate_snapshots")
            candidate_snapshots = candidate_snapshots if isinstance(candidate_snapshots, list) else [snapshot]
            for candidate_mpn_value in candidate_mpns:
                candidate_mpn = _text(candidate_mpn_value)
                if not candidate_mpn:
                    continue
                candidate_key = normalize_part_number(candidate_mpn)
                if candidate_key == normalize_part_number(str(reference["Part Number"])):
                    continue
                if candidate_key in seen_alternate_mpns:
                    continue
                candidate_snapshot = next(
                    (
                        item for item in candidate_snapshots
                        if isinstance(item, dict)
                        and normalize_part_number(str(item.get("part_b") or item.get("mpn") or "")) == candidate_key
                    ),
                    snapshot if normalize_part_number(str(snapshot.get("part_b") or "")) == candidate_key else None,
                )
                if not isinstance(candidate_snapshot, dict):
                    continue
                supplier_evidence = candidate_snapshot.get("supplier_evidence")
                supplier_evidence = supplier_evidence if isinstance(supplier_evidence, dict) else {}
                candidate_evidence = supplier_evidence.get("part_b")
                if not isinstance(candidate_evidence, dict) or candidate_evidence.get("supplier_data_verified") is not True:
                    continue
                if normalize_part_number(str(candidate_evidence.get("mpn") or candidate_evidence.get("manufacturer_part_number") or candidate_mpn)) != normalize_part_number(candidate_mpn):
                    continue
                candidate_offers = normalize_saved_offers(candidate_evidence.get("supplier_offers"), mpn=candidate_mpn)
                valid_candidate_offers = []
                for candidate_supplier in dict.fromkeys(str(item.get("distributor") or "") for item in candidate_offers):
                    candidate_quote = select_cost_offer(
                        candidate_offers,
                        mpn=candidate_mpn,
                        supplier=candidate_supplier,
                        currency=current_currency,
                        quantity=required_qty,
                    )
                    if candidate_quote:
                        valid_candidate_offers.append(candidate_quote)
                if not valid_candidate_offers:
                    continue
                candidate_quote = min(
                    valid_candidate_offers,
                    key=lambda item: float(item["unit_price"]) * int(item.get("purchase_quantity") or required_qty),
                )
                candidate_price = float(candidate_quote["unit_price"])
                candidate_purchase_qty = int(candidate_quote.get("purchase_quantity") or required_qty)
                savings = baseline_total - candidate_price * candidate_purchase_qty
                candidate_metrics = opportunity_metrics(
                    candidate_quote,
                    candidate_purchase_qty,
                    target_evidence=candidate_evidence,
                    target_mpn=candidate_mpn,
                )
                replaces_lifecycle_risk = bool(
                    lifecycle_risk
                    and candidate_metrics["Lifecycle Guardrail"] == "Active"
                    and candidate_metrics["Compliance Guardrail"] == "RoHS / REACH verified"
                )
                # A lower unit price is relevant even when the distributor's
                # MOQ or pack size makes the modeled invoice slightly higher.
                # Keep that tradeoff visible instead of hiding the alternate.
                unit_price_savings = candidate_price < baseline_price - 1e-9
                if not unit_price_savings and not replaces_lifecycle_risk:
                    continue
                candidate_risk_label, _candidate_risk_context = opportunity_risk(candidate_quote, candidate_purchase_qty)
                seen_alternate_mpns.add(candidate_key)
                if savings > 0:
                    edr_reason = (
                        f"Engineering decision {decision.get('id') or ''} approved {candidate_mpn} for comparison with "
                        f"{reference['Part Number']}. Its saved exact-MPN supplier snapshot estimates "
                        f"{current_currency} {savings:,.2f} lower invoice cost after recorded order multiples. "
                        "Refresh supplier and compliance evidence before purchase."
                    )
                elif candidate_price < baseline_price:
                    edr_reason = (
                        f"Engineering decision {decision.get('id') or ''} approved {candidate_mpn} for comparison with "
                        f"{reference['Part Number']}. The saved price is {current_currency} "
                        f"{baseline_price - candidate_price:,.4g} lower per unit, but MOQ or pack rounding makes the "
                        f"modeled invoice {current_currency} {abs(savings):,.2f} higher at this build quantity. "
                        "Confirm the order multiple and current supplier quote before applying it."
                    )
                else:
                    invoice_note = (
                        f"The saved snapshot estimates a {current_currency} {abs(savings):,.2f} higher invoice"
                        if savings < 0
                        else "The saved snapshot estimates no invoice change"
                    )
                    edr_reason = (
                        f"Engineering decision {decision.get('id') or ''} approved {candidate_mpn} for the obsolete or "
                        f"end-of-life {reference['Part Number']}. {invoice_note}, while the alternate has Active lifecycle "
                        "and verified RoHS / REACH evidence. Review this lifecycle-mitigation cost before applying it."
                    )
                opportunities.append({
                    **candidate_metrics,
                    "Part Number": reference["Part Number"],
                    "Recommended Part Number": candidate_mpn,
                    "Recommended Manufacturer": _text(candidate_evidence.get("manufacturer"), _text(decision.get("manufacturer_b"), "Unknown")),
                    "Analysis ID": reference["Analysis ID"],
                    "Project": reference["Project"],
                    "Description": reference["Description"],
                    "Component Category": reference["Component Category"],
                    "Image URL": reference["Image URL"],
                    "Image Context": reference["Image Context"],
                    "Manufacturer": reference["Manufacturer"],
                    "Category": "Approved alternate",
                    "Lever": "Approved EDR alternate",
                    "Supplier": candidate_quote.get("distributor") or "Authorized supplier",
                    "Current Supplier": current_source,
                    "Projects": 1,
                    "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                    "Required Order Quantity": required_qty,
                    "Recommended Purchase Quantity": candidate_purchase_qty,
                    "Current Unit Price": baseline_price,
                    "Estimated Target Price": candidate_price,
                    "Estimated Run Savings": savings,
                    "Current Build Cost": baseline_total,
                    "Optimized Build Cost": candidate_price * candidate_purchase_qty,
                    "Savings Rate": savings / baseline_total if baseline_total else 0,
                    "Currency": current_currency,
                    "Current Price Retrieved At": source_offer.get("retrieved_at"),
                    "Current Price Evidence": "User-entered price · not independently verified" if manual_current else "Saved supplier snapshot",
                    "Target Price Retrieved At": candidate_quote.get("retrieved_at"),
                    "Target Price Evidence": "Approved EDR comparison snapshot",
                    "Drop-In Qualified": True,
                    "Qualification Basis": "Approved Engineering Decision Record",
                    "Candidate Comparison Evidence": (
                        candidate_snapshot.get("comparison_table")
                        if isinstance(candidate_snapshot.get("comparison_table"), list)
                        else snapshot.get("comparison_table")
                        if isinstance(snapshot.get("comparison_table"), list)
                        else []
                    ),
                    "Price Source URL": candidate_quote.get("product_url"),
                    "Extra Quantity": max(0, candidate_purchase_qty - required_qty),
                    "Risk Score": risk_score,
                    "Risk Label": "Needs verification" if candidate_metrics["Guardrail Level"] != "Clear" else candidate_risk_label,
                    "Risk Context": f"Approved alternate from EDR {decision.get('id') or ''}; verify live quote, compliance, and qualification evidence before release.",
                    "EDR Decision ID": str(decision.get("id") or decision.get("decision_id") or ""),
                    "Reason": edr_reason,
                })

        # Explicitly qualified drop-ins can contribute cost opportunities even
        # when no prior EDR exists. Candidate search leads alone never qualify:
        # require a verified exact-MPN supplier quote, an explicit fit flag,
        # Active lifecycle evidence, and current RoHS / REACH declarations.
        from src.alternative_classification import classify_candidate_family_bucket

        original_family = {
            "manufacturer_part_number": reference["Part Number"],
            "primary_category": reference.get("primary_category") or reference.get("Component Category"),
            "description": reference.get("Description"),
            "package": reference.get("Package"),
        }
        for part_row in rows:
            for candidate in part_row.get("alternate_candidates") or []:
                if not isinstance(candidate, dict):
                    continue
                candidate_mpn = _text(candidate.get("mpn"))
                candidate_key = normalize_part_number(candidate_mpn)
                if not candidate_key or candidate_key in seen_alternate_mpns:
                    continue
                if not _verified_drop_in_candidate(candidate, candidate_mpn):
                    continue
                candidate_family = {
                    "manufacturer_part_number": candidate_mpn,
                    "primary_category": candidate.get("primary_category") or candidate.get("relationship"),
                    "description": candidate.get("description"),
                    "package": candidate.get("package"),
                }
                try:
                    family_bucket = classify_candidate_family_bucket(original_family, candidate_family)
                except Exception:
                    family_bucket = "unclassified"
                if family_bucket == "unfiltered":
                    continue
                candidate_offers = normalize_saved_offers(candidate.get("supplier_offers"), mpn=candidate_mpn)
                candidate_quotes = []
                for candidate_supplier in dict.fromkeys(
                    str(item.get("distributor") or "") for item in candidate_offers
                ):
                    quote = select_cost_offer(
                        candidate_offers,
                        mpn=candidate_mpn,
                        supplier=candidate_supplier,
                        currency=current_currency,
                        quantity=required_qty,
                    )
                    if quote:
                        candidate_quotes.append(quote)
                if not candidate_quotes:
                    continue
                candidate_quote = min(
                    candidate_quotes,
                    key=lambda item: float(item["unit_price"]) * int(item.get("purchase_quantity") or required_qty),
                )
                candidate_price = float(candidate_quote["unit_price"])
                candidate_purchase_qty = int(candidate_quote.get("purchase_quantity") or required_qty)
                savings = baseline_total - candidate_price * candidate_purchase_qty
                candidate_metrics = opportunity_metrics(
                    candidate_quote,
                    candidate_purchase_qty,
                    target_evidence=candidate,
                    target_mpn=candidate_mpn,
                )
                replaces_lifecycle_risk = bool(
                    lifecycle_risk
                    and candidate_metrics["Lifecycle Guardrail"] == "Active"
                    and candidate_metrics["Compliance Guardrail"] == "RoHS / REACH verified"
                )
                # Include an explicitly verified drop-in when its unit price
                # improves at this build quantity, even if MOQ/pack rounding
                # means the total invoice is not lower. The row reports that
                # invoice delta honestly as savings or added cost.
                unit_price_savings = candidate_price < baseline_price - 1e-9
                if not unit_price_savings and not replaces_lifecycle_risk:
                    continue
                seen_alternate_mpns.add(candidate_key)
                candidate_risk_label, candidate_risk_context = opportunity_risk(
                    candidate_quote, candidate_purchase_qty
                )
                candidate_synthesis = (
                    f"Verified drop-in {candidate_mpn} is priced at {current_currency} {candidate_price:,.4g} each "
                    f"from {candidate_quote.get('distributor') or 'an authorized supplier'}; the modeled invoice "
                    f"change is {current_currency} {abs(savings):,.2f} "
                    f"{'lower' if savings >= 0 else 'higher'} than the original. Confirm the current quote and "
                    "revalidate the saved fit and compliance evidence before release."
                )
                opportunities.append({
                    **candidate_metrics,
                    "Part Number": reference["Part Number"],
                    "Recommended Part Number": candidate_mpn,
                    "Recommended Manufacturer": _text(candidate.get("manufacturer"), "Unknown"),
                    "Analysis ID": reference["Analysis ID"],
                    "Project": reference["Project"],
                    "Description": reference["Description"],
                    "Component Category": reference["Component Category"],
                    "Image URL": reference["Image URL"],
                    "Image Context": reference["Image Context"],
                    "Manufacturer": reference["Manufacturer"],
                    "Category": "Verified drop-in alternate",
                    "Lever": "Verified drop-in alternate",
                    "Supplier": candidate_quote.get("distributor") or "Authorized supplier",
                    "Current Supplier": current_source,
                    "Projects": 1,
                    "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                    "Required Order Quantity": required_qty,
                    "Recommended Purchase Quantity": candidate_purchase_qty,
                    "Current Unit Price": baseline_price,
                    "Estimated Target Price": candidate_price,
                    "Estimated Run Savings": savings,
                    "Current Build Cost": baseline_total,
                    "Optimized Build Cost": candidate_price * candidate_purchase_qty,
                    "Savings Rate": savings / baseline_total if baseline_total else 0,
                    "Currency": current_currency,
                    "Current Price Retrieved At": source_offer.get("retrieved_at"),
                    "Current Price Evidence": "User-entered price · not independently verified" if manual_current else "Saved supplier snapshot",
                    "Target Price Retrieved At": candidate_quote.get("retrieved_at"),
                    "Target Price Evidence": "Verified exact-MPN supplier snapshot",
                    "Candidate Comparison Evidence": candidate.get("comparison_rows") or [],
                    "Qualification Basis": "Explicitly verified category-compatible drop-in",
                    "Drop-In Qualified": True,
                    "Price Source URL": candidate_quote.get("product_url"),
                    "Extra Quantity": max(0, candidate_purchase_qty - required_qty),
                    "Risk Score": risk_score,
                    "Risk Label": candidate_risk_label,
                    "Risk Context": candidate_risk_context,
                    "Engineering Synthesis": candidate_synthesis,
                    "Reason": candidate_synthesis,
                })

        # Portfolio-volume pooling compares the saved exact-MPN offers for the
        # latest visible report of each BOM. The same entered build quantity
        # is used as a scenario assumption for each BOM and the extra quantity
        # needed for a higher tier is included in invoice cost.
        portfolio_groups = portfolio_parts_by_identity.get(
            (normalize_part_number(str(reference["Part Number"])), str(reference["Manufacturer"] or "").strip().casefold()),
            {},
        )
        if len(portfolio_groups) > 1:
            portfolio_demands: List[Dict[str, Any]] = []
            pooled_offers: List[Dict[str, Any]] = []
            for bom_key, matching_rows in portfolio_groups.items():
                report_ids = {str(row.get("analysis_id") or "") for row in matching_rows}
                portfolio_analysis = next(
                    (portfolio_report_by_id[item] for item in report_ids if item in portfolio_report_by_id),
                    {},
                )
                analysis_key = str(portfolio_analysis.get("id") or portfolio_analysis.get("analysis_id") or "")
                demand = sum(max(0, int(_number(_first(item, "effective_quantity", "Effective Quantity", "quantity", "Quantity", "qty", "required_quantity"), 0))) for item in matching_rows) * build_qty
                if demand <= 0:
                    continue
                matching_offers: List[Dict[str, Any]] = []
                for portfolio_row in matching_rows:
                    matching_offers.extend(normalize_saved_offers(
                        _first(portfolio_row, "supplier_offers", "Supplier Offers", default=[]),
                        mpn=reference["Part Number"],
                    ))
                # Retain even higher quantity breaks here: they may be
                # inapplicable to each BOM separately but become applicable
                # after volumes are pooled.
                pooled_offers.extend(
                    offer for offer in matching_offers
                    if str(offer.get("currency") or "").upper() == current_currency.upper()
                )
                portfolio_user_quotes = _latest_user_quote_records(
                    portfolio_quote_lookup.get((
                        analysis_key,
                        normalize_part_number(str(reference["Part Number"])),
                        str(reference["Manufacturer"] or "").strip().casefold(),
                    ), [])
                )
                manual_baseline = _select_user_entered_quote(
                    portfolio_user_quotes,
                    mpn=reference["Part Number"],
                    quantity=demand,
                    preferred_currency=current_currency,
                )
                if analysis_key == str(reference["Analysis ID"] or ""):
                    baseline_offer = source_offer
                else:
                    candidates_for_bom = []
                    for supplier_name in dict.fromkeys(str(item.get("distributor") or "") for item in matching_offers):
                        candidate = select_cost_offer(
                            matching_offers,
                            mpn=reference["Part Number"],
                            supplier=supplier_name,
                            currency=current_currency,
                            quantity=demand,
                        )
                        if candidate:
                            candidates_for_bom.append(candidate)
                    baseline_offer = min(
                        candidates_for_bom,
                        key=lambda item: float(item["unit_price"]) * int(item.get("purchase_quantity") or demand),
                        default=None,
                    )
                    if manual_baseline and str(manual_baseline.get("currency") or "").upper() == current_currency.upper():
                        manual_total = float(manual_baseline["unit_price"]) * int(manual_baseline.get("purchase_quantity") or demand)
                        supplier_total = (
                            float(baseline_offer["unit_price"]) * int(baseline_offer.get("purchase_quantity") or demand)
                            if baseline_offer else None
                        )
                        if baseline_offer is None or (supplier_total is not None and manual_total < supplier_total):
                            baseline_offer = manual_baseline
                if not baseline_offer or str(baseline_offer.get("currency") or "").upper() != current_currency.upper():
                    continue
                portfolio_demands.append({
                    "bom_id": bom_key,
                    "analysis_id": analysis_key,
                    "name": _text(portfolio_analysis.get("project_name") or portfolio_analysis.get("filename"), "Saved BOM"),
                    "demand": demand,
                    "baseline_unit": float(baseline_offer["unit_price"]),
                    "baseline_purchase": int(_optional_number(baseline_offer.get("purchase_quantity")) or demand),
                    "baseline_offer": baseline_offer,
                    "manual_quotes": portfolio_user_quotes,
                })
            pool_qty = sum(int(item["demand"]) for item in portfolio_demands)
            selected_demand = next(
                (item for item in portfolio_demands if item["analysis_id"] == str(reference["Analysis ID"] or "")),
                None,
            )
            if selected_demand and pool_qty > selected_demand["demand"]:
                portfolio_baseline_cost = sum(float(item["baseline_unit"]) * int(item["baseline_purchase"]) for item in portfolio_demands)
                pool_candidates: List[tuple[float, int, Dict[str, Any]]] = []
                for supplier_name in dict.fromkeys(str(item.get("distributor") or "") for item in pooled_offers):
                    applicable = select_cost_offer(
                        pooled_offers,
                        mpn=reference["Part Number"],
                        supplier=supplier_name,
                        currency=current_currency,
                        quantity=pool_qty,
                    )
                    if applicable:
                        purchase_qty = int(applicable.get("purchase_quantity") or pool_qty)
                        pool_candidates.append((float(applicable["unit_price"]) * purchase_qty, purchase_qty, applicable))
                # A higher saved tier is considered only when its full invoice,
                # including surplus units, beats the portfolio baseline.
                for offer in pooled_offers:
                    threshold = _optional_number(offer.get("price_break_quantity"))
                    if threshold is None or threshold <= pool_qty:
                        continue
                    purchase_qty = effective_purchase_quantity(offer, max(pool_qty, int(threshold)))
                    if purchase_qty > 10_000_000:
                        continue
                    verified_tier = select_supplier_offer(
                        pooled_offers,
                        mpn=reference["Part Number"],
                        supplier=str(offer.get("distributor") or ""),
                        currency=current_currency,
                        quantity=purchase_qty,
                    )
                    if (
                        not verified_tier
                        or not math.isclose(float(verified_tier.get("unit_price") or 0), float(offer.get("unit_price") or 0), rel_tol=1e-8, abs_tol=1e-8)
                        or int(float(verified_tier.get("price_break_quantity") or 0)) != int(threshold)
                    ):
                        continue
                    pool_candidates.append((float(verified_tier["unit_price"]) * purchase_qty, purchase_qty, verified_tier))
                seen_manual_pool_quotes: set[tuple[str, float, int]] = set()
                for portfolio_demand in portfolio_demands:
                    for quote in portfolio_demand.get("manual_quotes") or []:
                        if not isinstance(quote, dict):
                            continue
                        applicable_manual = _select_user_entered_quote(
                            [quote],
                            mpn=reference["Part Number"],
                            quantity=pool_qty,
                            preferred_currency=current_currency,
                        )
                        if applicable_manual:
                            manual_purchase_qty = int(applicable_manual.get("purchase_quantity") or pool_qty)
                            manual_key = (
                                str(applicable_manual.get("supplier") or ""),
                                float(applicable_manual.get("unit_price") or 0),
                                manual_purchase_qty,
                            )
                            if manual_key not in seen_manual_pool_quotes:
                                seen_manual_pool_quotes.add(manual_key)
                                pool_candidates.append((
                                    float(applicable_manual["unit_price"]) * manual_purchase_qty,
                                    manual_purchase_qty,
                                    applicable_manual,
                                ))
                        breaks = quote.get("price_breaks") if isinstance(quote.get("price_breaks"), list) else []
                        for price_break in breaks:
                            if not isinstance(price_break, dict):
                                continue
                            try:
                                threshold = int(float(price_break.get("quantity")))
                                price = float(price_break.get("unit_price"))
                            except (TypeError, ValueError, OverflowError):
                                continue
                            if threshold <= pool_qty or threshold > 10_000_000 or price <= 0:
                                continue
                            manual_tier = _select_user_entered_quote(
                                [quote],
                                mpn=reference["Part Number"],
                                quantity=threshold,
                                preferred_currency=current_currency,
                            )
                            if not manual_tier or int(manual_tier.get("price_break_quantity") or 0) != threshold:
                                continue
                            manual_purchase_qty = int(manual_tier.get("purchase_quantity") or threshold)
                            manual_key = (
                                str(manual_tier.get("supplier") or ""),
                                float(manual_tier.get("unit_price") or 0),
                                manual_purchase_qty,
                            )
                            if manual_key not in seen_manual_pool_quotes:
                                seen_manual_pool_quotes.add(manual_key)
                                pool_candidates.append((
                                    float(manual_tier["unit_price"]) * manual_purchase_qty,
                                    manual_purchase_qty,
                                    manual_tier,
                                ))
                if pool_candidates:
                    optimized_total, pool_purchase_qty, pool_offer = min(pool_candidates, key=lambda item: item[0])
                    portfolio_savings = portfolio_baseline_cost - optimized_total
                    selected_savings = portfolio_savings * int(selected_demand["demand"]) / max(1, pool_qty)
                    if portfolio_savings > 0 and selected_savings > 0:
                        selected_current_cost = float(selected_demand["baseline_unit"]) * int(selected_demand["baseline_purchase"])
                        allocated_unit_cost = max(0.0, selected_current_cost - selected_savings) / max(1, int(selected_demand["demand"]))
                        pool_metrics = opportunity_metrics(
                            pool_offer,
                            int(pool_purchase_qty),
                            target_evidence=reference,
                            target_mpn=reference["Part Number"],
                        )
                        opportunities.append({
                            **pool_metrics,
                            "Part Number": reference["Part Number"],
                            "Recommended Part Number": reference["Part Number"],
                            "Analysis ID": reference["Analysis ID"],
                            "Project": reference["Project"],
                            "Description": reference["Description"],
                            "Component Category": reference["Component Category"],
                            "Image URL": reference["Image URL"],
                            "Image Context": reference["Image Context"],
                            "Manufacturer": reference["Manufacturer"],
                            "Category": "Portfolio volume pooling",
                            "Lever": "Multi-BOM volume pool",
                            "Supplier": pool_offer.get("distributor") or "Authorized supplier",
                            "Current Supplier": current_source,
                            "Projects": len(portfolio_groups),
                            "Units per Build": sum(int(row["Quantity per Build"]) for row in rows),
                            "Required Order Quantity": int(selected_demand["demand"]),
                            "Portfolio Pool Units": pool_qty,
                            "Portfolio BOM Count": len(portfolio_demands),
                            "Portfolio Total Savings": portfolio_savings,
                            "Current Unit Price": float(selected_demand["baseline_unit"]),
                            "Estimated Target Price": allocated_unit_cost,
                            "Estimated Run Savings": selected_savings,
                            "Current Build Cost": selected_current_cost,
                            "Optimized Build Cost": selected_current_cost - selected_savings,
                            "Savings Rate": selected_savings / selected_current_cost if selected_current_cost else 0,
                            "Currency": current_currency,
                            "Current Price Retrieved At": selected_demand["baseline_offer"].get("retrieved_at"),
                            "Current Price Evidence": "User-entered price · not independently verified" if selected_demand["baseline_offer"].get("source_kind") == "user-entered" else "Saved supplier snapshot",
                            "Target Price Retrieved At": pool_offer.get("retrieved_at"),
                            "Target Price Evidence": "User-entered price · not independently verified" if pool_offer.get("source_kind") == "user-entered" else "Saved supplier price break",
                            "Price Source URL": pool_offer.get("product_url"),
                            "Extra Quantity": int(pool_purchase_qty) - pool_qty,
                            "Recommended Purchase Quantity": int(pool_purchase_qty),
                            "Risk Score": risk_score,
                            "Risk Label": "Review pooling and confirm all BOM demand before purchase",
                            "Risk Context": f"Scenario assumes build quantity {build_qty:,} for each of {len(portfolio_demands)} active BOMs. No combined purchase order is recorded.",
                            "Reason": (
                                f"Pooling {pool_qty:,} required units across {len(portfolio_demands)} active BOMs at "
                                f"{current_currency} {float(pool_offer['unit_price']):,.4g} from {pool_offer.get('distributor')} "
                                f"estimates {current_currency} {portfolio_savings:,.2f} in portfolio savings. "
                                f"The scenario buys {pool_purchase_qty:,} units including {int(pool_purchase_qty) - pool_qty:,} surplus. "
                                "Confirm shared demand, inventory, freight, tax, and buyer authorization before ordering."
                            ),
                        })

    # Collapse the same purchasing action when separate heuristics discover
    # it (for example, an exact-quantity distributor switch can also match a
    # recorded price-break row). A checkbox must represent one transaction.
    def opportunity_action_key(opportunity: Dict[str, Any]) -> tuple[Any, ...]:
        supplier_key = lambda value: "".join(
            character for character in str(value or "").casefold() if character.isalnum()
        )
        return (
            str(opportunity.get("Analysis ID") or ""),
            normalize_part_number(str(opportunity.get("Part Number") or "")),
            str(opportunity.get("Manufacturer") or "").strip().casefold(),
            normalize_part_number(str(opportunity.get("Recommended Part Number") or opportunity.get("Part Number") or "")),
            supplier_key(opportunity.get("Current Supplier")),
            supplier_key(opportunity.get("Supplier")),
            str(opportunity.get("Currency") or "").upper(),
            int(opportunity.get("Required Order Quantity") or 0),
            int(opportunity.get("Recommended Purchase Quantity") or opportunity.get("Required Order Quantity") or 0),
            round(float(opportunity.get("Current Unit Price") or 0), 10),
            round(float(opportunity.get("Estimated Target Price") or 0), 10),
            str(opportunity.get("Portfolio BOM Count") or ""),
            str(opportunity.get("Portfolio Pool Units") or ""),
        )

    def opportunity_action_priority(opportunity: Dict[str, Any]) -> int:
        lever = str(opportunity.get("Lever") or "").casefold()
        current_packaging = str(opportunity.get("Current Packaging") or "").strip().casefold()
        target_packaging = str(opportunity.get("Target Packaging") or "").strip().casefold()
        if current_packaging and target_packaging and current_packaging != target_packaging:
            return 0
        if "price-break" in lever and int(opportunity.get("Extra Quantity") or 0) > 0:
            return 1
        if "price-break" not in lever:
            return 2
        return 3

    unique_opportunities: Dict[tuple[Any, ...], Dict[str, Any]] = {}
    for opportunity in opportunities:
        action_key = opportunity_action_key(opportunity)
        existing = unique_opportunities.get(action_key)
        if existing is None or opportunity_action_priority(opportunity) < opportunity_action_priority(existing):
            unique_opportunities[action_key] = opportunity
    opportunities = list(unique_opportunities.values())

    for opportunity in opportunities:
        opportunity.setdefault("Recommended Part Number", opportunity.get("Part Number"))
        opportunity.setdefault("Current Build Cost", float(opportunity.get("Current Unit Price") or 0) * int(opportunity.get("Required Order Quantity") or 0))
        opportunity.setdefault("Optimized Build Cost", float(opportunity.get("Estimated Target Price") or 0) * int(opportunity.get("Recommended Purchase Quantity") or opportunity.get("Required Order Quantity") or 0))
        opportunity.setdefault("Lever", str(opportunity.get("Category") or "Cost review"))
        opportunity.setdefault("Lifecycle Guardrail", "Lifecycle needs verification")
        opportunity.setdefault("Compliance Guardrail", "RoHS / REACH needs verification")
        opportunity.setdefault("Stock Guardrail", "Stock needs verification")
        opportunity.setdefault("Supplier Coverage Guardrail", "Supplier coverage needs verification")
        opportunity.setdefault("Lead Time Guardrail", "Lead-time needs verification")
        opportunity.setdefault("Guardrail Level", "Needs verification")
        opportunity.setdefault("Guardrail Summary", " · ".join((opportunity["Lifecycle Guardrail"], opportunity["Compliance Guardrail"], opportunity["Stock Guardrail"], opportunity["Supplier Coverage Guardrail"], opportunity["Lead Time Guardrail"])))
        stable_key = "|".join((
            str(opportunity.get("Analysis ID") or ""),
            str(build_qty),
            normalize_part_number(str(opportunity.get("Part Number") or "")),
            str(opportunity.get("Manufacturer") or "").casefold(),
            str(opportunity.get("Category") or ""),
            normalize_part_number(str(opportunity.get("Recommended Part Number") or "")),
            str(opportunity.get("Supplier") or ""),
            str(opportunity.get("Required Order Quantity") or ""),
            str(opportunity.get("Recommended Purchase Quantity") or opportunity.get("Required Order Quantity") or ""),
            str(opportunity.get("Estimated Target Price") or ""),
            str(opportunity.get("Current Price Retrieved At") or ""),
            str(opportunity.get("Target Price Retrieved At") or ""),
            str(opportunity.get("Estimated Run Savings") or ""),
        ))
        opportunity["Opportunity ID"] = hashlib.sha256(stable_key.encode("utf-8")).hexdigest()[:20]
    opportunities.sort(key=lambda row: (-row["Estimated Run Savings"], row["Part Number"]))
    best_by_part: Dict[tuple[str, str], Dict[str, Any]] = {}
    for row in opportunities:
        key = identity(str(row["Part Number"]), str(row.get("Manufacturer") or ""), len(best_by_part))
        if key not in best_by_part:
            best_by_part[key] = row
    savings_currencies = {row["Currency"] for row in best_by_part.values()}
    estimated_savings = (
        sum(float(row["Estimated Run Savings"]) for row in best_by_part.values())
        if best_by_part and len(savings_currencies) == 1
        else 0.0 if not best_by_part
        else None
    )
    estimated_optimized_cost = (
        max(0.0, production_run_cost - estimated_savings)
        if production_run_cost is not None and estimated_savings is not None
        and (not savings_currencies or savings_currencies == currencies)
        else None
    )

    drivers: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for row in priced:
        key = (row["Part Number"].casefold(), row["Manufacturer"].casefold(), row["Currency"])
        driver = drivers.get(key)
        if driver is None:
            driver = {
                **{name: value for name, value in row.items() if name not in {"Verified Offers", "All Verified Offers", "_Identity", "_User Entered Quotes"}},
                "Quantity per Build": 0,
                "Extended Cost per Build": 0.0,
                "Extended Cost at Build Quantity": 0.0,
                "Supplier Sources": 0,
            }
            drivers[key] = driver
        driver["Quantity per Build"] += int(row["Quantity per Build"])
        driver["Extended Cost per Build"] += float(row["Extended Cost per Build"] or 0)
        driver["Extended Cost at Build Quantity"] += float(row["Extended Cost at Build Quantity"] or 0)
        driver["Supplier Sources"] = max(driver["Supplier Sources"], int(row["Supplier Sources"] or 0))
    top_cost_parts = []
    for currency_code in sorted(currencies):
        top_cost_parts.extend(sorted(
            [row for row in drivers.values() if row["Currency"] == currency_code],
            key=lambda row: -float(row["Extended Cost at Build Quantity"] or 0),
        ))

    sourcing_risk_cost = sum(
        float(row["Extended Cost at Build Quantity"] or 0)
        for row in priced
        if row["Supplier Sources"] <= 1
        or (row["Available Stock"] is not None and row["Available Stock"] <= 0)
    ) if len(currencies) == 1 else None

    recommendations = []
    if opportunities:
        top = opportunities[0]
        recommendations.append(
            f"Review {top['Part Number']}: the best estimated saving is "
            f"{_format_money(top['Estimated Run Savings'], top['Currency'])} at the stated build quantity."
        )
    if missing_price:
        recommendations.append(
            f"Add current pricing for {len(missing_price)} component line(s); the subtotal is partial until these are priced."
        )
    if sourcing_risk_cost is not None and sourcing_risk_cost > 0:
        recommendations.append(
            f"{_format_money(sourcing_risk_cost, next(iter(currencies)))} of priced production spend is attached to "
            "single-source or no-stock records."
        )
    if not recommendations:
        recommendations.append("No verified price reduction is available from the saved supplier evidence.")

    return {
        "rows": [{key: value for key, value in row.items() if not key.startswith("_")} for row in normalized],
        "priced_rows": [{key: value for key, value in row.items() if not key.startswith("_")} for row in priced],
        "missing_price_rows": [{key: value for key, value in row.items() if not key.startswith("_")} for row in missing_price],
        "opportunities": opportunities,
        "top_cost_parts": top_cost_parts,
        "build_quantity": build_qty,
        "target_unit_cost": target,
        "target_cost_gap": (
            current_cost_per_build - target
            if target is not None and complete_cost_per_build is not None
            else None
        ),
        "current_cost_per_build": current_cost_per_build,
        "complete_cost_per_build": complete_cost_per_build,
        "production_run_cost": production_run_cost,
        "estimated_savings": estimated_savings,
        "estimated_optimized_cost": estimated_optimized_cost,
        "currency": next(iter(currencies)) if len(currencies) == 1 else "",
        "currencies": sorted(currencies),
        "priced_subtotals_per_build": priced_per_build,
        "priced_subtotals_at_build_quantity": priced_run_cost,
        "mixed_currency_totals": priced_run_cost,
        "pricing_coverage": pricing_coverage,
        "priced_component_count": len(priced),
        "user_entered_price_count": sum(
            1 for row in priced if str(row.get("Price Evidence") or "").startswith("User-entered")
        ),
        "missing_component_count": len(missing_price),
        "sourcing_risk_cost": sourcing_risk_cost,
        "recommendations": recommendations[:4],
        "project_count": len(analyses),
        "component_count": len(normalized),
    }


def _optional_number(value: Any) -> float | None:
    if value is None or str(value).strip().casefold() in {"", "nan", "none", "<na>"}:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if pd.notna(number) else None


def _css() -> None:
    st.markdown(
        """
        <style id="cadivor-cost-optimization-22" data-cadivor-layout-style="true">
          .st-key-cost_optimization_workspace{width:100%;max-width:1500px;margin:0 auto;box-sizing:border-box}
          .cv21-page{width:100%;max-width:1500px;margin:0 auto;box-sizing:border-box}
          .cv21-heading{display:grid;grid-template-columns:minmax(0,1fr) minmax(180px,250px);align-items:end;gap:24px;margin:0 0 20px}
          .cv21-eyebrow{margin:0 0 8px;color:#2563eb;font-size:12px;font-weight:850;letter-spacing:.08em;text-transform:uppercase}
          .cv21-title{margin:0 0 8px;color:#0f172a;font-size:34px;line-height:1.12;font-weight:900;letter-spacing:-.04em}
          .cv21-copy{margin:0;color:#52647a;font-size:14px;font-weight:600;line-height:1.55;max-width:900px}
          .cv21-kpi-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin:22px 0 28px}
          .cv21-kpi{display:flex;align-items:center;gap:16px;min-height:132px;padding:20px 21px;border:1px solid #d9e8fb;border-radius:18px;background:linear-gradient(135deg,#f5faff 0%,#edf6ff 100%);box-sizing:border-box}
          .cv21-kpi-icon{display:inline-flex;align-items:center;justify-content:center;width:58px;height:58px;flex:0 0 58px;border-radius:50%;background:#dbeafe;color:#2563eb}
          .cv21-kpi-icon svg{display:block;width:26px;height:26px}
          .cv21-kpi-label{color:#475569;font-size:13px;font-weight:750;line-height:1.35}
          .cv21-kpi-value{margin-top:8px;color:#0f172a;font-size:30px;font-weight:900;line-height:1.05;letter-spacing:-.04em}
          .cv21-kpi-note{margin-top:7px;color:#64748b;font-size:12px;font-weight:600;line-height:1.4}
          .cv21-section-heading{display:flex;align-items:center;justify-content:space-between;gap:18px;margin:0 0 12px}
          .cv21-section-title{margin:0;color:#0f172a;font-size:21px;font-weight:850;letter-spacing:-.025em;line-height:1.25}
          .cv21-section-subtitle{margin:5px 0 0;color:#64748b;font-size:13px;font-weight:600;line-height:1.45}
          .cv21-table-card{width:100%;border:1px solid #dbe3ef;border-radius:16px;background:#fff;overflow:hidden;box-shadow:0 6px 20px rgba(15,23,42,.035);box-sizing:border-box}
          .cv21-table-scroll{width:100%;overflow-x:auto}
          .cv21-table{width:100%;min-width:900px;border-collapse:separate;border-spacing:0;color:#0f172a}
          .cv21-table th{height:42px;padding:10px 12px;background:#f1f5f9;border-bottom:1px solid #dce4ee;color:#64748b;text-align:left;font-size:10px;font-weight:850;letter-spacing:.06em;text-transform:uppercase;white-space:nowrap}
          .cv21-table td{height:64px;padding:10px 12px;border-bottom:1px solid #e5eaf1;vertical-align:middle;text-align:left;font-size:12px;font-weight:620;line-height:1.35}
          .cv21-table tbody tr:last-child td{border-bottom:0}
          .cv21-table tbody tr:hover{background:#f8fbff}
          .cv21-rank{width:42px;color:#64748b;font-weight:800}
          .cv21-component{display:flex;align-items:center;gap:12px;min-width:210px}
          .cv21-component .cv-part-photo{width:48px;height:48px;flex:0 0 48px;margin:0;border-radius:10px}
          .cv21-component .cv-part-photo__placeholder svg{width:30px;height:30px}
          .cv21-component-copy{min-width:0}
          .cv21-component-name{overflow:hidden;color:#0f172a;font-size:13px;font-weight:800;text-overflow:ellipsis;white-space:nowrap}
          .cv21-component-mpn{margin-top:3px;color:#64748b;font-size:11px;font-weight:600;line-height:1.3;overflow-wrap:anywhere}
          .cv21-price{white-space:nowrap;font-variant-numeric:tabular-nums;font-weight:750}
          .cv21-path-title{color:#0f172a;font-size:12px;font-weight:780}
          .cv21-path-copy{display:-webkit-box;max-width:260px;margin-top:4px;overflow:hidden;color:#64748b;font-size:11px;font-weight:550;line-height:1.35;-webkit-box-orient:vertical;-webkit-line-clamp:2}
          .cv21-savings-amount{display:flex;align-items:center;justify-content:space-between;gap:8px;color:#0f172a;font-size:12px;font-weight:850;font-variant-numeric:tabular-nums;white-space:nowrap}
          .cv21-savings-rate{color:#64748b;font-size:10px;font-weight:700}
          .cv21-progress{width:100%;height:7px;margin-top:7px;border-radius:999px;background:#e6eef8;overflow:hidden}
          .cv21-progress span{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,#3b82f6,#2563eb)}
          .cv21-review-pill{display:inline-flex;align-items:center;justify-content:center;padding:6px 9px;border:1px solid #fde68a;border-radius:8px;background:#fffbeb;color:#a16207;font-size:10px;font-weight:800;white-space:nowrap}
          .cv21-review-cell{display:flex;flex-direction:column;align-items:flex-start;gap:6px}
          .cv21-row-action{color:#2563eb;font-size:11px;font-weight:750;text-decoration:none;white-space:nowrap}
          .cv21-row-action:hover{text-decoration:underline;text-underline-offset:3px}
          .cv21-empty{margin:0;padding:24px;border:1px dashed #cbd5e1;border-radius:14px;background:#f8fafc;color:#64748b;font-size:13px;font-weight:620;line-height:1.5}
          .cv21-data-note{margin:12px 0 18px;color:#64748b;font-size:12px;font-weight:600;line-height:1.5}
          .cv21-detail-heading{margin:0 0 12px;color:#0f172a;font-size:17px;font-weight:850}
          .st-key-cost_optimization_opportunities{width:100%;max-width:none;margin:0 0 22px;padding:18px;border:1px solid #dbe3ef;border-radius:18px;background:#fff;box-shadow:0 8px 24px rgba(15,23,42,.04);box-sizing:border-box}
          .st-key-cost_optimization_opportunities .cv21-table-card{border:0;border-radius:12px;box-shadow:none}
          .st-key-cost_optimization_opportunities .cv21-table-scroll{border:1px solid #e5eaf1;border-radius:12px}
          .cv21-table th:first-child{width:42px}.cv21-table th:nth-child(2){width:25%}.cv21-table th:nth-child(3){width:13%}.cv21-table th:nth-child(4){width:24%}.cv21-table th:nth-child(5){width:18%}.cv21-table th:nth-child(6){width:120px}
          .st-key-cost_optimization_opportunities [data-testid="stButton"] button{min-height:40px;border-radius:9px;font-weight:750;white-space:nowrap}
          @media(max-width:1100px){
            .cv21-page{max-width:100%}
            .st-key-cost_optimization_opportunities{padding:14px}

            .cv21-kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
            .cv21-kpi:last-child{grid-column:1/-1}
            .cv21-heading{grid-template-columns:minmax(0,1fr) minmax(170px,220px)}
            .cv21-title{font-size:30px}
          }
          @media(max-width:760px){
            .cv21-kpi-grid{grid-template-columns:1fr;gap:10px;margin:16px 0 22px}
            .cv21-kpi,.cv21-kpi:last-child{grid-column:auto;min-height:104px;padding:16px}
            .cv21-heading{grid-template-columns:1fr;gap:12px}
            .cv21-title{font-size:27px}
            .cv21-section-heading{align-items:flex-start;flex-direction:column}
          }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _opportunity_table_markup(rows: List[Dict[str, Any]]) -> str:
    """Render the ranked opportunity table with the same safe component art as Compare Parts."""
    if not rows:
        return ""

    maximum_savings = max(
        (_number(row.get("Estimated Run Savings"), 0.0) for row in rows),
        default=0.0,
    )
    body = []
    for index, row in enumerate(rows, start=1):
        part_number = _text(row.get("Part Number"), "Component")
        description = _text(row.get("Description"), "")
        manufacturer = _text(row.get("Manufacturer"), "")
        if description:
            component_name = description
            component_meta = part_number
        elif manufacturer and manufacturer.casefold() != "unknown":
            component_name = manufacturer
            component_meta = part_number
        else:
            component_name = part_number
            component_meta = "Part number"

        safe_name = html.escape(component_name)
        safe_part_number = html.escape(component_meta)
        safe_category = html.escape(_text(row.get("Category"), "Cost review"))
        reason = html.escape(_text(row.get("Reason"), ""))
        photo = part_image_markup(
            row.get("Image URL"),
            part_number,
            size=48,
            part=row.get("Image Context") or {
                "description": description,
                "manufacturer": manufacturer,
                "category": row.get("Component Category"),
            },
        )
        unit_price = _number(row.get("Current Unit Price"), 0.0)
        estimated_savings = _number(row.get("Estimated Run Savings"), 0.0)
        currency = _text(row.get("Currency"))
        savings_rate = max(0, min(100, int(round(_number(row.get("Savings Rate"), 0.0) * 100))))
        bar_width = (
            max(0, min(100, int(round(estimated_savings / maximum_savings * 100))))
            if maximum_savings > 0 else 0
        )
        from src.ui.navigation import alternative_finder_href

        alternative_url = alternative_finder_href(
            mpn=part_number,
            manufacturer=manufacturer,
            description=description,
            risk=str(row.get("Risk Score") or ""),
            analysis_id=str(row.get("Analysis ID") or ""),
            return_analysis_id=str(row.get("Analysis ID") or ""),
            source_page="cost_optimization",
            project_name=str(row.get("Project") or ""),
            bom_name=str(row.get("Project") or ""),
        )
        body.append(
            "<tr>"
            f"<td class='cv21-rank'>{index}</td>"
            "<td><div class='cv21-component'>"
            f"{photo}<div class='cv21-component-copy'><div class='cv21-component-name'>{safe_name}</div>"
            f"<div class='cv21-component-mpn'>{safe_part_number}</div></div></div></td>"
            f"<td class='cv21-price'>{html.escape(_format_money(unit_price, currency))}</td>"
            f"<td><div class='cv21-path-title'>{safe_category}</div>"
            f"<div class='cv21-path-copy'>{reason}</div></td>"
            "<td><div class='cv21-savings-amount'>"
            f"<span>{html.escape(_format_money(estimated_savings, currency))}</span>"
            f"<span class='cv21-savings-rate'>{savings_rate}%</span></div>"
            f"<div class='cv21-progress' role='presentation'><span style='width:{bar_width}%'></span></div></td>"
            "<td class='cv21-review-cell'>"
            "<span class='cv21-review-pill' title='Calculated from timestamped supplier snapshots for exact parts; confirm the supplier quote and engineering fit before action'>Confirm quote</span>"
            f"<a class='cv21-row-action' href='{html.escape(alternative_url, quote=True)}' target='_self'>Find alternatives</a></td>"
            "</tr>"
        )
    return (
        "<div class='cv21-table-card'><div class='cv21-table-scroll'>"
        "<table class='cv21-table'><thead><tr>"
        "<th>#</th><th>Component</th><th>Higher saved quote</th>"
        "<th>Evidence and quantity</th><th>Saved quote spread</th><th>Review status</th>"
        "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div></div>"
    )


def _currency(value: Any, *, currency: str = "", show_zero: bool = True) -> str:
    if value is None:
        return "Not comparable"
    amount = _number(value, 0.0)
    if not show_zero and amount <= 0:
        return "—"
    return _format_money(amount, currency)


def render_cost_optimization(
    *,
    intelligence: Dict[str, Any],
    internal_nav_button: Callable[..., Any],
    control: Callable[[], Any] | None = None,
) -> None:
    from src.ui.approved_pages import begin_approved_page, end_approved_page
    from src.ui.cadivor_design_system.icons import lucide

    begin_approved_page()
    _css()

    with st.container(key="cost_optimization_workspace"):
        heading_col, control_col = st.columns([4.0, 1.25], vertical_alignment="bottom")
        with heading_col:
            st.markdown(
                """
                <div class="cv-ap cv21-page">
                  <p class="cv21-eyebrow">Cost optimization</p>
                  <h1 class="cv21-title">Cost optimization</h1>
                  <p class="cv21-copy">Compare exact-part, timestamped supplier price snapshots and quantity breaks. Cadivor only calculates a price spread when the saved offers are comparable.</p>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with control_col:
            if control is not None:
                control()

        component_count = int(intelligence.get("component_count", 0) or 0)
        priced_count = len(intelligence.get("priced_rows") or [])
        pricing_coverage = int(intelligence.get("pricing_coverage", 0) or 0)
        has_priced_components = component_count > 0 and priced_count > 0
        currency = str(intelligence.get("currency") or "")
        mixed_currency = len(intelligence.get("currencies") or []) > 1
        savings_text = (
            "Multiple currencies" if mixed_currency and intelligence.get("estimated_savings") is None
            else _currency(intelligence.get("estimated_savings"), currency=currency, show_zero=bool(intelligence.get("opportunities")))
        )
        spend_text = (
            "Multiple currencies" if mixed_currency and intelligence.get("production_run_cost") is None
            else _currency(intelligence.get("production_run_cost"), currency=currency, show_zero=has_priced_components)
        )
        opportunities = list(intelligence.get("opportunities") or [])
        opportunity_count = len(opportunities)
        build_quantity = int(intelligence.get("build_quantity", 1) or 1)

        if has_priced_components:
            savings_note = (
                f"Saved distributor price spread across {build_quantity:,} builds; excludes freight, tax, MOQ, and checkout"
                if opportunity_count else "Requires two comparable exact-part supplier offers at the BOM quantity"
            )
            spend_note = f"{priced_count} of {component_count} components have exact-part, timestamped price snapshots"
        else:
            savings_note = "No comparable supplier price spread is available"
            spend_note = "No exact-part, timestamped supplier price snapshots are available"

        if opportunity_count:
            opportunity_note = "Ranked by exact-part saved supplier price spread at the stated quantity"
        else:
            opportunity_note = "Two comparable supplier snapshots are required"

        kpis = [
            ("Comparable quote spread", savings_text, savings_note, "dollar-sign"),
            ("Addressable spend", spend_text, spend_note, "chart"),
            ("Opportunities", f"{opportunity_count:,}", opportunity_note, "lightbulb"),
        ]
        kpi_markup = []
        for label, value, note, icon_name in kpis:
            icon = lucide(icon_name, size=24)
            kpi_markup.append(
                "<article class='cv21-kpi'><span class='cv21-kpi-icon' aria-hidden='true'>"
                + icon
                + "</span><div><div class='cv21-kpi-label'>"
                + html.escape(label)
                + "</div><div class='cv21-kpi-value'>"
                + html.escape(value)
                + "</div><div class='cv21-kpi-note'>"
                + html.escape(note)
                + "</div></div></article>"
            )
        st.markdown(
            "<div class='cv-ap cv21-page'><section class='cv21-kpi-grid'>"
            + "".join(kpi_markup)
            + "</section></div>",
            unsafe_allow_html=True,
        )

        if component_count == 0:
            st.info("Upload and analyze a BOM to populate cost optimization with your saved component data.")
        elif pricing_coverage < 100:
            st.caption(
                f"{pricing_coverage}% of component lines have exact-part, timestamped supplier price snapshots. "
                "Catalog snapshots can differ from checkout prices."
            )

        category_options = sorted(
            {
                _text(row.get("Category"), "Cost review")
                for row in opportunities
            }
        )
        filter_key = "cost_optimization_category_filter"
        filter_options = ["All opportunities", *category_options]
        if st.session_state.get(filter_key) not in filter_options:
            st.session_state[filter_key] = filter_options[0]

        with st.container(key="cost_optimization_opportunities"):
            title_col, filter_col = st.columns([3.4, 1.15], vertical_alignment="center")
            with title_col:
                st.markdown(
                    """
                    <div class="cv21-section-heading">
                      <div>
                        <h2 class="cv21-section-title">Comparable supplier quote spreads</h2>
                        <p class="cv21-section-subtitle">Differences use exact-MPN saved supplier snapshots in one currency at a stated quantity; confirm with the supplier before purchasing.</p>
                      </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            with filter_col:
                selected_category = st.selectbox(
                    "Filter opportunities",
                    filter_options,
                    key=filter_key,
                    label_visibility="collapsed",
                    disabled=not category_options,
                )

            filtered_opportunities = (
                opportunities
                if selected_category == "All opportunities"
                else [row for row in opportunities if _text(row.get("Category"), "Cost review") == selected_category]
            )
            visible_opportunities = filtered_opportunities[:8]
            if visible_opportunities:
                st.markdown(
                    _opportunity_table_markup(visible_opportunities),
                    unsafe_allow_html=True,
                )
                if len(filtered_opportunities) > len(visible_opportunities):
                    st.caption(
                        f"Showing the top {len(visible_opportunities)} of {len(filtered_opportunities)} opportunities."
                    )

                labels = [
                    f"{_text(row.get('Part Number'), 'Component')} · {_text(row.get('Category'), 'Cost review')}"
                    for row in visible_opportunities
                ]
                option_map = dict(zip(labels, visible_opportunities))
                action_key = "cost_optimization_selected_opportunity"
                if st.session_state.get(action_key) not in option_map:
                    st.session_state[action_key] = labels[0]
                action_cols = st.columns([4.6, 1.2, 1.2], vertical_alignment="center")
                with action_cols[0]:
                    selected_label = st.selectbox(
                        "Choose an opportunity to review",
                        labels,
                        key=action_key,
                        label_visibility="collapsed",
                    )
                selected_row = option_map[selected_label]
                with action_cols[1]:
                    internal_nav_button(
                        "Find alternatives",
                        "Alternative Finder",
                        key="cost_selected_find_alternatives",
                        original_part=selected_row["Part Number"],
                        manufacturer=selected_row.get("Manufacturer", ""),
                        description=selected_row.get("Description", ""),
                        risk=str(selected_row.get("Risk Score") or ""),
                        analysis_id=selected_row.get("Analysis ID", ""),
                        return_analysis_id=selected_row.get("Analysis ID", ""),
                        project_name=selected_row.get("Project", ""),
                        bom_name=selected_row.get("Project", ""),
                        source_page="cost_optimization",
                        use_container_width=True,
                    )
                with action_cols[2]:
                    internal_nav_button(
                        "Review sourcing",
                        "Procurement Advisor",
                        key="cost_selected_review_sourcing",
                        original_part=selected_row["Part Number"],
                        use_container_width=True,
                    )
            elif opportunities:
                st.markdown(
                    "<p class='cv21-empty'>No opportunities match this filter. Select another opportunity type to continue.</p>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    "<p class='cv21-empty'>No exact-part, timestamped supplier offers currently support a same-currency price comparison at a known quantity. Record a supplier quote or rerun the analysis to add evidence.</p>",
                    unsafe_allow_html=True,
                )

        with st.expander("Cost data quality and detailed records"):
            st.markdown('<div class="cv21-detail-heading">Cost data quality</div>', unsafe_allow_html=True)
            quality_cols = st.columns(2)
            with quality_cols[0]:
                st.markdown(
                    f"<div class='cv21-kpi'><div><div class='cv21-kpi-label'>Pricing coverage</div>"
                    f"<div class='cv21-kpi-value'>{pricing_coverage}%</div>"
                    f"<div class='cv21-kpi-note'>{priced_count} of {component_count} rows have an exact-part, timestamped supplier price snapshot</div></div></div>",
                    unsafe_allow_html=True,
                )
            with quality_cols[1]:
                st.markdown(
                    f"<div class='cv21-kpi'><div><div class='cv21-kpi-label'>Single-source or no-stock spend</div>"
                    f"<div class='cv21-kpi-value'>{html.escape(_currency(intelligence.get('sourcing_risk_cost'), currency=currency, show_zero=has_priced_components))}</div>"
                    f"<div class='cv21-kpi-note'>Saved price snapshot spend with one quote source or a timestamped zero-stock observation</div></div></div>",
                    unsafe_allow_html=True,
                )

            photo_column = st.column_config.ImageColumn("Part photo", width="small")
            if intelligence.get("top_cost_parts"):
                st.markdown('<div class="cv21-detail-heading">Highest recorded component costs</div>', unsafe_allow_html=True)
                top_df = pd.DataFrame(intelligence["top_cost_parts"])
                cadivor_engineering_dataframe(
                    top_df[
                        [
                            "Project",
                            "Part Number",
                            "Image URL",
                            "Manufacturer",
                        "Quantity per Build",
                            "Unit Price",
                        "Currency",
                            "Extended Cost per Build",
                            "Supplier Sources",
                            "Available Stock",
                            "Risk Score",
                        ]
                    ],
                    column_config={
                        "Image URL": photo_column,
                        "Unit Price": st.column_config.NumberColumn(format="%.4f"),
                        "Extended Cost per Build": st.column_config.NumberColumn(format="%.2f"),
                    },
                )
            missing_tab, all_tab = st.tabs(["Missing price data", "All cost records"])
            with missing_tab:
                if intelligence.get("missing_price_rows"):
                    missing_df = pd.DataFrame(intelligence["missing_price_rows"])
                    cadivor_engineering_dataframe(
                        missing_df[
                            [
                                "Project",
                                "Part Number",
                                "Image URL",
                                "Manufacturer",
                                "Quantity per Build",
                                "Supplier Sources",
                                "Available Stock",
                                "Risk Score",
                            ]
                        ],
                        column_config={"Image URL": photo_column},
                    )
                else:
                    st.success("Every saved component record contains pricing data.")
            with all_tab:
                if intelligence.get("rows"):
                    all_df = pd.DataFrame(intelligence["rows"])
                    cadivor_engineering_dataframe(
                        all_df[
                            [
                                "Project",
                                "Part Number",
                                "Image URL",
                                "Manufacturer",
                                "Quantity per Build",
                                "Unit Price",
                                "Currency",
                                "Extended Cost per Build",
                                "Supplier Sources",
                                "Available Stock",
                                "Lifecycle",
                                "Risk Score",
                            ]
                        ],
                        column_config={
                            "Image URL": photo_column,
                            "Unit Price": st.column_config.NumberColumn(format="%.4f"),
                            "Extended Cost per Build": st.column_config.NumberColumn(format="%.2f"),
                        },
                    )
                else:
                    st.info("No saved component records are available.")
        end_approved_page()
