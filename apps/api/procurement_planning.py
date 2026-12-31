"""Default catalog buying plans for the persisted Procurement workspace view.

The browser retains its full planner for custom quantities, quotes and EDRs.
These plans apply only to the original catalog at one build.
"""
from __future__ import annotations

import math
import re


def _number(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _text(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value or "").strip()


def _key(value):
    return _text(value).lower()


def _options(part):
    """Mirror the catalog offer grouping and one-build price selection in the UI."""
    mpn, maker = _text(part.get("mpn") or part.get("MPN")), _text(part.get("manufacturer"))
    quantity = _number(part.get("quantity") if part.get("quantity") is not None else part.get("quantity_per_parent"))
    required = math.ceil(quantity) if quantity is not None and quantity > 0 else None
    groups = {}
    for offer in part.get("supplier_offers") or []:
        if not isinstance(offer, dict):
            continue
        key = tuple(_key(v) for v in (
            offer.get("supplier") or offer.get("distributor") or offer.get("source"),
            offer.get("offered_mpn") or offer.get("mpn") or offer.get("part_number") or mpn,
            offer.get("offered_manufacturer") or offer.get("manufacturer") or maker,
            offer.get("currency"), offer.get("product_url"), offer.get("retrieved_at"),
            offer.get("stock"), offer.get("region"), offer.get("quote_reference"),
        ))
        groups.setdefault(key, []).append(offer)
    result = []
    for group in groups.values():
        offer = group[0]
        supplier = _text(offer.get("supplier") or offer.get("distributor") or offer.get("source"))
        offered = _text(offer.get("offered_mpn") or offer.get("mpn") or offer.get("part_number") or mpn)
        offered_maker = _text(offer.get("offered_manufacturer") or offer.get("manufacturer") or maker)
        if not supplier or not mpn or not maker or _key(offered) != _key(mpn) or _key(offered_maker) != _key(maker):
            continue
        minimum, pack = _number(offer.get("minimum_order_quantity")), _number(offer.get("pack_quantity"))
        purchase = max(1, required, minimum or 1) if required is not None else None
        if purchase is not None and pack is not None and pack > 0:
            purchase = math.ceil(purchase / pack) * pack
        breaks = {}
        for item in group:
            tiers = item.get("price_breaks") or []
            valid = {}
            if isinstance(tiers, list):
                for tier in tiers:
                    if isinstance(tier, dict):
                        q, price = _number(tier.get("quantity")), _number(tier.get("unit_price"))
                        if q is not None and q > 0 and price is not None and price > 0:
                            valid[q] = price
            if not valid:
                q, price = _number(item.get("price_break_quantity")), _number(item.get("unit_price"))
                if q is not None and q > 0 and price is not None and price > 0:
                    valid[q] = price
            breaks.update(valid)
        tier = max((q for q in breaks if purchase is not None and q <= purchase), default=None)
        price = breaks[tier] if tier is not None else (_number(offer.get("unit_price")) if not breaks else None)
        currency = _text(offer.get("currency")).upper()
        if price is None or price <= 0 or not currency:
            continue
        evidence = _key(offer.get("evidence_class")) or _key(part.get("evidence_class"))
        live = evidence.startswith("live-")
        stock, lead = _number(offer.get("stock")), _number(offer.get("lead_time_weeks"))
        result.append({
            "supplier": supplier, "currency": currency,
            "extendedPrice": price * purchase if purchase is not None else None,
            "purchaseQuantity": purchase or 0, "stock": stock,
            "stockVerified": offer.get("stock_verified") is True or (offer.get("stock_verified") is not False and live and stock is not None),
            "leadTimeWeeks": lead,
            "leadTimeVerified": offer.get("lead_time_verified") is True or (live and lead is not None),
            "verified": offer.get("price_verified") is True or offer.get("is_current") is True or live,
            "sourceUrl": _text(offer.get("product_url")),
            "quoteReference": _text(offer.get("quote_reference")),
        })
    return result


def _usable(option):
    return (option["verified"] and option["stockVerified"] and option["stock"] is not None
            and option["stock"] >= option["purchaseQuantity"] > 0 and option["extendedPrice"] is not None
            and option["extendedPrice"] > 0 and bool(option["currency"]))


def catalog_default_plans(parts):
    """Return selected offer signatures, or None for an ambiguous set of line keys."""
    keys = [(_key(p.get("mpn") or p.get("MPN")), _key(p.get("manufacturer"))) for p in parts]
    if len(set(keys)) != len(keys):
        return None
    options = [_options(p) for p in parts]
    # Browser locale ordering can differ for punctuation and non-ASCII names.
    # Leave those cases to the interactive planner.
    if any(not re.fullmatch(r"[a-z0-9]+", _key(o["supplier"]))
           or not re.fullmatch(r"[A-Z]{3}", o["currency"]) for row in options for o in row):
        return None
    eligible = [not re.search(r"obsolete|eol|end.of.life|nrnd|not recommended",
                              _text(p.get("lifecycle") or p.get("lifecycle_status")), re.I)
                and not p.get("lifecycle_conflict") for p in parts]
    candidates = [[(i, o) for i, o in enumerate(opts) if eligible[n] and _usable(o)]
                  for n, opts in enumerate(options)]
    counts = {}
    for row in candidates:
        for currency in {o["currency"] for _, o in row}:
            counts[currency] = counts.get(currency, 0) + 1
    currency = min(counts, key=lambda c: (-counts[c], c)) if counts else None

    def cost(option):
        c = option["currency"]
        lead = option["leadTimeWeeks"] if option["leadTimeVerified"] and option["leadTimeWeeks"] is not None else math.inf
        return (c != currency, c, option["extendedPrice"], lead, _key(option["supplier"]))

    plans = {}
    for strategy in ("low-cost", "fastest", "resilient"):
        assigned, selections = {}, []
        for row in candidates:
            def rank(item):
                o = item[1]
                lead = o["leadTimeWeeks"] if o["leadTimeVerified"] and o["leadTimeWeeks"] is not None else math.inf
                prefix = (lead,) if strategy == "fastest" else (assigned.get(_key(o["supplier"]), 0),) if strategy == "resilient" else ()
                return prefix + cost(o)
            chosen = min(row, key=rank) if row else None
            if chosen is None:
                selections.append(None)
                continue
            index, offer = chosen
            supplier = _key(offer["supplier"])
            assigned[supplier] = assigned.get(supplier, 0) + 1
            selections.append({"index": index, **{k: offer[k] for k in (
                "supplier", "currency", "extendedPrice", "purchaseQuantity", "sourceUrl", "quoteReference")}})
        plans[strategy] = selections
    return plans
