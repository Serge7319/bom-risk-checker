import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Iterator, Optional

from integrations.supplier_request_manager import supplier_http_request
import requests
from urllib.parse import quote

from integrations.pin_count import parse_pin_count_from_text, resolve_pin_count
from integrations.stock_coercion import parse_stock_total
from src.secrets import get_secret
from src.part_images import normalize_supplier_image_url
from src.saved_bom_cost import price_breaks_from_payload, price_number
from src.parsing.electrical_extractors import (
    extract_frequency_mhz,
    extract_slew_rate_v_us,
    extract_voltage_mv,
    extract_current_na,
    extract_current_ma,
)


_DIGIKEY_TOKEN_LOCK = threading.Lock()
_DIGIKEY_CACHED_TOKEN: str | None = None
_DIGIKEY_TOKEN_EXPIRES_AT: float = 0.0
_DIGIKEY_REQUESTED_MANUFACTURER: ContextVar[str] = ContextVar(
    "digikey_requested_manufacturer", default=""
)


@contextmanager
def digikey_requested_manufacturer(manufacturer: str) -> Iterator[None]:
    """Constrain DigiKey exact-product selection to a caller-selected brand."""
    token = _DIGIKEY_REQUESTED_MANUFACTURER.set(str(manufacturer or "").strip())
    try:
        yield
    finally:
        _DIGIKEY_REQUESTED_MANUFACTURER.reset(token)


