"""Shared identity-scoped supply evidence for the procurement workbench."""
from typing import Any


def apply_live_supply_evidence(raw_parts: list[dict[str, Any]], live: Any) -> None:
    # Explicit supply refreshes are shared with the buying workbench. Only
    # replace a supplier's snapshot with a newer, identity-matched observation.
    if isinstance(live, dict):
        from src.normalizer import normalize_part_number
        import re

        def evidence_key(mpn: Any, maker: Any) -> str:
            identity = re.sub(r"[^a-z0-9]", "", normalize_part_number(str(mpn or "")).casefold())
            return f"{identity}::{str(maker or '').strip().casefold()}"

        for part in raw_parts:
            key = evidence_key(part.get("mpn") or part.get("MPN") or part.get("Part Number"),
                               part.get("manufacturer") or part.get("Manufacturer"))
            observation = live.get(key)
            if not isinstance(observation, dict) or not observation.get("stock_verified"):
                continue
            refreshed = []
            for offer in observation.get("offers") or []:
                if not isinstance(offer, dict) or not offer.get("stock_verified"):
                    continue
                if evidence_key(offer.get("offered_mpn"), observation.get("manufacturer")) != key:
                    continue
                refreshed.append({**offer, "distributor": offer.get("supplier"),
                                  "price_verified": bool(offer.get("unit_price")),
                                  "lead_time_verified": offer.get("lead_time_weeks") is not None})
            if not refreshed:
                continue
            def supplier_name(offer: dict[str, Any]) -> str:
                return str(offer.get("supplier") or offer.get("distributor") or offer.get("source") or "").strip().casefold()
            refreshed_sources = {supplier_name(o) for o in refreshed}
            previous = part.get("supplier_offers") or part.get("Supplier Offers") or []
            part["supplier_offers"] = [o for o in previous if isinstance(o, dict) and supplier_name(o) not in refreshed_sources] + refreshed
            part["supplier_data_verified"] = True
            part["evidence_source"] = "live-authorized-supplier"
            part["evidence_class"] = "live-authorized-supplier"
            part["manufacturer_part_number"] = str(part.get("mpn") or part.get("MPN") or part.get("Part Number") or "")
            if observation.get("lifecycle_status"):
                part["lifecycle_status"] = observation["lifecycle_status"]
            if observation.get("lifecycle_conflict"):
                part["lifecycle_conflict"] = True

