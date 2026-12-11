"""Manufacturer identity matching and multi-brand MPN disambiguation.

Any MPN can be offered by more than one manufacturer. When the caller names a
manufacturer, Cadivor must honor that choice. When multiple brands are known or
observed for the same MPN, require an explicit manufacturer selection and show
official product evidence when available — never silently substitute a brand or
stamp an unverified identity as verified.
"""
from __future__ import annotations

from typing import Any

# Canonical brand → aliases (casefolded).
_MANUFACTURER_ALIASES: dict[str, set[str]] = {
    "texas instruments": {
        "texas instruments",
        "ti",
        "texas instruments incorporated",
        "texas instruments inc",
        "texas instruments, inc.",
    },
    "onsemi": {
        "onsemi",
        "on semiconductor",
        "on semi",
        "on semiconductor corporation",
        "semiconductor components industries, llc",
    },
    "stmicroelectronics": {"stmicroelectronics", "st microelectronics", "st"},
    "analog devices": {"analog devices", "adi", "analog devices inc"},
    "alpha & omega semiconductor": {
        "alpha & omega semiconductor",
        "alpha & omega semiconductor inc",
        "alpha & omega semiconductor incorporated",
        "alpha & omega semi",
        "alpha and omega semiconductor",
        "alpha and omega semi",
    },
    "microchip": {"microchip", "microchip technology", "microchip technology inc"},
    "nxp": {"nxp", "nxp semiconductors", "nxp semicon"},
    "infineon": {"infineon", "infineon technologies"},
    # Historical AMD flash brands are not Infineon aliases globally — MPN lineage
    # matching (legacy_mpn_routes) covers AM29-style successor identity per part.
    "advanced micro devices": {
        "advanced micro devices",
        "amd",
        "advanced micro devices, inc.",
        "advanced micro devices inc",
        "advanced micro devices incorporated",
    },
    "spansion": {"spansion", "spansion llc", "spansion inc"},
    "cypress": {
        "cypress",
        "cypress semiconductor",
        "cypress semiconductor corporation",
    },
    "vishay": {"vishay", "vishay intertechnology"},
    "diodes incorporated": {"diodes incorporated", "diodes inc", "diodes"},
    "murata": {"murata", "murata manufacturing", "murata manufacturing co"},
    "yageo": {"yageo", "yageo corporation"},
    "tdk": {"tdk", "tdk corporation"},
    # Distributor catalogs label legacy FCI parts as either Amphenol ICC (FCI)
    # or Amphenol FCI. Keep the broader "Amphenol" label unaliased because it
    # is not specific enough to establish the same manufacturer identity.
    "amphenol icc": {
        "amphenol icc",
        "amphenol icc (fci)",
        "amphenol fci",
    },
    "bourns": {"bourns", "bourns inc"},
    "ohmite": {"ohmite", "ohmite manufacturing"},
    # Keep Omron Components distinct from the wider Omron Corporation. The
    # ARATAS succession below is accepted only for its known exact MPN.
    "aratas": {"aratas", "aratas components"},
    "omron components": {"omron components", "omron components division"},
}

# A catalog may identify Omron's former Components business as ARATAS. Scope
# that lineage to the exact legacy Omron switch part so it cannot make unrelated
# ARATAS products appear to be made by Omron Corporation.
_MPN_SCOPED_MANUFACTURER_FAMILIES: dict[str, frozenset[str]] = {
    "B3F1000": frozenset({"omron", "omron components", "aratas"}),
}