def get_digikey_access_token() -> str:
    """Return a DigiKey access token, reusing one until shortly before expiry.

    Empty or expired cache refreshes are single-flight: concurrent callers share
    one token endpoint request under ``_DIGIKEY_TOKEN_LOCK``.
    """
    global _DIGIKEY_CACHED_TOKEN, _DIGIKEY_TOKEN_EXPIRES_AT
    with _DIGIKEY_TOKEN_LOCK:
        now = time.monotonic()
        if (
            _DIGIKEY_CACHED_TOKEN
            and _DIGIKEY_TOKEN_EXPIRES_AT > now + 60.0
        ):
            return _DIGIKEY_CACHED_TOKEN

        client_id = get_secret("DIGIKEY_CLIENT_ID", required=True)
        client_secret = get_secret("DIGIKEY_CLIENT_SECRET", required=True)

        url = "https://api.digikey.com/v1/oauth2/token"
        data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        }

        response = supplier_http_request("DigiKey", requests.post, url, data=data, timeout=15)
        response.raise_for_status()
        payload = response.json()
        token = str(payload.get("access_token") or "").strip()
        if not token:
            raise RuntimeError("DigiKey token response did not include an access token.")
        try:
            expires_in = float(payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600.0
        _DIGIKEY_CACHED_TOKEN = token
        _DIGIKEY_TOKEN_EXPIRES_AT = time.monotonic() + max(60.0, expires_in)
        return token


_DIGIKEY_SITE = "US"
_DIGIKEY_CURRENCY = "USD"


def _digikey_headers(client_id: str, access_token: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "X-DIGIKEY-Client-Id": client_id,
        "X-DIGIKEY-Locale-Site": _DIGIKEY_SITE,
        "X-DIGIKEY-Locale-Language": "en",
        "X-DIGIKEY-Locale-Currency": _DIGIKEY_CURRENCY,
    }


def _mpn_key(value: object) -> str:
    """Return a conservative comparison key for manufacturer part numbers."""
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


_DIGIKEY_DISTRIBUTOR_PART_RE = re.compile(r"^\d+-.+?-ND$", re.IGNORECASE)


def is_digikey_distributor_part_number(part_number: str) -> bool:
    """True when the input looks like a DigiKey distributor/order number."""
    text = str(part_number or "").strip()
    return bool(text and _DIGIKEY_DISTRIBUTOR_PART_RE.match(text))


def _digikey_product_number_key(value: object) -> str:
    return str(value or "").strip().casefold()


def _product_matches_digikey_number(product: dict, distributor_number: str) -> bool:
    requested = _digikey_product_number_key(distributor_number)
    if not requested or not isinstance(product, dict):
        return False
    if _digikey_product_number_key(product.get("DigiKeyProductNumber")) == requested:
        return True
    for variation in product.get("ProductVariations") or []:
        if not isinstance(variation, dict):
            continue
        if _digikey_product_number_key(variation.get("DigiKeyProductNumber")) == requested:
            return True
    return False


def resolve_engineering_part_identity(part_number: str) -> dict:
    """Resolve a user-entered part to canonical manufacturer identity."""
    requested = str(part_number or "").strip()
    identity = {
        "requested_part_number": requested,
        "manufacturer_part_number": requested,
        "digikey_part_number": "",
        "order_part_number": "",
    }
    if not requested:
        return identity
    if not is_digikey_distributor_part_number(requested):
        return identity
    supplier_data = search_digikey_by_part_number(requested)
    mpn = str(supplier_data.get("manufacturer_part_number") or "").strip()
    if mpn:
        identity["manufacturer_part_number"] = mpn
    identity["digikey_part_number"] = str(
        supplier_data.get("digikey_part_number") or requested
    ).strip()
    identity["order_part_number"] = requested
    identity["supplier_data"] = supplier_data
    return identity


def _exact_keyword_products(products: list, part_number: str) -> list[dict]:
    """Return every exact manufacturer-MPN hit from a DigiKey keyword response."""
    requested_key = _mpn_key(part_number)
    if not requested_key:
        return []
    matches: list[dict] = []
    for product in products or []:
        if not isinstance(product, dict):
            continue
        if _mpn_key(product.get("ManufacturerProductNumber")) == requested_key:
            matches.append(product)
    return matches


def _product_manufacturer_name(product: dict) -> str:
    manufacturer = product.get("Manufacturer")
    if isinstance(manufacturer, dict):
        return str(manufacturer.get("Name") or manufacturer.get("Value") or "").strip()
    return str(manufacturer or "").strip()


def _best_exact_listing(matches: list[dict], part_number: str) -> dict:
    """Prefer a richer listing only within the same literal MPN and maker.

    Do not merge fields across records or select across manufacturers. If
    lifecycle labels disagree, preserve the original result for review.
    """
    from src.supplier_source_identity import supplier_listing_url_is_valid

    def literal(value):
        return "".join(str(value or "").split()).casefold()

    first = matches[0]
    maker = literal(_product_manufacturer_name(first))
    requested = literal(part_number)
    if not maker or literal(first.get("ManufacturerProductNumber")) != requested:
        return first
    candidates = [
        item for item in matches
        if literal(item.get("ManufacturerProductNumber")) == requested
        and literal(_product_manufacturer_name(item)) == maker
    ]
    statuses = {
        infer_digikey_lifecycle(item).casefold()
        for item in candidates
    } - {"unknown", ""}
    if len(statuses) > 1:
        return first

    def completeness(item):
        return (
            supplier_listing_url_is_valid("DigiKey", item.get("ProductUrl"))
            and infer_digikey_lifecycle(item).casefold() not in {"unknown", ""},
            supplier_listing_url_is_valid("DigiKey", item.get("ProductUrl")),
            infer_digikey_lifecycle(item).casefold() not in {"unknown", ""},
            parse_stock_total(item.get("QuantityAvailable")) is not None,
            (extract_digikey_price(item) or 0) > 0,
        )

    return max(candidates, key=completeness)


def _exact_keyword_product(
    products: list,
    part_number: str,
    *,
    manufacturer: str = "",
    preserve_manufacturer_mismatch: bool = False,
) -> Optional[dict]:
    """Select the exact MPN from a DigiKey keyword response.

    Keyword search is ranked, not an exact-MPN endpoint. Using its first result
    can attach a substitution lookup to a neighboring package, tape/reel
    variant, or unrelated prefix match. Only an exact manufacturer MPN is a
    safe baseline for a replacement recommendation. When manufacturer is
    provided, prefer the matching brand instead of silently picking another.
    """
    matches = _exact_keyword_products(products, part_number)
    if not matches:
        return None
    requested_mfr = str(manufacturer or "").strip()
    if requested_mfr:
        try:
            from apps.api.manufacturer_identity import manufacturers_match
        except Exception:  # noqa: BLE001
            manufacturers_match = None  # type: ignore[assignment]
        preferred: list[dict] = []
        for product in matches:
            product_mfr = _product_manufacturer_name(product)
            if manufacturers_match and manufacturers_match(
                requested_mfr, product_mfr, mpn=part_number
            ):
                preferred.append(product)
            elif (
                not manufacturers_match
                and product_mfr.casefold() == requested_mfr.casefold()
            ):
                preferred.append(product)
        if preferred:
            return _best_exact_listing(preferred, part_number)
        # Exact MPN exists only under other brands. Lookup callers may retain
        # the candidate so the aggregator can report the identity mismatch;
        # it will still withhold the listing's stock, price, and lifecycle data.
        if preserve_manufacturer_mismatch:
            return matches[0]
        # Other callers (for example, substitution discovery) must not use it.
        return None
    return _best_exact_listing(matches, part_number)


def _select_exact_digikey_product(
    products: list,
    part_number: str,
    *,
    manufacturer: str = "",
    preserve_manufacturer_mismatch: bool = False,
) -> Optional[dict]:
    """Select an exact MPN match or a DigiKey distributor/order-number match."""
    requested = str(part_number or "").strip()
    if not requested:
        return None
    if is_digikey_distributor_part_number(requested):
        for product in products or []:
            if isinstance(product, dict) and _product_matches_digikey_number(product, requested):
                return product
        return None
    return _exact_keyword_product(
        products,
        part_number,
        manufacturer=manufacturer,
        preserve_manufacturer_mismatch=preserve_manufacturer_mismatch,
    )


def _search_digikey_exact_product(
    part_number: str,
    *,
    client_id: str,
    access_token: str,
    manufacturer: str = "",
    preserve_manufacturer_mismatch: bool = False,
) -> Optional[dict]:
    """Return the raw exact keyword product so callers retain package variants.

    DigiKey can associate the same manufacturer MPN with multiple purchasing
    package numbers (TR, CT, and DKR).  The substitutions endpoint is keyed by
    a DigiKey product number, so keeping these variants lets us ask every
    authoritative representation instead of silently falling back when the
    first variant does not expose the relationship.
    """
    url = "https://api.digikey.com/products/v4/search/keyword"
    headers = _digikey_headers(client_id, access_token)
    payload = {
        "Keywords": part_number,
        # A keyword search is not guaranteed to put the exact MPN first.
        # Keep this bounded, then explicitly select the exact product below.
        "Limit": 12,
        "Offset": 0,
    }
    response = supplier_http_request("DigiKey", requests.post, url, headers=headers, json=payload, timeout=15)
    response.raise_for_status()
    products = (response.json() or {}).get("Products") or []
    requested_mfr = str(manufacturer or "").strip() or _DIGIKEY_REQUESTED_MANUFACTURER.get()
    return _select_exact_digikey_product(
        products,
        part_number,
        manufacturer=requested_mfr,
        preserve_manufacturer_mismatch=preserve_manufacturer_mismatch,
    )


def _search_digikey_by_part_number(
    part_number: str,
    *,
    client_id: str,
    access_token: str,
    manufacturer: str = "",
    preserve_manufacturer_mismatch: bool = False,
) -> dict:
    requested = str(part_number or "").strip()
    product = _search_digikey_exact_product(
        requested,
        client_id=client_id,
        access_token=access_token,
        manufacturer=manufacturer,
        preserve_manufacturer_mismatch=preserve_manufacturer_mismatch,
    )
    if not product:
        return default_digikey_result(requested)
    normalized = normalize_digikey_product(product)
    normalized["searched_part_number"] = requested
    normalized["retrieved_at"] = _utc_now_iso()
    if is_digikey_distributor_part_number(requested):
        normalized["order_part_number"] = requested
        normalized["digikey_part_number"] = requested
    return normalized


def _variation_mpn(product: dict, variation: Optional[dict] = None) -> str:
    """Return an explicit manufacturer MPN from a variation, else empty string.

    DigiKey ProductVariations often omit ManufacturerProductNumber for true
    packaging SKUs of the parent product, but may also list sibling family
    DigiKey numbers without an MPN. Callers must not treat a missing variation
    MPN as automatically equal to the parent MPN.
    """
    if not isinstance(variation, dict):
        return ""
    for key in ("ManufacturerProductNumber", "ManufacturerPartNumber", "RequestedPartNumber"):
        value = str(variation.get(key) or "").strip()
        if value:
            return value
    return ""


def _variation_belongs_to_requested_mpn(
    product: dict,
    variation: dict,
    *,
    required_mpn: str,
) -> bool:
    """True when a ProductVariation is a packaging SKU of the requested MPN."""
    required_key = _mpn_key(required_mpn) or _mpn_key(
        (product or {}).get("ManufacturerProductNumber")
    )
    if not required_key:
        return False
    explicit_mpn = _variation_mpn(product, variation)
    if explicit_mpn:
        return _mpn_key(explicit_mpn) == required_key
    # No explicit MPN: only keep DigiKey numbers that encode this manufacturer MPN.
    digikey_number = str((variation or {}).get("DigiKeyProductNumber") or "").strip()
    return bool(digikey_number) and required_key in _mpn_key(digikey_number)


def _digikey_product_numbers(product: dict, *, required_mpn: str = "") -> list[str]:
    """Collect distributor product numbers that belong to the requested manufacturer MPN.

    DigiKey sometimes lists sibling family SKUs under ProductVariations. Those
    numbers must not be used as substitutions keys for a different MPN — their
    Direct/Upgrade/Similar lists describe a different original part.
    """
    numbers = []
    if not isinstance(product, dict):
        return numbers
    required_key = _mpn_key(required_mpn) or _mpn_key(product.get("ManufacturerProductNumber"))
    parent_mpn = str(product.get("ManufacturerProductNumber") or "").strip()
    if not required_key or _mpn_key(parent_mpn) == required_key:
        primary = str(product.get("DigiKeyProductNumber") or "").strip()
        if primary:
            numbers.append(primary)
    for variation in product.get("ProductVariations") or []:
        if not isinstance(variation, dict):
            continue
        if required_key and not _variation_belongs_to_requested_mpn(
            product, variation, required_mpn=required_mpn or parent_mpn
        ):
            continue
        value = str(variation.get("DigiKeyProductNumber") or "").strip()
        if value:
            numbers.append(value)
    seen: set[str] = set()
    return [
        value
        for value in numbers
        if not (value.casefold() in seen or seen.add(value.casefold()))
    ]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def search_digikey_by_part_number(
    part_number: str,
    manufacturer: str = "",
    *,
    preserve_manufacturer_mismatch: bool = False,
) -> dict:
    client_id = get_secret("DIGIKEY_CLIENT_ID", required=True)
    requested_mfr = str(manufacturer or "").strip() or _DIGIKEY_REQUESTED_MANUFACTURER.get()
    return _search_digikey_by_part_number(
        part_number,
        client_id=client_id,
        access_token=get_digikey_access_token(),
        manufacturer=requested_mfr,
        preserve_manufacturer_mismatch=preserve_manufacturer_mismatch,
    )


def _as_number(value, default=0):
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def search_digikey_substitutions(part_number: str) -> list[dict]:
    """Return genuine DigiKey substitute relationships for any product family."""
    requested = str(part_number or "").strip()
    if not requested:
        return []
    client_id = get_secret("DIGIKEY_CLIENT_ID", required=True)
    access_token = get_digikey_access_token()
    product = _search_digikey_exact_product(
        requested,
        client_id=client_id,
        access_token=access_token,
        manufacturer=_DIGIKEY_REQUESTED_MANUFACTURER.get(),
    )
    product_numbers = _digikey_product_numbers(product or {}, required_mpn=requested)
    if not product_numbers:
        # Do not call the substitutions endpoint for an unverified keyword
        # match. A catalog search below can still provide clearly-labelled
        # candidates, but it must not look like substitute evidence.
        return []
    results = []
    seen_by_mpn: dict[str, dict] = {}
    retrieved_at = _utc_now_iso()
    from src.alternative_classification import (
        build_supplier_relationship_evidence,
        conservative_substitute_type,
        normalize_substitute_type,
    )

    for product_number in product_numbers:
        response = supplier_http_request("DigiKey", requests.get,
            "https://api.digikey.com/products/v4/search/"
            f"{quote(product_number, safe='')}/substitutions",
            headers=_digikey_headers(client_id, access_token),
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json() or {}
        substitute_rows = payload.get("ProductSubstitutes")
        if substitute_rows is None:
            substitute_rows = payload.get("Substitutions")
        if not isinstance(substitute_rows, list):
            # Never fall back to generic Products lists: those are not substitute
            # relationships and must not inherit Direct/Upgrade/Similar evidence.
            substitute_rows = []
        for item in substitute_rows:
            if not isinstance(item, dict):
                continue
            mpn = str(item.get("ManufacturerProductNumber") or "").strip()
            mpn_key = _mpn_key(mpn)
            if not mpn or mpn_key == _mpn_key(requested):
                continue
            manufacturer = item.get("Manufacturer") or {}
            lifecycle_status = infer_digikey_lifecycle(item)
            substitute_type = normalize_substitute_type(item.get("SubstituteType"))
            digikey_part_number = str(item.get("DigiKeyProductNumber") or "").strip()
            product_url = str(item.get("ProductUrl") or "").strip()
            relationship = build_supplier_relationship_evidence(
                supplier="DigiKey",
                original_mpn=requested,
                candidate_mpn=mpn,
                substitute_type=substitute_type,
                supplier_part_id=digikey_part_number,
                source_url=product_url,
                evidence_type="Distributor-listed substitute",
            )
            existing = seen_by_mpn.get(mpn_key)
            if existing:
                evidence_rows = list(existing.get("supplier_relationship_evidence") or [])
                evidence_rows.append(relationship)
                existing["supplier_relationship_evidence"] = evidence_rows
                existing["substitute_type"] = conservative_substitute_type(
                    [str(row.get("substitute_type") or "") for row in evidence_rows]
                )
                continue

            from integrations.compliance_evidence import build_supplier_compliance_evidence
            maker_name = (str(manufacturer.get("Name") or "") if isinstance(manufacturer, dict)
                          else str(manufacturer))
            row = {
                "source": "DigiKey",
                "evidence_type": "Distributor-listed substitute",
                "substitute_type": substitute_type,
                "original_mpn": requested,
                "manufacturer_part_number": mpn,
                "manufacturer": (
                    str(manufacturer.get("Name") or "")
                    if isinstance(manufacturer, dict)
                    else str(manufacturer)
                ),
                "description": str(item.get("Description") or "").strip(),
                "primary_category": _digikey_category_text(
                    item.get("PrimaryCategory")
                    or item.get("ProductCategory")
                    or item.get("Category")
                ),
                "stock_total": parse_stock_total(item.get("QuantityAvailable")),
                "unit_price": price_number(item.get("UnitPrice")),
                "product_detail_url": product_url,
                "image_url": normalize_supplier_image_url(
                    item.get("PhotoUrl") or item.get("PrimaryPhoto"),
                    provider="DigiKey",
                ),
                "datasheet_url": str(item.get("DatasheetUrl") or "").strip(),
                "digikey_part_number": digikey_part_number,
                "supplier_part_id": digikey_part_number,
                "source_url": product_url,
                "lifecycle_status": lifecycle_status,
                "lead_time_weeks": _digikey_lead_time_weeks(item),
                "compliance_evidence": build_supplier_compliance_evidence(
                    source="DigiKey", product=item, product_url=product_url,
                    manufacturer=maker_name, mpn=mpn, retrieved_at=retrieved_at,
                ),
                "supplier_relationship_evidence": [relationship],
                "retrieval_status": "ok",
                "retrieved_at": retrieved_at,
            }
            seen_by_mpn[mpn_key] = row
            results.append(row)
    return results


def _catalog_family_search_term(part_number: str) -> str:
    """Return one conservative product-family stem for catalog discovery.

    The stem is a search hint only. Results found through it are explicitly
    labeled as family matches and never treated as verified substitutes.
    """
    compact = re.sub(r"[^A-Z0-9]", "", str(part_number or "").upper())
    if compact.startswith(("DHT11", "DHT22", "DHT12")):
        return "DHT"
    patterns = (
        # Common product names such as LM317DCYR, LM7805ACT, and ATMEGA328P.
        r"^([A-Z]{2,}\d{3,})",
        # Multi-segment families such as STM32F103C8T6 -> STM32F103 and
        # MC68HC11E1CFNE2 -> MC68HC11.
        r"^([A-Z]{2,}\d{2,}[A-Z]+\d{2,})",
        # Numeric-leading families such as 74HC595D and 6N137S-TA1.
        r"^(\d{1,2}[A-Z]{1,}\d{2,})",
    )
    for pattern in patterns:
        match = re.match(pattern, compact)
        if match:
            stem = match.group(1)
            if len(stem) >= 5 and stem != compact:
                return stem
    return ""


def _catalog_search_terms(
    part_number: str,
    *,
    include_family_search: bool = True,
) -> list[str]:
    """Return bounded MPN-family searches without treating them as proof.

    Existing ordering-suffix queries remain in place. A single broader model
    family query can be added for discovery and labeled separately below.
    """
    requested = str(part_number or "").strip()
    terms = [requested]
    upper = requested.upper()
    for suffix in ("CT", "TR", "TU", "DKR"):
        if upper.endswith(suffix) and len(requested) > len(suffix) + 6:
            terms.append(requested[: -len(suffix)])
    if include_family_search:
        family_term = _catalog_family_search_term(requested)
        if family_term:
            terms.append(family_term)
    seen: set[str] = set()
    return [
        term
        for term in terms
        if term and not (term.casefold() in seen or seen.add(term.casefold()))
    ]


def search_digikey_catalog_candidates(
    part_number: str,
    *,
    limit: int = 12,
    include_family_search: bool = True,
    additional_search_terms: list[str] | None = None,
) -> list[dict]:
    """Return catalog and targeted parametric discovery leads.

    Supplemental queries are built from the verified source component's recorded
    attributes. Their rows remain catalog leads; the search never promotes them
    to distributor-listed Direct or Upgrade relationships.
    """
    requested = str(part_number or "").strip()
    if not requested:
        return []
    client_id = get_secret("DIGIKEY_CLIENT_ID", required=True)
    access_token = get_digikey_access_token()
    candidates = []
    seen_part_numbers: set[str] = set()
    retrieved_at = _utc_now_iso()
    search_terms = _catalog_search_terms(
        requested,
        include_family_search=include_family_search,
    )
    additional_terms = []
    seen_terms = {term.casefold() for term in search_terms}
    for value in additional_search_terms or []:
        term = re.sub(r"\s+", " ", str(value or "")).strip()
        if term and term.casefold() not in seen_terms:
            additional_terms.append(term)
            seen_terms.add(term.casefold())
    search_terms.extend(additional_terms)
    additional_term_keys = {term.casefold() for term in additional_terms}
    family_key = _mpn_key(_catalog_family_search_term(requested))
    for search_term in search_terms:
        response = supplier_http_request("DigiKey", requests.post,
            "https://api.digikey.com/products/v4/search/keyword",
            headers=_digikey_headers(client_id, access_token),
            json={"Keywords": search_term, "Limit": max(1, min(int(limit), 25)), "Offset": 0},
            timeout=15,
        )
        response.raise_for_status()
        for product in (response.json() or {}).get("Products") or []:
            if not isinstance(product, dict):
                continue
            try:
                normalized = normalize_digikey_product(product)
            except Exception:
                continue
            mpn = str(normalized.get("manufacturer_part_number") or "").strip()
            if (
                not mpn
                or mpn.casefold() == requested.casefold()
                or mpn.casefold() in seen_part_numbers
            ):
                continue
            seen_part_numbers.add(mpn.casefold())
            fields = _digikey_evidence_fields(normalized)
            is_parametric_match = search_term.casefold() in additional_term_keys
            is_family_match = bool(
                include_family_search
                and family_key
                and _mpn_key(search_term) == family_key
            )
            if is_parametric_match:
                evidence_type = "Distributor parametric keyword match"
                discovery_scope = "parametric_search"
            elif is_family_match:
                evidence_type = "Distributor family search match"
                discovery_scope = "family_search"
            else:
                evidence_type = "Distributor catalog match"
                discovery_scope = "catalog_search"
            candidates.append({
                "source": "DigiKey",
                "evidence_type": evidence_type,
                "discovery_scope": discovery_scope,
                "discovery_query": search_term,
                "substitute_type": "Similar",
                "manufacturer_part_number": mpn,
                "manufacturer": normalized.get("manufacturer", ""),
                "description": normalized.get("description", ""),
                "primary_category": normalized.get("primary_category", ""),
                "image_url": normalized.get("image_url", ""),
                "architecture": normalized.get("architecture", ""),
                "stock_total": normalized.get("stock_total"),
                "unit_price": normalized.get("unit_price"),
                "product_detail_url": normalized.get("product_detail_url", ""),
                "datasheet_url": normalized.get("datasheet_url", ""),
                "digikey_part_number": normalized.get("digikey_part_number", ""),
                "lifecycle_status": normalized.get("lifecycle_status", "Unknown"),
                "lead_time_weeks": normalized.get("lead_time_weeks"),
                "compliance_evidence": normalized.get("compliance_evidence") or {},
                "unit_price_currency": normalized.get("unit_price_currency") or "",
                "retrieval_status": "ok",
                "retrieved_at": retrieved_at,
                **fields,
            })
    return candidates


def extract_digikey_parameter(product: dict, target_names: list) -> str:
    """Extract a DigiKey parameter using exact match, then longest safe alias.

    Bare aliases such as ``Type`` must not steal values from ``Mounting Type``.
    """
    parameters = product.get("Parameters", []) or []
    normalized_targets = [str(target or "").strip() for target in target_names if str(target or "").strip()]
    if not normalized_targets:
        return ""

    # 1) Exact ParameterText match (case-insensitive), first matching target order.
    for target in normalized_targets:
        target_key = target.casefold()
        for param in parameters:
            name = str(param.get("ParameterText", "")).strip()
            if name.casefold() == target_key:
                return str(param.get("ValueText", ""))

    # 2) Longest substring alias. Reject ultra-generic tokens unless exact.
    generic = {"type", "function", "series", "family", "technology"}
    best_value = ""
    best_score = 0
    for param in parameters:
        name = str(param.get("ParameterText", "")).strip()
        name_key = name.casefold()
        value = str(param.get("ValueText", ""))
        for target in normalized_targets:
            target_key = target.casefold()
            if target_key in generic:
                continue
            if target_key in name_key and len(target_key) > best_score:
                best_value = value
                best_score = len(target_key)
    return best_value


def extract_pin_count(text: str) -> int:
    """Parse pin count; bare integers allowed for explicit Number of Pins fields."""
    return parse_pin_count_from_text(text, allow_bare_integer=True)


def normalize_digikey_product(product: dict) -> dict:
    manufacturer = product.get("Manufacturer", {})
    manufacturer_name = (
        manufacturer.get("Name", "")
        if isinstance(manufacturer, dict)
        else str(manufacturer)
    )

    stock_total = parse_stock_total(product.get("QuantityAvailable"))

    package = extract_digikey_parameter(
        product,
        ["Package / Case", "Supplier Device Package"],
    )

    mounting_style = extract_digikey_parameter(
        product,
        ["Mounting Type"],
    )

    pin_count_text = extract_digikey_parameter(
        product,
        [
            "Number of Pins",
            "Number of Terminations",
            "Number of Balls",
            "Pin Count",
            "Ball Count",
        ],
    )
    package_text = extract_digikey_parameter(
        product,
        ["Supplier Device Package", "Package / Case"],
    )
    pin_count = resolve_pin_count(
        explicit_count_text=pin_count_text,
        package_text=package_text or package,
    )

    description = (
        product.get("Description", {}).get("ProductDescription", "")
        if isinstance(product.get("Description"), dict)
        else str(product.get("Description", ""))
    )
    primary_category = _digikey_category_text(
        product.get("PrimaryCategory")
        or product.get("ProductCategory")
        or product.get("Category")
    )

    architecture = infer_architecture_from_description(description)
    channel_count = infer_channel_count_from_description(description)

    span_min = extract_digikey_parameter(product, ["Voltage - Supply Span (Min)"])
    span_max = extract_digikey_parameter(product, ["Voltage - Supply Span (Max)"])
    voltage_range = extract_digikey_parameter(
        product,
        ["Voltage - Supply", "Supply Voltage", "Operating Supply Voltage"],
    )
    if span_min and span_max:
        voltage_range = f"{span_min} ~ {span_max}"

    supply_voltage_min, supply_voltage_max = extract_voltage_limits(voltage_range)

    if supply_voltage_min == supply_voltage_max:
        supply_voltage_min = None
        supply_voltage_max = None

    # Prefer Gain Bandwidth Product over a bare "Bandwidth" label so family
    # compare does not pick an unrelated bandwidth parameter.
    bandwidth_text = extract_digikey_parameter(
        product,
        ["Gain Bandwidth Product", "Gain Bandwidth", "GBW"],
    )
    if not bandwidth_text:
        bandwidth_text = extract_digikey_parameter(product, ["Bandwidth"])

    bandwidth_mhz = extract_frequency_mhz(bandwidth_text)
    # Alias only — do not extract GBP a second time as a separate GBW field.
    gbw_mhz = bandwidth_mhz

    slew_rate_text = extract_digikey_parameter(
        product,
        ["Slew Rate"],
    )

    slew_rate_v_us = extract_slew_rate_v_us(slew_rate_text)

    input_offset_text = extract_digikey_parameter(
        product,
        ["Voltage - Input Offset", "Input Offset Voltage"],
    )

    input_offset_mv = extract_voltage_mv(input_offset_text)

    input_bias_text = extract_digikey_parameter(
        product,
        ["Current - Input Bias", "Input Bias Current"],
    )

    input_bias_na = extract_current_na(input_bias_text)

    quiescent_current_text = extract_digikey_parameter(
        product,
        ["Current - Supply", "Supply Current", "Quiescent Current"],
    )

    quiescent_current_ma = extract_current_ma(quiescent_current_text)

    # Family-profile-driven parametric evidence. Keys and DigiKey ParameterText
    # aliases come from the shared component-family registry so every family
    # (passives, discretes, MCU/FPGA, connectors, …) uses one map.
    from src.component_family_profiles import digikey_parametric_map

    parametric_fields = digikey_parametric_map()
    # Packaging / pin / mounting / supply / op-amp electrics are already
    # extracted above — never let the parametric map overwrite them.
    skip_keys = {
        "package",
        "pin_count",
        "mounting_style",
        "voltage_range",
        "lifecycle_status",
        # Keep description-inferred architecture unless empty; parametric may
        # still fill MCU/FPGA core fields via setdefault below.
        "bandwidth_mhz",
        "slew_rate_v_us",
        "input_offset_mv",
        "input_bias_na",
        "gbw_mhz",
    }
    parametric = {}
    for key, names in parametric_fields.items():
        if key in skip_keys:
            continue
        value = extract_digikey_parameter(product, names)
        if value:
            if key == "channel_count":
                try:
                    parametric[key] = int(float(str(value).strip().split()[0]))
                    continue
                except (TypeError, ValueError):
                    pass
            parametric[key] = value
    temperature_range = extract_digikey_parameter(product, ["Operating Temperature"])
    if temperature_range:
        parametric.setdefault("temperature_range", temperature_range)
    storage_temperature = extract_digikey_parameter(product, ["Storage Temperature"])
    if storage_temperature:
        parametric.setdefault("storage_temperature", storage_temperature)
    amplifier_type = extract_digikey_parameter(product, ["Amplifier Type"])
    if amplifier_type:
        parametric.setdefault("amplifier_type", amplifier_type)

    unit_price_currency = _digikey_recorded_currency(product)
    normalized = {
        "lifecycle_status": infer_digikey_lifecycle(product),
        "primary_category": primary_category,
        "stock_total": stock_total,
        "unit_price": extract_digikey_price(product),
        "currency": unit_price_currency,
        "unit_price_currency": unit_price_currency,
        "price_breaks": price_breaks_from_payload(
            _digikey_price_break_payload(product),
            currency=unit_price_currency,
        ),
        "supplier_count": 1,
        "lead_time_weeks": _digikey_lead_time_weeks(product),
        "has_alternates": False,
        "source": "DigiKey",
        "manufacturer": manufacturer_name,

        "description": description,
        "architecture": architecture,
        "channel_count": channel_count,

        "mouser_part_number": "",
        "manufacturer_part_number": product.get("ManufacturerProductNumber", ""),
        "digikey_part_number": product.get("DigiKeyProductNumber", ""),
        "product_detail_url": product.get("ProductUrl", ""),
        "image_url": normalize_supplier_image_url(
            product.get("PhotoUrl") or product.get("PrimaryPhoto"),
            provider="DigiKey",
        ),
        "datasheet_url": product.get("DatasheetUrl", ""),
        "compliance_evidence": {},

        "package": package,
        "pin_count": pin_count,
        "mounting_style": mounting_style,

        "voltage_range": voltage_range,
        "supply_voltage_min": supply_voltage_min,
        "supply_voltage_max": supply_voltage_max,

        "bandwidth_mhz": bandwidth_mhz,
        "slew_rate_v_us": slew_rate_v_us,
        "input_offset_mv": input_offset_mv,
        "input_bias_na": input_bias_na,
        "quiescent_current_ma": quiescent_current_ma,
        "gbw_mhz": gbw_mhz,
    }
    from integrations.compliance_evidence import build_supplier_compliance_evidence

    normalized["compliance_evidence"] = build_supplier_compliance_evidence(
        source="DigiKey",
        product=product,
        product_url=normalized.get("product_detail_url") or "",
        manufacturer=manufacturer_name,
        mpn=normalized.get("manufacturer_part_number") or "",
    )
    # Fill gaps only — never overwrite trusted parsed electrics / packaging.
    for key, value in parametric.items():
        existing = normalized.get(key)
        if existing in (None, "", 0, 0.0):
            normalized[key] = value
    return normalized

def _digikey_evidence_fields(normalized: dict) -> dict:
    """Keep supplier parametric values on a catalog candidate."""
    from src.component_family_profiles import digikey_parametric_map

    keys = tuple(dict.fromkeys((
        "primary_category",
        "package",
        "pin_count",
        "mounting_style",
        "voltage_range",
        "temperature_range",
        "channel_count",
        "lead_time_weeks",
        "bandwidth_mhz",
        "slew_rate_v_us",
        "input_offset_mv",
        "input_bias_na",
        "quiescent_current_ma",
        "gbw_mhz",
        *digikey_parametric_map().keys(),
    )))
    fields = {}
    sources = {}
    for key in keys:
        value = normalized.get(key)
        if value in (None, "", 0):
            continue
        fields[key] = value
        sources[key] = "DigiKey"
    for key in ("stock_total", "unit_price", "lifecycle_status", "architecture", "description"):
        value = normalized.get(key)
        if value in (None, "", 0, 0.0):
            if key == "stock_total" and value == 0:
                sources[key] = "DigiKey"
            continue
        sources.setdefault(key, "DigiKey")
    if normalized.get("product_detail_url"):
        sources["product_detail_url"] = "DigiKey"
    if normalized.get("datasheet_url"):
        sources["datasheet_url"] = "DigiKey"
    fields["field_sources"] = sources
    return fields


def _digikey_lead_time_weeks(product: dict):
    """Use DigiKey's manufacturer lead-time field when the product includes it."""
    raw = product.get("ManufacturerLeadWeeks")
    if raw in (None, ""):
        return None
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def _digikey_recorded_currency(product: dict) -> str:
    """Currency from the product, or the explicit request locale as fallback."""
    for key in ("Currency", "currency"):
        text = str(product.get(key) or "").strip()
        if text:
            return text
    for key in ("SearchLocaleUsed", "ProductLocale"):
        locale = product.get(key)
        if isinstance(locale, dict):
            text = str(locale.get("Currency") or locale.get("currency") or "").strip()
            if text:
                return text
    # DigiKey's request explicitly asks for US locale and USD prices. The API
    # may omit locale metadata from a product row, so preserve that request
    # context instead of discarding the known currency.
    return _DIGIKEY_CURRENCY


def _digikey_price_break_payload(product: dict):
    rows = []
    variations = product.get("ProductVariations")
    if isinstance(variations, list):
        for variation in variations:
            pricing = variation.get("StandardPricing") if isinstance(variation, dict) else None
            if isinstance(pricing, list):
                rows.extend(pricing)
    if rows:
        return rows
    pricing = product.get("StandardPricing")
    if isinstance(pricing, list) and pricing:
        return pricing
    return product.get("UnitPrice")


def extract_digikey_price(product: dict) -> float | None:
    """First usable unit price, or ``None`` when DigiKey supplied none.

    Missing / unparsable / non-positive values are never coerced to ``0.0``.
    """
    if not isinstance(product, dict):
        return None
    price_breaks = product.get("UnitPrice") or product.get("StandardPricing") or []

    if isinstance(price_breaks, (int, float, str)) and not isinstance(price_breaks, bool):
        return price_number(price_breaks)

    if isinstance(price_breaks, list) and price_breaks:
        first_break = price_breaks[0]
        if not isinstance(first_break, dict):
            return None
        price = first_break.get("UnitPrice", first_break.get("Price", ""))
        return price_number(price)

    return None


def infer_digikey_lifecycle(product: dict) -> str:
    """Extract DigiKey lifecycle enum labels from scalar or enum-object payloads."""
    status = (
        product.get("ProductStatus")
        or product.get("LifecycleStatus")
        or product.get("ProductLifecycleStatus")
        or ""
    )

    def _enum_label(value: object) -> str:
        if isinstance(value, dict):
            for key in (
                "Status", "StatusName", "Name", "Value", "Label", "Description", "Text",
            ):
                nested = value.get(key)
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
                if isinstance(nested, dict):
                    text = _enum_label(nested)
                    if text:
                        return text
            return ""
        if isinstance(value, (list, tuple)):
            for item in value:
                text = _enum_label(item)
                if text:
                    return text
            return ""
        if isinstance(value, str):
            return value.strip()
        return ""

    status_text = _enum_label(status)

    if status_text:
        return status_text

    # A catalog match proves the part is listed, not that the manufacturer
    # considers it active. Only report lifecycle when DigiKey supplies a status.
    return "Unknown"


def _digikey_category_text(value: object) -> str:
    """Extract human-readable category labels from DigiKey category objects."""
    if isinstance(value, dict):
        labels = []
        for key, item in value.items():
            if str(key).casefold() in {
                "name", "categoryname", "primarycategory", "productcategory",
                "productcategoryname", "subcategory", "subcategories",
                "parentcategory", "description", "displayname", "label", "value", "text",
            }:
                text = _digikey_category_text(item)
                if text:
                    labels.append(text)
        if not labels:
            for item in value.values():
                if isinstance(item, (dict, list, tuple)):
                    text = _digikey_category_text(item)
                    if text:
                        labels.append(text)
        return " ".join(dict.fromkeys(labels))
    if isinstance(value, (list, tuple)):
        return " ".join(filter(None, (_digikey_category_text(item) for item in value)))
    if isinstance(value, str):
        return value.strip()
    return ""


def default_digikey_result(part_number: str) -> dict:
    return {
        "source": "DigiKey",
        "searched_part_number": part_number,
        "lifecycle_status": "Unknown",
        "stock_total": None,
        "supplier_count": 0,
        "lead_time_weeks": None,
        "unit_price": None,
        "has_alternates": False,
        "manufacturer": "",
        "description": "",
        "mouser_part_number": "",
        "manufacturer_part_number": "",
        "digikey_part_number": "",
        "product_detail_url": "",
        "image_url": "",
        "datasheet_url": "",
        "package": "",
        "pin_count": 0,
        "mounting_style": "",
        "architecture": "",
        "channel_count": 0,
        "voltage_range": "",
        "supply_voltage_min": None,
        "supply_voltage_max": None,
        "bandwidth_mhz": None,
        "slew_rate_v_us": None,
    }



def infer_architecture_from_description(description: str) -> str:
    description = str(description).lower()

    if "op amp" in description or "opamp" in description or "operational amplifier" in description:
        return "Operational Amplifier"

    if "comparator" in description:
        return "Comparator"

    if "shift register" in description:
        return "Shift Register"

    if "inverter" in description:
        return "Hex Inverter"

    if "voltage regulator" in description:
        return "Voltage Regulator"

    return ""


def infer_channel_count_from_description(description: str) -> int:
    description = str(description or "").lower()

    if "2 circuit" in description or "dual" in description or "2 channels" in description or "2-channel" in description:
        return 2

    if "4 circuit" in description or "quad" in description or "4 channels" in description or "4-channel" in description:
        return 4

    if "1 circuit" in description or "single" in description or "1 channel" in description or "1-channel" in description:
        return 1

    return 0

def extract_voltage_limits(voltage_text: str):
    import re

    text = str(voltage_text or "").lower().replace(" ", "")

    matches = re.findall(r"(\d+(?:\.\d+)?)v", text)

    if len(matches) >= 2:
        return float(matches[0]), float(matches[1])

    if len(matches) == 1:
        value = float(matches[0])
        return value, value

    return None, None
