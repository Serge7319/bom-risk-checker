"""Bounded mitigation hydration and diagnostics for supply-risk refreshes."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Callable

from apps.api.supply_diagnostics import supplier_stock_diagnostics, supplier_family
from apps.api.manufacturer_identity import manufacturers_match
from integrations.supplier_request_manager import supplier_time_budget
from src.normalizer import normalize_part_number

DISCOVERY_LIMIT = 15
HYDRATION_LIMIT = 2
SUPPLIER_BUDGET_SECONDS = 5
SNAPSHOT_MAX_AGE_SECONDS = 900


def snapshot_key(mpn: str, manufacturer: str) -> str:
    import re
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


def hydrate_candidates(candidates: list[dict[str, Any]], lookup: Callable, required: int) -> tuple[list[dict], list[dict]]:
    """Refresh up to two candidate identities; stock alone never establishes fit."""
    def score(candidate):
        try:
            value = float(candidate.get("recommendation_score") or 0)
            return value if math.isfinite(value) else 0
        except (TypeError, ValueError, OverflowError):
            return 0

    ranked = sorted((dict(c) for c in candidates if isinstance(c, dict)),
                    key=lambda c: (not bool(c.get("drop_in_verified")),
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
        if checked >= HYDRATION_LIMIT:
            candidate["stock_verified"] = False
            diagnostics.append({"mpn": mpn, "reason": "hydration_limit"})
            continue
        checked += 1
        try:
            with supplier_time_budget(SUPPLIER_BUDGET_SECONDS):
                exact = lookup({"mpn": mpn, "manufacturer": maker}, force_refresh=True, supplier_retry_limit=0)
            rows = exact.get("all_supplier_results") or []
            diag = supplier_stock_diagnostics(mpn, maker, rows, str(exact.get("retrieved_at") or ""))
            stocks = {}
            identity_verified = False
            for offer in rows:
                if not isinstance(offer, dict):
                    continue
                supplier = supplier_family(offer.get("source") or offer.get("supplier"))
                if (not supplier or str(offer.get("provider_status") or "").casefold() not in {"ok", "available"}
                    or normalize_part_number(str(offer.get("manufacturer_part_number") or offer.get("mpn") or "")) != normalize_part_number(mpn)
                    or not manufacturers_match(maker, str(offer.get("manufacturer") or ""), mpn=mpn)):
                    continue
                identity_verified = True
                try:
                    stock = int(float(offer["stock_total"]))
                    if stock >= 0:
                        stocks[supplier] = max(stocks.get(supplier, 0), stock)
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
            candidate.update({"source_identity_verified": identity_verified,
                              "stock": sum(stocks.values()) if stocks else None,
                              "stock_verified": bool(stocks),
                              "supplier_diagnostics": diag,
                              "retrieved_at": exact.get("retrieved_at") or "",
                              "lead_time_weeks": exact.get("lead_time_weeks"),
                              "unit_price": exact.get("unit_price"),
                              "currency": exact.get("unit_price_currency") or exact.get("currency") or "USD",
                              "lifecycle_status": exact.get("lifecycle_status") or "Unknown",
                              "lifecycle_conflict": bool(exact.get("lifecycle_conflict"))})
            reason = ("identity_unverified" if not identity_verified else
                      "stock_verified" if stocks and sum(stocks.values()) >= required else
                      "insufficient_stock" if stocks else "stock_unverified")
            if not candidate.get("drop_in_verified"):
                reason += "; qualification_required"
        except Exception as exc:  # preserve other candidates and their evidence
            candidate["stock_verified"] = False
            candidate["stock"] = None
            reason = "api_timeout" if isinstance(exc, TimeoutError) else "hydration_failed"
        diagnostics.append({"mpn": mpn, "reason": reason})
    return ranked, diagnostics