# Optional seed evidence for exact MPNs known to have official product pages
# under multiple brands. Lookups remain generic: any MPN can register choices,
# and live supplier hits can also force disambiguation.
_DEFAULT_MULTI_BRAND_EVIDENCE: dict[str, list[dict[str, str]]] = {
    "LM358N": [
        {
            "manufacturer": "Texas Instruments",
            "canonical": "texas instruments",
            "product_url": "https://www.ti.com/product/LM358",
            "note": "Official Texas Instruments LM358 / LM358N family product evidence.",
        },
        {
            "manufacturer": "onsemi",
            "canonical": "onsemi",
            "product_url": "https://www.onsemi.com/products/amplifiers-comparators/operational-amplifiers-op-amps/lm358",
            "note": "Official onsemi LM358N product evidence.",
        },
    ],
}
_MULTI_BRAND_EVIDENCE: dict[str, list[dict[str, str]]] = {
    key: [dict(row) for row in rows]
    for key, rows in _DEFAULT_MULTI_BRAND_EVIDENCE.items()
}


def _fold(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().split())


_LEGAL_ENTITY_SUFFIXES = {
    "ag", "bv", "co", "company", "corp", "corporation", "gmbh", "inc",
    "incorporated", "limited", "llc", "ltd", "nv", "plc", "sa", "sarl",
    "srl",
}


def _strip_legal_suffixes(value: object) -> str:
    """Drop trailing legal-form words while preserving the manufacturer name."""
    tokens = [token.strip(".,;:") for token in _fold(value).replace(",", " ").split()]
    while tokens and tokens[-1] in _LEGAL_ENTITY_SUFFIXES:
        tokens.pop()
    return " ".join(token for token in tokens if token)


def _mpn_key(mpn: object) -> str:
    try:
        from src.normalizer import normalize_part_number

        return normalize_part_number(str(mpn or "").strip())
    except Exception:  # noqa: BLE001
        return "".join(character for character in str(mpn or "").upper() if character.isalnum())


def manufacturer_canonical(value: object) -> str:
    """Return a canonical manufacturer key, or the folded raw string."""
    folded = _fold(value)
    if not folded:
        return ""
    normalized = _strip_legal_suffixes(folded)
    for canonical, aliases in _MANUFACTURER_ALIASES.items():
        normalized_aliases = {_strip_legal_suffixes(alias) for alias in aliases}
        normalized_aliases.add(_strip_legal_suffixes(canonical))
        if normalized in normalized_aliases:
            return canonical
        # Allow substring containment for longer supplier labels.
        if any(alias in folded for alias in aliases if len(alias) >= 3):
            return canonical
    return normalized or folded


