"""Bounded mitigation hydration and diagnostics for supply-risk refreshes."""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any, Callable

from apps.api.supply_diagnostics import supplier_stock_diagnostics, supplier_family
from apps.api.manufacturer_identity import manufacturers_match
from integrations.supplier_request_manager import supplier_time_budget
from src.normalizer import normalize_part_number

DISCOVERY_LIMIT = 50
HYDRATION_LIMIT = 2
SUPPLIER_BUDGET_SECONDS = 4
EXACT_BATCH_BUDGET_SECONDS = 34
DISCOVERY_BATCH_GRACE_SECONDS = 4
SNAPSHOT_MAX_AGE_SECONDS = 900


def classify_supply_blocker(offers: list[dict], lifecycle: Any, conflict: bool,
                            required: int, horizon: float) -> dict:
    """Classify using identity-validated, authorized exact-MPN offers only."""
    stocks: dict[str, int] = {}
    usable: dict[str, int] = {}
    for offer in offers:
        if not offer.get("stock_verified") or not offer.get("is_current"):
            continue
        source = supplier_family(offer.get("supplier"))
        try:
            stock = float(offer["stock"])
            if not source or not math.isfinite(stock) or stock < 0:
                continue
            stock = int(stock)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        stocks[source] = max(stocks.get(source, 0), stock)
        try:
            lead = float(offer["lead_time_weeks"])
            lead_ok = math.isfinite(lead) and 0 <= lead <= horizon
        except (KeyError, TypeError, ValueError, OverflowError):
            lead_ok = False
        # Immediate means verified on-hand stock. Longer horizons require
        # a reported lead time within the selected planning window.
        if horizon == 0 or lead_ok:
            usable[source] = max(usable.get(source, 0), stock)
    reasons = []
    if not stocks:
        reasons.append("stock_unverified")
    elif sum(stocks.values()) < required:
        reasons.append("stock_shortfall")
    elif sum(usable.values()) < required:
        reasons.append("lead_time_outside_horizon_or_unknown")
    if conflict:
        reasons.append("lifecycle_conflict")
    elif re.search(r"obsolete|eol|nrnd|not recommended", str(lifecycle or ""), re.I):
        reasons.append("lifecycle_risk")
    # A horizon-only shortfall remains a planning warning. It must not
    # trigger catalog searches for an otherwise stocked, active part.
    discovery_reasons = {"stock_unverified", "stock_shortfall", "lifecycle_conflict", "lifecycle_risk"}
    return {"needs_alternates": any(reason in discovery_reasons for reason in reasons), "reasons": reasons,
            "verified_stock": sum(stocks.values()) if stocks else None,
            "within_horizon_stock": sum(usable.values()) if stocks else None}


def snapshot_key(mpn: str, manufacturer: str) -> str:
    identity = re.sub(r"[^a-z0-9]", "", normalize_part_number(mpn).casefold())
    return f"{identity}::{manufacturer.strip().casefold()}"


