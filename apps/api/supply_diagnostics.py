"""Identity-scoped supplier diagnostics for explicit supply refreshes."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from apps.api.manufacturer_identity import manufacturers_match
from src.normalizer import normalize_part_number


def supplier_family(value: Any) -> str:
    key = re.sub(r"[^a-z0-9]", "", str(value or "").casefold())
    for name, aliases in (
        ("DigiKey", ("digikey",)), ("Mouser", ("mouser",)),
        ("Newark", ("newark", "element14", "farnell")),
    ):
        if any(alias in key for alias in aliases):
            return name
    return ""


def supplier_stock_diagnostics(mpn: str, manufacturer: str, results: Any, retrieved_at: str = "") -> list[dict[str, Any]]:
    """Describe observed failures without converting missing evidence into zero stock."""
    timestamp = retrieved_at or datetime.now(timezone.utc).isoformat()
    observations: dict[str, list[dict[str, Any]]] = {name: [] for name in ("DigiKey", "Mouser", "Newark")}
    for result in results if isinstance(results, list) else []:
        if not isinstance(result, dict):
            continue
        supplier = supplier_family(result.get("source") or result.get("supplier") or result.get("distributor"))
        if not supplier:
            continue
        status = str(result.get("provider_status") or "").strip().casefold()
        detail = str(result.get("error") or result.get("error_message") or result.get("message") or "").casefold()
        returned = str(result.get("manufacturer_part_number") or result.get("mpn") or result.get("part_number") or "")
        maker = str(result.get("manufacturer") or "").strip()
        if "429" in status + detail or "rate limit" in status + detail:
            reason = "rate_limited"
        elif "timeout" in status + detail or "timed out" in status + detail:
            reason = "api_timeout"
        elif status not in {"available", "ok"}:
            reason = "no_exact_mpn_match" if any(term in status for term in ("not_found", "not found", "no_match", "no match")) else "provider_error"
        elif not returned or normalize_part_number(returned) != normalize_part_number(mpn):
            reason = "no_exact_mpn_match"
        elif manufacturer and (not maker or not manufacturers_match(manufacturer, maker, mpn=mpn)):
            reason = "manufacturer_unconfirmed" if not maker else "manufacturer_mismatch"
        else:
            try:
                stock = float(result["stock_total"])
                reason = "verified_stock" if 0 <= stock < float("inf") else "null_stock_field"
            except (KeyError, TypeError, ValueError, OverflowError):
                reason = "null_stock_field"
        observations[supplier].append({
            "supplier": supplier, "reason": reason,
            "retrieved_at": str(result.get("retrieved_at") or timestamp),
            "provider_status": status or "not_reported",
            "returned_mpn": returned, "returned_manufacturer": maker,
        })
    return [
        next((row for row in rows if row["reason"] == "verified_stock"), rows[0]) if rows else
        {"supplier": name, "reason": "no_provider_result", "retrieved_at": timestamp,
         "provider_status": "not_reported", "returned_mpn": "", "returned_manufacturer": ""}
        for name, rows in observations.items()
    ]