def manufacturers_match(left: object, right: object, *, mpn: object = None) -> bool:
    """True when both labels resolve to the same manufacturer family.

    When ``mpn`` is provided, also match brands that share a trusted
    ``legacy_mpn_routes`` lineage for that exact part (for example AMD → Infineon
    on AM29F010B-70EC). Typed text alone is never proof — callers still require a
    resolved supplier manufacturer (or registered multi-brand evidence) before
    treating identity as verified.
    """
    a = manufacturer_canonical(left)
    b = manufacturer_canonical(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if not mpn:
        return False
    scoped_family = _MPN_SCOPED_MANUFACTURER_FAMILIES.get(_mpn_key(mpn))
    if scoped_family and a in scoped_family and b in scoped_family:
        return True
    try:
        from integrations.legacy_mpn_routes import legacy_mpn_route
    except Exception:  # noqa: BLE001
        return False
    route = legacy_mpn_route(mpn)
    if not route:
        return False
    lineage = {
        manufacturer_canonical(label)
        for label in (route.get("lineage") or ())
        if str(label or "").strip()
    }
    lineage.discard("")
    return a in lineage and b in lineage


def lineage_identity_choices(mpn: object) -> list[dict[str, str]]:
    """Return trusted lineage brands for an MPN when a legacy route exists.

    Notes describe historical brands from the trusted MPN route — not live
    supplier-row evidence. Callers must still confirm against an authorized source.
    """
    try:
        from integrations.legacy_mpn_routes import legacy_mpn_route
    except Exception:  # noqa: BLE001
        return []
    route = legacy_mpn_route(mpn)
    if not route:
        return []
    labels = [str(label).strip() for label in (route.get("lineage") or ()) if str(label or "").strip()]
    return choices_from_manufacturer_labels(
        mpn,
        labels,
        note_source="lineage",
    )


def register_multi_brand_evidence(mpn: object, choices: list[dict[str, str]]) -> None:
    """Register or replace dual-source evidence for an exact MPN (tests + ops)."""
    key = _mpn_key(mpn)
    if not key:
        return
    normalized: list[dict[str, str]] = []
    for row in choices or []:
        if not isinstance(row, dict):
            continue
        manufacturer = str(row.get("manufacturer") or "").strip()
        if not manufacturer:
            continue
        normalized.append(
            {
                "manufacturer": manufacturer,
                "canonical": str(row.get("canonical") or manufacturer_canonical(manufacturer)),
                "product_url": str(row.get("product_url") or "").strip(),
                "note": str(row.get("note") or "").strip()
                or f"Official product evidence for {manufacturer}.",
            }
        )
    if normalized:
        _MULTI_BRAND_EVIDENCE[key] = normalized


def clear_multi_brand_evidence(mpn: object | None = None) -> None:
    """Clear registered dual-source evidence for one MPN, or restore defaults."""
    if mpn is None:
        _MULTI_BRAND_EVIDENCE.clear()
        _MULTI_BRAND_EVIDENCE.update(
            {
                key: [dict(row) for row in rows]
                for key, rows in _DEFAULT_MULTI_BRAND_EVIDENCE.items()
            }
        )
        return
    _MULTI_BRAND_EVIDENCE.pop(_mpn_key(mpn), None)


def multi_brand_choices_for_mpn(mpn: object) -> list[dict[str, str]]:
    """Return known dual-source choices for an exact MPN, if any."""
    key = _mpn_key(mpn)
    return [dict(row) for row in _MULTI_BRAND_EVIDENCE.get(key, [])]


def choices_from_manufacturer_labels(
    mpn: object,
    labels: list[str] | tuple[str, ...] | set[str],
    *,
    product_urls: dict[str, str] | None = None,
    note_source: str = "supplier",
) -> list[dict[str, str]]:
    """Build identity choices from manufacturer labels for any MPN.

    ``note_source`` controls provenance wording:
    - ``supplier`` (default): choice is backed by supplier-row / observed labels
    - ``lineage``: choice comes from the trusted MPN route historical brand chain
    """
    urls = product_urls or {}
    provenance = str(note_source or "supplier").strip().casefold() or "supplier"
    seen: set[str] = set()
    choices: list[dict[str, str]] = []
    mpn_key = _mpn_key(mpn) or "this MPN"
    for label in labels:
        manufacturer = str(label or "").strip()
        if not manufacturer:
            continue
        canonical = manufacturer_canonical(manufacturer)
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        url = str(
            urls.get(canonical)
            or urls.get(manufacturer)
            or urls.get(manufacturer.casefold())
            or ""
        ).strip()
        if provenance == "lineage":
            note = (
                f"{manufacturer} is a historical brand in the trusted MPN lineage "
                f"for {mpn_key}. Confirm against an authorized source before continuing."
            )
        elif url:
            note = f"Official product evidence for {manufacturer}."
        else:
            note = f"Supplier records list {manufacturer} for {mpn_key}."
        choices.append(
            {
                "manufacturer": manufacturer,
                "canonical": canonical,
                "product_url": url,
                "note": note,
                "note_source": "lineage" if provenance == "lineage" else "supplier",
            }
        )
    # Prefer registered product URLs when the same brand is already known.
    # Do not overwrite lineage provenance notes with supplier/registry copy.
    known = {row["canonical"]: row for row in multi_brand_choices_for_mpn(mpn)}
    for choice in choices:
        registered = known.get(choice["canonical"])
        if registered and not choice.get("product_url") and registered.get("product_url"):
            choice["product_url"] = registered["product_url"]
            choice["manufacturer"] = registered.get("manufacturer") or choice["manufacturer"]
            if provenance != "lineage":
                choice["note"] = registered.get("note") or choice["note"]
    return choices


def distinct_manufacturer_labels(
    hits: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    fallback: object = "",
) -> list[str]:
    """Collect distinct manufacturer labels from supplier hit rows."""
    labels: list[str] = []
    seen: set[str] = set()
    for row in hits or []:
        if not isinstance(row, dict):
            continue
        manufacturer_field = row.get("Manufacturer")
        if isinstance(manufacturer_field, dict):
            label = str(manufacturer_field.get("Name") or "").strip()
        else:
            label = str(
                row.get("manufacturer") or manufacturer_field or ""
            ).strip()
        if not label:
            continue
        canonical = manufacturer_canonical(label)
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        labels.append(label)
    fallback_label = str(fallback or "").strip()
    if fallback_label:
        canonical = manufacturer_canonical(fallback_label)
        if canonical and canonical not in seen:
            labels.append(fallback_label)
    return labels


def select_manufacturer_choice(
    mpn: object,
    requested_manufacturer: object,
    *,
    choices: list[dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """Return the matching dual-source choice, or None when not selected."""
    requested = manufacturer_canonical(requested_manufacturer)
    if not requested:
        return None
    options = choices if choices is not None else multi_brand_choices_for_mpn(mpn)
    for choice in options:
        if manufacturers_match(requested, choice.get("manufacturer")):
            return choice
    return None


def identity_ambiguity_payload(
    *,
    mpn: str,
    requested_manufacturer: str = "",
    resolved_manufacturer: str = "",
    choices: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build a fail-closed identity ambiguity response for Find Replacement."""
    options = choices if choices is not None else multi_brand_choices_for_mpn(mpn)
    if not options and resolved_manufacturer:
        options = choices_from_manufacturer_labels(
            mpn,
            [resolved_manufacturer]
            + (
                [requested_manufacturer]
                if requested_manufacturer
                and not manufacturers_match(
                    requested_manufacturer, resolved_manufacturer, mpn=mpn
                )
                else []
            ),
        )
    if not options:
        options = lineage_identity_choices(mpn)
    detail = (
        f"More than one manufacturer identity is listed for {mpn}. "
        "Select the intended identity to continue. Official product links are shown when available; "
        "Cadivor will not silently substitute another brand."
    )
    if requested_manufacturer and resolved_manufacturer and not manufacturers_match(
        requested_manufacturer, resolved_manufacturer, mpn=mpn
    ):
        detail = (
            f"You selected {requested_manufacturer}, but the first supplier hit for {mpn} "
            f"resolved to {resolved_manufacturer}. Choose the intended manufacturer identity "
            "before reviewing replacements."
        )
    elif requested_manufacturer and not resolved_manufacturer:
        detail = (
            f"Could not verify manufacturer identity for {mpn} as {requested_manufacturer}. "
            "No supplier record confirmed that brand for this exact part number. "
            "Replacement search stays paused — typed manufacturer text alone is not identity proof."
        )
        if options:
            detail += (
                " Historical brands from the trusted MPN lineage are shown when a route exists; "
                "confirm against an authorized source before continuing."
            )
    return {
        "ok": True,
        "status": "identity_ambiguous",
        "outcome": "identity_ambiguous",
        "search_outcome": "identity_ambiguous",
        "identity_status": "ambiguous",
        "requested_mpn": mpn,
        "requested_manufacturer": requested_manufacturer,
        "resolved_manufacturer": resolved_manufacturer,
        "identity_choices": options,
        "gap": detail,
        "detail": detail,
        "candidates": [],
        "unclassified_leads": [],
        "unfiltered_leads": [],
        "original": {
            "mpn": mpn,
            "manufacturer_part_number": mpn,
            # Never stamp an unverified or mismatched selection as identity.
            "manufacturer": "",
            "identity_verified": False,
            "identity_status": "ambiguous",
            "requested_manufacturer": requested_manufacturer,
            "resolved_manufacturer": resolved_manufacturer,
        },
        "discovery": {
            "providers": {},
            "message": "Replacement search paused until manufacturer identity is confirmed.",
        },
    }