def fresh_snapshot(snapshot: dict[str, Any], now: datetime | None = None) -> bool:
    try:
        timestamp = datetime.fromisoformat(str(snapshot.get("exact_snapshot_at") or "").replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            return False
        age = ((now or datetime.now(timezone.utc)) - timestamp).total_seconds()
        return 0 <= age <= SNAPSHOT_MAX_AGE_SECONDS and isinstance(snapshot.get("_discovery_context"), dict)
    except (TypeError, ValueError):
        return False


def public_evidence(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key != "_discovery_context"}


def simulation_fit_evidence(candidate: dict, matched: list[dict], original_mpn: str) -> bool:
    """Package/category evidence for a provisional what-if, never EDR approval."""
    from src.component_family_profiles import infer_family_id
    from src.datasheet_comparison import _source_text_is_authoritative

    family = str(candidate.get("comparison_family") or "")
    if not original_mpn or not family or family == "General electronic component":
        return False
    if not any(infer_family_id(row) == family for row in matched):
        return False
    rows = candidate.get("comparison_rows") or []
    if not isinstance(rows, list):
        return False
    package_match = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (normalize_part_number(str(row.get("Part A MPN") or "")) != normalize_part_number(original_mpn)
            or normalize_part_number(str(row.get("Part B MPN") or "")) != normalize_part_number(str(candidate.get("mpn") or ""))):
            return False
        key = str(row.get("Key") or "").casefold()
        status = str(row.get("Status") or "").casefold()
        if key not in {"lifecycle_status", "rohs_status", "reach_status"} and status in {"different", "conflicting"}:
            return False
        if (key in {"package", "footprint"} and status == "match"
            and _source_text_is_authoritative(row.get("OriginalSource"))
            and _source_text_is_authoritative(row.get("CandidateSource"))):
            package_match = True
    return package_match


def catalog_simulation_fit(candidate: dict, matched: list[dict], original_mpn: str) -> bool:
    """Use category-specific listing agreement for a what-if, never approval.

    Require a substantive family parameter and package agreement, or two
    substantive family parameters. Known differences and conflicts reject it.
    """
    from src.component_family_profiles import get_family_profile, infer_family_id
    family = str(candidate.get("comparison_family") or "")
    if not original_mpn or not family or family == "General electronic component":
        return False
    if not any(infer_family_id(row) == family for row in matched):
        return False
    profile = get_family_profile(family)
    substantive = {field.key for field in profile.fields if field.required
                   and field.key not in {"package", "pin_count", "lifecycle_status", "rohs_status", "reach_status"}}
    rows = candidate.get("comparison_rows") or []
    if not isinstance(rows, list):
        return False
    agreements = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (normalize_part_number(str(row.get("Part A MPN") or "")) != normalize_part_number(original_mpn)
            or normalize_part_number(str(row.get("Part B MPN") or "")) != normalize_part_number(str(candidate.get("mpn") or ""))):
            return False
        key = str(row.get("Key") or "")
        status = str(row.get("Status") or "").casefold()
        if key in {"lifecycle_status", "rohs_status", "reach_status"}:
            continue
        if status in {"different", "conflicting"}:
            return False
        if status in {"match", "listing agreement"}:
            agreements.add(key)
    matched_specs = agreements & substantive
    return bool((matched_specs and "package" in agreements) or len(matched_specs) >= 2)


def provisional_category_value_match(candidate: dict, matched: list[dict], original_mpn: str) -> bool:
    """Permit a category/value match for planning while rejecting known spec conflicts.

    This evidence cannot qualify a replacement for a revision. The EDR workflow
    independently requires the engineer's signed verification.
    """
    from src.component_family_profiles import get_family_profile, infer_family_id
    family = str(candidate.get("comparison_family") or "")
    if not original_mpn or not family or family == "General electronic component":
        return False
    if not any(infer_family_id(row) == family for row in matched):
        return False
    profile = get_family_profile(family)
    values = {field.key for field in profile.fields if field.required and field.key not in {
        "package", "footprint", "pin_count", "mounting_style", "tolerance",
        "lifecycle_status", "rohs_status", "reach_status"
    }}
    agreement = False
    for row in candidate.get("comparison_rows") or []:
        if not isinstance(row, dict):
            continue
        if (normalize_part_number(str(row.get("Part A MPN") or "")) != normalize_part_number(original_mpn)
            or normalize_part_number(str(row.get("Part B MPN") or "")) != normalize_part_number(str(candidate.get("mpn") or ""))):
            return False
        key = str(row.get("Key") or "")
        status = str(row.get("Status") or "").casefold()
        if key not in {"lifecycle_status", "rohs_status", "reach_status"} and status in {"different", "conflicting"}:
            return False
        agreement |= key in values and status in {"match", "listing agreement"}
    return agreement


def passive_simulation_match(original: dict, offers: list[dict], *, provisional: bool = False) -> bool:
    """Conservative catalog-only fit for simulation, never engineering approval."""
    from src.datasheet_comparison import infer_component_family
    from src.parametric_compare import parse_numeric_with_unit
    from fractions import Fraction

    fields = {
        "Capacitor": ("capacitance", "rated_voltage", "dielectric", "package"),
        "Resistor": ("resistance", "tolerance", "power_rating", "package"),
        "Inductor": ("inductance", "rated_current", "package"),
    }
    def enriched(row):
        description = str(row.get("description") or "")
        patterns = {
            "capacitance": r"\b\d+(?:\.\d+)?\s*[uµμnpm]F\b",
            "rated_voltage": r"\b\d+(?:\.\d+)?\s*V\b",
            "dielectric": r"\b(?:X[5678][RSLTUV]|C0G|NP0|Y5V|Z5U)\b",
            "package": r"\b(?:0201|0402|0603|0805|1206|1210|1812|2220)\b",
            "resistance": r"\b\d+(?:\.\d+)?\s*[kM]?\s*(?:ohms?|Ω)\b",
            "tolerance": r"±?\d+(?:\.\d+)?\s*%",
            "power_rating": r"\b\d+(?:/\d+|\.\d+)?\s*[m]?W\b",
            "inductance": r"\b\d+(?:\.\d+)?\s*[uµμnm]H\b",
            "rated_current": r"\b\d+(?:\.\d+)?\s*[munµμ]?A\b",
        }
        inferred = {key: match.group() for key, pattern in patterns.items()
                    if (match := re.search(pattern, description, re.IGNORECASE))}
        return {**inferred, **{key: value for key, value in row.items() if value not in (None, "")}}

    original = enriched(original)
    family = infer_component_family(original)
    if family not in fields:
        return False
    def equal(key, a, b):
        if not a or not b:
            return False
        if key == "package":
            def code(value):
                match = re.match(r"^(0201|0402|0603|0805|1206|1210|1812|2220)(?:\b|$)", str(value).strip())
                return match.group(1) if match else ""
            left, right = code(a), code(b)
            return bool(left and left == right)
        if key == "dielectric":
            return str(a).strip().casefold() == str(b).strip().casefold()
        if key == "tolerance":
            try:
                return "%" in str(a) and "%" in str(b) and float(re.search(r"\d+(?:\.\d+)?", str(a)).group()) == float(re.search(r"\d+(?:\.\d+)?", str(b)).group())
            except (AttributeError, ValueError):
                return False
        if key == "power_rating":
            def watts(value):
                match = re.fullmatch(r"\s*(\d+(?:\.\d+)?(?:/\d+)?)\s*(m?)W\s*", str(value), re.I)
                if not match:
                    return None
                try:
                    return float(Fraction(match.group(1))) * (0.001 if match.group(2) else 1)
                except (ValueError, ZeroDivisionError):
                    return None
            av, bv = watts(a), watts(b)
            return av is not None and bv is not None and math.isclose(av, bv, rel_tol=1e-9)
        av, au = parse_numeric_with_unit(a)
        bv, bu = parse_numeric_with_unit(b)
        return (av is not None and bv is not None and bool(au) and au == bu
                and math.isclose(av, bv, rel_tol=1e-9, abs_tol=0))

    complete_match = False
    for offer in offers:
        candidate = enriched(offer)
        if infer_component_family(candidate) != family:
            return False
        for key in fields[family]:
            if candidate.get(key) and original.get(key) and not equal(key, original[key], candidate[key]):
                return False
        # A missing package or rating is explicitly left for engineering
        # review. Any known conflicting value above still rejects the candidate.
        required_keys = ({"Capacitor": ("capacitance",),
                          "Resistor": ("resistance",),
                          "Inductor": ("inductance",)}[family] if provisional else fields[family])
        complete_match |= all(equal(key, original.get(key), candidate.get(key)) for key in required_keys)
    return complete_match



def _current_discovery_offer(candidate: dict, mpn: str, maker: str) -> dict | None:
    """Reuse only recent, identity-scoped supplier catalog observations."""
    offer = candidate.get("discovery_supplier_evidence")
    if not isinstance(offer, dict) or not supplier_family(offer.get("source")):
        return None
    if str(offer.get("retrieval_status") or offer.get("provider_status") or "").casefold() not in {"ok", "available"}:
        return None
    if (normalize_part_number(str(offer.get("manufacturer_part_number") or "")) != normalize_part_number(mpn)
            or not manufacturers_match(maker, str(offer.get("manufacturer") or ""), mpn=mpn)):
        return None
    try:
        observed = datetime.fromisoformat(str(offer.get("retrieved_at") or "").replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - observed).total_seconds()
        if not 0 <= age <= SNAPSHOT_MAX_AGE_SECONDS:
            return None
    except (ValueError, TypeError):
        return None
    return {**offer, "provider_status": "ok"}

def hydrate_candidates(candidates: list[dict[str, Any]], lookup: Callable, required: int,
                       original_mpn: str = "", original_data: dict | None = None, limit: int = HYDRATION_LIMIT,
                       discovery_only: bool = False) -> tuple[list[dict], list[dict]]:
    """Refresh up to two candidate identities; stock alone never establishes fit."""
    def score(candidate):
        try:
            value = float(candidate.get("recommendation_score") or 0)
            return value if math.isfinite(value) else 0
        except (TypeError, ValueError, OverflowError):
            return 0

    def sufficient_stock(candidate):
        try:
            return float(candidate.get("stock") or 0) >= max(1, required)
        except (TypeError, ValueError, OverflowError):
            return False

    ranked = sorted((dict(c) for c in candidates if isinstance(c, dict)),
                    key=lambda c: (not sufficient_stock(c), not bool(c.get("drop_in_verified")),
                                   not bool(c.get("source_identity_verified")),
                                   -score(c)))
    diagnostics: list[dict] = []
    checked = 0
    for candidate in ranked:
        mpn = str(candidate.get("mpn") or "").strip()
        maker = str(candidate.get("manufacturer") or "").strip()
        if not mpn or not maker:
            candidate["stock_verified"] = False
            diagnostics.append({"mpn": mpn, "reason": "identity_unverified"})
            continue
        if checked >= min(3, max(0, limit)):
            candidate["stock_verified"] = False
            diagnostics.append({"mpn": mpn, "reason": "hydration_limit"})
            continue
        checked += 1
        try:
            lookup_error = ""
            exact, rows = {}, []
            if not discovery_only:
                try:
                    with supplier_time_budget(SUPPLIER_BUDGET_SECONDS):
                        exact = lookup({"mpn": mpn, "manufacturer": maker}, force_refresh=False, supplier_retry_limit=0)
                    rows = exact.get("all_supplier_results") or []
                except Exception as exc:
                    lookup_error = "api_timeout" if isinstance(exc, TimeoutError) else "hydration_failed"
            discovery_offer = _current_discovery_offer(candidate, mpn, maker)
            # Discovery and exact lookup may observe different fields. Keep both
            # identity-matched observations for conflict detection, counting
            # each supplier's stock only once below.
            if discovery_offer:
                rows = [*rows, discovery_offer]
            diag = supplier_stock_diagnostics(mpn, maker, rows, str(exact.get("retrieved_at") or ""))
            stocks = {}
            matched = []
            for offer in rows:
                if not isinstance(offer, dict):
                    continue
                supplier = supplier_family(offer.get("source") or offer.get("supplier"))
                if (not supplier or str(offer.get("provider_status") or "").casefold() not in {"ok", "available"}
                    or normalize_part_number(str(offer.get("manufacturer_part_number") or offer.get("mpn") or "")) != normalize_part_number(mpn)
                    or not manufacturers_match(maker, str(offer.get("manufacturer") or ""), mpn=mpn)):
                    continue
                matched.append(offer)
                try:
                    stock = int(float(offer["stock_total"]))
                    if stock >= 0:
                        # Exact lookup rows precede the older discovery snapshot.
                        # Never count a second listing for the same distributor.
                        stocks.setdefault(supplier, stock)
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
            # Aggregate only the same identity-validated authorized listings.
            # An unrelated listing must never supply lifecycle or compliance.
            from integrations.supplier_aggregator import _aggregate_compliance_evidence, _resolve_lifecycle
            compliance = _aggregate_compliance_evidence(matched)
            lifecycle, lifecycle_evidence, lifecycle_conflict = _resolve_lifecycle(matched)
            rohs = compliance.get("rohs") or {}
            leads = []
            priced = []
            stock_dates = []
            lead_stock_by_supplier = {}
            for offer in matched:
                try:
                    has_stock = float(offer.get("stock_total") or 0) > 0
                except (TypeError, ValueError, OverflowError):
                    has_stock = False
                if has_stock and offer.get("retrieved_at"):
                    stock_dates.append(str(offer["retrieved_at"]))
                try:
                    lead = float(offer["lead_time_weeks"])
                    if has_stock and math.isfinite(lead) and lead >= 0:
                        leads.append(lead)
                        supplier = supplier_family(offer.get("source") or offer.get("supplier"))
                        lead_stock_by_supplier[supplier] = max(
                            lead_stock_by_supplier.get(supplier, 0),
                            min(stocks.get(supplier, 0), int(float(offer.get("stock_total") or 0)))
                        )
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
                try:
                    price = float(offer["unit_price"])
                    if math.isfinite(price) and price > 0:
                        priced.append((price, offer))
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
            currencies = {str(offer.get("unit_price_currency") or offer.get("currency") or "").upper() for _, offer in priced}
            best_price, price_offer = min(priced, key=lambda item: item[0]) if priced and len(currencies) == 1 and "" not in currencies else (None, {})
            identity_verified = bool(matched)
            document_fit = simulation_fit_evidence(candidate, matched, original_mpn)
            catalog_fit = bool(original_data and original_mpn and sum(stocks.values()) >= max(1, required)
                               and passive_simulation_match(original_data, matched, provisional=True))
            listing_fit = catalog_simulation_fit(candidate, matched, original_mpn)
            provisional_fit = provisional_category_value_match(candidate, matched, original_mpn)
            simulation_fit = document_fit or catalog_fit or listing_fit or provisional_fit
            candidate.update({"source_identity_verified": identity_verified,
                              "simulation_fit_verified": simulation_fit,
                              "simulation_fit_basis": "datasheet_package" if document_fit else
                                  "category_package_value_match" if catalog_fit else
                                  "category_listing_agreement" if listing_fit or provisional_fit else "",
                              "stock": sum(stocks.values()) if stocks else None,
                              "stock_verified": bool(stocks),
                              "supplier_diagnostics": diag,
                              "retrieved_at": min(stock_dates) if stock_dates else exact.get("retrieved_at") or "",
                              "lead_time_weeks": max(leads) if leads and sum(lead_stock_by_supplier.values()) >= max(1, required) else None,
                              "lifecycle_evidence": lifecycle_evidence,
                              "qualification_lookup_error": lookup_error,
                              "unit_price": best_price,
                              "currency": price_offer.get("unit_price_currency") or price_offer.get("currency") or "USD",
                              "lifecycle_status": lifecycle,
                              "lifecycle_conflict": lifecycle_conflict,
                              "compliance_evidence": compliance,
                              "rohs_status": rohs.get("reported_value") or "",
                              "rohs_evidence_class": rohs.get("evidence_class") or ""})
            reason = ("identity_unverified" if not identity_verified else
                      "stock_verified" if stocks and sum(stocks.values()) >= required else
                      "insufficient_stock" if stocks else "stock_unverified")
            if lookup_error and not matched:
                reason = lookup_error
            if not (lookup_error and not matched) and not candidate.get("drop_in_verified") and not simulation_fit:
                reason += "; qualification_required"
            elif simulation_fit and not candidate.get("drop_in_verified"):
                reason += "; provisional_fit_review_required"
        except Exception as exc:  # preserve other candidates and their evidence
            candidate["stock_verified"] = False
            candidate["stock"] = None
            reason = "api_timeout" if isinstance(exc, TimeoutError) else "hydration_failed"
        diagnostics.append({"mpn": mpn, "reason": reason})
    return ranked, diagnostics
