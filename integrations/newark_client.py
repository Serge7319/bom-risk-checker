import os
import re

from src.parsing.electrical_extractors import (
    extract_frequency_mhz,
    extract_current_na,
    extract_current_ma,
)
from integrations.supplier_request_manager import primary_query_only, supplier_http_request
import requests
from dotenv import load_dotenv

from integrations.pin_count import parse_pin_count_from_text, resolve_pin_count
from src.secrets import get_secret
from src.part_images import normalize_supplier_image_url
from src.saved_bom_cost import price_breaks_from_payload, price_number
from src.normalizer import normalize_part_number

load_dotenv()

NEWARK_STORE_ID = "www.newark.com"
NEWARK_STORE_CURRENCY = {NEWARK_STORE_ID: "USD"}


def search_newark_by_part_number(part_number: str, *, manufacturer: str = "") -> dict:
    requested_part_number = str(part_number or "").strip()
    if not requested_part_number:
        return default_newark_result(requested_part_number)

    api_key = get_secret("NEWARK_API_KEY", required=True)

    url = "https://api.element14.com/catalog/products"

    params = {
        "callInfo.apiKey": api_key,
        "callInfo.responseDataFormat": "json",
        "storeInfo.id": NEWARK_STORE_ID,
        "resultsSettings.offset": 0,
        "resultsSettings.numberOfResults": 5,
        "resultsSettings.responseGroup": "large",
        "term": f"manuPartNum:{requested_part_number}",
    }

    response = supplier_http_request("Newark", requests.get, url, params=params, timeout=15)
    response.raise_for_status()

    data = response.json()

    products = data.get("manufacturerPartNumberSearchReturn", {}).get("products", [])

    if not products:
        products = data.get("keywordSearchReturn", {}).get("products", [])

    requested_match = normalize_part_number(requested_part_number)

    def matches_manufacturer(product):
        if not manufacturer:
            return True
        from apps.api.manufacturer_identity import manufacturers_match
        return manufacturers_match(manufacturer, product.get("brandName"), mpn=requested_part_number)

    for product in products:
        if not isinstance(product, dict) or not matches_manufacturer(product):
            continue
        candidate_part_numbers = (
            product.get("translatedManufacturerPartNumber"),
            product.get("manufacturerPartNumber"),
        )
        matched_part_number = next(
            (
                str(candidate).strip()
                for candidate in candidate_part_numbers
                if normalize_part_number(str(candidate or "").strip()) == requested_match
            ),
            None,
        )
        # A packaging suffix alone cannot establish component identity. Only
        # accept a variant when the provider separately supplies the base MPN.
        packaging_mpn = ""
        if matched_part_number is None:
            base = str(product.get("baseManufacturerPartNumber") or "").strip()
            if base and normalize_part_number(base) == requested_match:
                for candidate in candidate_part_numbers:
                    candidate = str(candidate or "").strip()
                    if re.fullmatch(re.escape(base) + r"(?:-TR|-CT|-RL|RL)", candidate, re.I):
                        matched_part_number = base
                        packaging_mpn = candidate
                        break
        if matched_part_number is not None:
            normalized_product = normalize_newark_product(product)
            normalized_product["manufacturer_part_number"] = matched_part_number
            if packaging_mpn:
                normalized_product["supplier_packaging_mpn"] = packaging_mpn
                normalized_product["packaging_identity_basis"] = "provider_explicit_base_mpn"
            normalized_product["requested_part_number"] = requested_part_number
            normalized_product["retrieved_at"] = _utc_now_iso()
            return normalized_product

    if primary_query_only():
        return default_newark_result(requested_part_number)

    if not requested_part_number.endswith(("*", "?")):
        # Newark may index packaging variants separately. A wildcard result
        # remains ineligible unless it carries the explicit base identity above.
        params["term"] = f"manuPartNum:{requested_part_number}*"
        response = supplier_http_request("Newark", requests.get, url, params=params, timeout=15)
        response.raise_for_status()
        data = response.json()
        products = (data.get("manufacturerPartNumberSearchReturn", {}).get("products", [])
                    or data.get("keywordSearchReturn", {}).get("products", []))
        for product in products if isinstance(products, list) else []:
            if not isinstance(product, dict) or not matches_manufacturer(product):
                continue
            base = str(product.get("baseManufacturerPartNumber") or "").strip()
            if not base or normalize_part_number(base) != requested_match:
                continue
            for field in ("translatedManufacturerPartNumber", "manufacturerPartNumber"):
                candidate = str(product.get(field) or "").strip()
                if re.fullmatch(re.escape(base) + r"(?:-TR|-CT|-RL|RL)", candidate, re.I):
                    result = normalize_newark_product(product)
                    result.update(manufacturer_part_number=base, requested_part_number=requested_part_number,
                                  supplier_packaging_mpn=candidate,
                                  packaging_identity_basis="provider_explicit_base_mpn",
                                  retrieved_at=_utc_now_iso())
                    return result
    return default_newark_result(requested_part_number)


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# Newark order codes (``sku``) are short alphanumeric identifiers such as
# ``58K1234`` or ``NEW1234``.  Anything outside this shape is not trusted as an
# identity hint. SKU alone is never turned into a fabricated product URL.
_NEWARK_SKU_RE = re.compile(r"^[A-Z0-9]{5,12}$")
# Verified listings require the canonical store host only — never the bare
# ``newark.com`` apex or any other host / look-alike.
_OFFICIAL_NEWARK_HOSTS = frozenset({"www.newark.com"})
LISTING_PROVENANCE_PROVIDER_URL = "provider_product_url"
LISTING_PROVENANCE_SKU_LOOKUP = "provider_sku_lookup"
LISTING_PROVENANCE_UNAVAILABLE = "provenance_unavailable"


def _official_newark_https_url(url: object) -> str:
    """Return the URL only when it is HTTPS on ``www.newark.com``."""
    text = str(url or "").strip()
    if not text.lower().startswith("https://"):
        return ""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(text)
    except Exception:
        return ""
    host = str(parsed.hostname or "").strip().lower()
    if host not in _OFFICIAL_NEWARK_HOSTS:
        return ""
    return text


def lookup_newark_official_listing_url(
    *,
    sku: str,
    expected_mpn: str = "",
    expected_manufacturer: str = "",
    session: object | None = None,
) -> dict:
    """Documented Element14 catalog lookup by Newark order code (``id:<sku>``).

    Returns an official HTTPS ``www.newark.com`` ``productUrl`` only when the
    provider response verifies the SKU and, when supplied, the exact MPN /
    manufacturer. Never fabricates a listing path from the SKU alone.
    """
    order_code = str(sku or "").strip().upper()
    if not order_code or not _NEWARK_SKU_RE.fullmatch(order_code):
        return {
            "product_detail_url": "",
            "listing_verified": False,
            "listing_url_provenance": LISTING_PROVENANCE_UNAVAILABLE,
            "provenance_unavailable": True,
            "supplier_sku": "",
        }
    api_key = get_secret("NEWARK_API_KEY", required=True)
    params = {
        "callInfo.apiKey": api_key,
        "callInfo.responseDataFormat": "json",
        "storeInfo.id": NEWARK_STORE_ID,
        "resultsSettings.offset": 0,
        "resultsSettings.numberOfResults": 5,
        "resultsSettings.responseGroup": "large",
        "term": f"id:{order_code}",
    }
    http = session or requests
    response = supplier_http_request("Newark", http.get,
        "https://api.element14.com/catalog/products",
        params=params,
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    products = data.get("manufacturerPartNumberSearchReturn", {}).get("products", [])
    if not products:
        products = data.get("keywordSearchReturn", {}).get("products", [])
    expected_mpn_n = normalize_part_number(expected_mpn) if expected_mpn else ""
    expected_mfr_n = str(expected_manufacturer or "").strip().casefold()
    for product in products if isinstance(products, list) else []:
        if not isinstance(product, dict):
            continue
        product_sku = str(product.get("sku") or "").strip().upper()
        if product_sku and product_sku != order_code:
            continue
        candidate_mpn = str(
            product.get("translatedManufacturerPartNumber")
            or product.get("manufacturerPartNumber")
            or ""
        ).strip()
        if expected_mpn_n and normalize_part_number(candidate_mpn) != expected_mpn_n:
            continue
        candidate_mfr = str(product.get("brandName") or "").strip()
        if expected_mfr_n and candidate_mfr.casefold() != expected_mfr_n:
            continue
        official = _official_newark_https_url(product.get("productUrl"))
        if not official:
            continue
        return {
            "product_detail_url": official,
            "listing_verified": True,
            "listing_url_provenance": LISTING_PROVENANCE_SKU_LOOKUP,
            "provenance_unavailable": False,
            "supplier_sku": order_code,
        }
    return {
        "product_detail_url": "",
        "listing_verified": False,
        "listing_url_provenance": LISTING_PROVENANCE_UNAVAILABLE,
        "provenance_unavailable": True,
        "supplier_sku": order_code,
    }


def resolve_newark_listing(
    product: dict,
    *,
    allow_sku_lookup: bool = True,
    lookup: object | None = None,
) -> dict:
    """Return ``product_detail_url`` plus provenance without inventing URLs.

    - Official HTTPS ``productUrl`` on ``www.newark.com`` → verified listing.
    - Arbitrary http(s) hosts are never marked verified.
    - When ``productUrl`` is missing, optionally perform the documented Element14
      ``id:<sku>`` lookup and accept only a verified official HTTPS URL that
      matches the payload MPN/manufacturer/SKU.
    - Otherwise leave the URL empty and mark ``provenance_unavailable``.
    """
    product = product if isinstance(product, dict) else {}
    provider_url = _official_newark_https_url(product.get("productUrl"))
    sku = str(product.get("sku") or "").strip().upper()
    supplier_sku = sku if sku and _NEWARK_SKU_RE.fullmatch(sku) else ""
    if provider_url:
        return {
            "product_detail_url": provider_url,
            "listing_verified": True,
            "listing_url_provenance": LISTING_PROVENANCE_PROVIDER_URL,
            "provenance_unavailable": False,
            "supplier_sku": supplier_sku,
        }
    if allow_sku_lookup and supplier_sku:
        expected_mpn = str(
            product.get("translatedManufacturerPartNumber")
            or product.get("manufacturerPartNumber")
            or product.get("requested_part_number")
            or ""
        ).strip()
        expected_mfr = str(product.get("brandName") or product.get("manufacturer") or "").strip()
        try:
            lookup_fn = lookup or lookup_newark_official_listing_url
            resolved = lookup_fn(
                sku=supplier_sku,
                expected_mpn=expected_mpn,
                expected_manufacturer=expected_mfr,
            )
            if isinstance(resolved, dict) and resolved.get("listing_verified"):
                return {
                    "product_detail_url": str(resolved.get("product_detail_url") or ""),
                    "listing_verified": True,
                    "listing_url_provenance": str(
                        resolved.get("listing_url_provenance") or LISTING_PROVENANCE_SKU_LOOKUP
                    ),
                    "provenance_unavailable": False,
                    "supplier_sku": supplier_sku,
                }
        except Exception:
            # Lookup failures stay provenance-unavailable; never fabricate a URL.
            pass
    return {
        "product_detail_url": "",
        "listing_verified": False,
        "listing_url_provenance": LISTING_PROVENANCE_UNAVAILABLE,
        "provenance_unavailable": True,
        "supplier_sku": supplier_sku,
    }


class NewarkCatalogResponseError(RuntimeError):
    """Invalid Newark catalog payload that is not an empty successful result set."""

    def __init__(self, message: str, *, subreason: str = "malformed_response"):
        super().__init__(message)
        self.subreason = str(subreason or "malformed_response")


class NewarkCatalogPartialResultsError(RuntimeError):
    """Some Newark catalog terms returned leads while another term failed.

    Callers must retain ``candidates`` and still report ``cause`` as a catalog
    failure. Never logs credentials or request URLs.
    """

    def __init__(
        self,
        message: str,
        *,
        candidates: list[dict],
        cause: BaseException,
        failed_term: str = "",
    ):
        super().__init__(message)
        self.candidates = list(candidates or [])
        self.cause = cause
        self.failed_term = str(failed_term or "").strip()
        self.subreason = str(getattr(cause, "subreason", "") or "")
        self.__cause__ = cause
        response = getattr(cause, "response", None)
        if response is not None:
            self.response = response


def search_newark_catalog_candidates(
    part_number: str,
    *,
    limit: int = 12,
    include_family_search: bool = True,
) -> list[dict]:
    """Search Newark catalog terms and return review-only candidate leads.

    Distinguishes:
    - empty successful HTTP responses (``products: []`` or omit ``products`` with
      ``numberOfResults: 0``)
      → ``[]``
    - timeout / HTTP / auth / invalid JSON or payload → raise the classified error
    - mixed terms: keep candidate rows and raise ``NewarkCatalogPartialResultsError``
      so a successful empty or lead-bearing term cannot hide a failed term

    Never logs API keys or credentialed request URLs.
    """
    requested = str(part_number or "").strip()
    if not requested:
        return []
    api_key = get_secret("NEWARK_API_KEY", required=True)
    family = _catalog_family_search_term(requested) if include_family_search else ""
    terms = [requested]
    if family and family.casefold() != requested.casefold():
        terms.append(family)

    candidates: list[dict] = []
    seen: set[str] = set()
    last_failure: BaseException | None = None
    failed_term = ""
    saw_successful_empty = False
    retrieved_at = _utc_now_iso()
    for term in terms:
        # Keep credentials in the request params only — never interpolate into logs.
        params = {
            "callInfo.apiKey": api_key,
            "callInfo.responseDataFormat": "json",
            "storeInfo.id": NEWARK_STORE_ID,
            "resultsSettings.offset": 0,
            "resultsSettings.numberOfResults": max(1, min(int(limit), 25)),
            "resultsSettings.responseGroup": "large",
            # element14 Product Search API documents keyword search as any:<query>.
            "term": f"any:{term}",
        }
        try:
            response = supplier_http_request("Newark", requests.get,
                "https://api.element14.com/catalog/products",
                params=params,
                timeout=15,
            )
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError as error:
                wrapped = NewarkCatalogResponseError(
                    "Newark catalog response was not valid JSON.",
                    subreason="malformed_response",
                )
                wrapped.__cause__ = error
                last_failure = wrapped
                failed_term = term
                continue
        except Exception as error:  # noqa: BLE001 — classify upstream via diagnostics
            last_failure = error
            failed_term = term
            continue

        if not isinstance(data, dict):
            last_failure = NewarkCatalogResponseError(
                "Newark catalog response was not a JSON object.",
                subreason="malformed_response",
            )
            failed_term = term
            continue

        if "keywordSearchReturn" not in data:
            last_failure = NewarkCatalogResponseError(
                "Newark catalog response omitted keywordSearchReturn.",
                subreason="malformed_response",
            )
            failed_term = term
            continue

        search_return = data.get("keywordSearchReturn")
        if not isinstance(search_return, dict):
            last_failure = NewarkCatalogResponseError(
                "Newark catalog keywordSearchReturn was invalid.",
                subreason="malformed_response",
            )
            failed_term = term
            continue

        # element14 omits ``products`` on valid zero-hit responses and returns
        # ``numberOfResults`` only. Treat that as empty success; omit+hits is malformed.
        if "products" not in search_return:
            number_of_results = search_return.get("numberOfResults")
            try:
                result_count = int(number_of_results) if number_of_results is not None else 0
            except (TypeError, ValueError):
                result_count = -1
            if result_count == 0:
                saw_successful_empty = True
                continue
            last_failure = NewarkCatalogResponseError(
                "Newark catalog keywordSearchReturn omitted products.",
                subreason="malformed_response",
            )
            failed_term = term
            continue

        products = search_return.get("products")
        if not isinstance(products, list):
            last_failure = NewarkCatalogResponseError(
                "Newark catalog products payload was invalid.",
                subreason="malformed_response",
            )
            failed_term = term
            continue

        if not products:
            saw_successful_empty = True

        for product in products:
            if not isinstance(product, dict):
                continue
            mpn = str(
                product.get("translatedManufacturerPartNumber")
                or product.get("manufacturerPartNumber")
                or ""
            ).strip()
            key = normalize_part_number(mpn)
            if not mpn or not key or key == normalize_part_number(requested) or key in seen:
                continue
            seen.add(key)
            normalized = normalize_newark_product(product)
            normalized["manufacturer_part_number"] = mpn
            category = _newark_category_text(product)
            candidates.append({
                **normalized,
                "source": "Newark",
                "evidence_type": "Distributor family search match" if family and term.casefold() == family.casefold() else "Distributor catalog match",
                "discovery_scope": "family_search" if family and term.casefold() == family.casefold() else "catalog_search",
                "discovery_query": term,
                "primary_category": category,
                "retrieval_status": "ok",
                "retrieved_at": retrieved_at,
                "substitute_type": "Similar",
                "supplier_relationship_evidence": [],
            })

    # A failed term always surfaces — empty success on another term must not hide it.
    if last_failure is not None:
        if candidates:
            raise NewarkCatalogPartialResultsError(
                "Newark catalog search returned partial candidates while another term failed.",
                candidates=candidates,
                cause=last_failure,
                failed_term=failed_term,
            )
        raise last_failure
    if candidates:
        return candidates
    if saw_successful_empty:
        return []
    return []


def _catalog_family_search_term(part_number: str) -> str:
    compact = re.sub(r"[^A-Z0-9]", "", str(part_number or "").upper())
    if compact.startswith(("DHT11", "DHT22", "DHT12")):
        return "DHT"
    for pattern in (
        r"^([A-Z]{2,}\d{3,})",
        r"^([A-Z]{2,}\d{2,}[A-Z]+\d{2,})",
        r"^(\d{1,2}[A-Z]{1,}\d{2,})",
    ):
        match = re.match(pattern, compact)
        if match and len(match.group(1)) >= 5 and match.group(1) != compact:
            return match.group(1)
    return ""


def _newark_category_text(product: dict) -> str:
    values = []
    for key in ("primaryCategory", "categoryName", "category", "commodityName", "productCategory"):
        value = product.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("displayName") or value.get("value")
        if isinstance(value, (list, tuple)):
            values.extend(str(item).strip() for item in value if str(item).strip())
        elif value:
            values.append(str(value).strip())
    return " / ".join(dict.fromkeys(values))


def normalize_newark_product(product: dict) -> dict:
    stock_total = extract_newark_stock(product)
    manufacturer = extract_nested_value(product, ["brandName"]) or ""
    description = extract_nested_value(product, ["displayName"]) or ""
    architecture = infer_architecture_from_description(description)
    channel_count = infer_channel_count_from_description(description)
    package = extract_package_from_text(description)
    pin_count = resolve_pin_count(
        package_text=package,
        fallback_texts=[description],
    )
    mounting_style = extract_mounting_style_from_text(description)
    voltage_range = extract_voltage_range_from_text(description)
    supply_voltage_min, supply_voltage_max = extract_voltage_limits(voltage_range)
    bandwidth_mhz = extract_bandwidth_mhz_from_text(description)
    slew_rate_v_us = extract_slew_rate_from_text(description)
    input_offset_mv = extract_input_offset_mv_from_text(description)
    quiescent_current_ma = extract_quiescent_current_ma_from_text(description)
    input_bias_na = extract_input_bias_na_from_text(description)
    gbw_mhz = extract_gbw_mhz_from_text(description)

    currency = NEWARK_STORE_CURRENCY.get(NEWARK_STORE_ID, "")
    listing = resolve_newark_listing(product, allow_sku_lookup=not primary_query_only())
    normalized = {
        **listing,
        "lifecycle_status": infer_newark_lifecycle(product),
        "stock_total": stock_total,
        "supplier_count": 1,
        "lead_time_weeks": extract_newark_lead_time_weeks(product),
        "unit_price": extract_newark_price(product),
        "currency": currency,
        "unit_price_currency": currency,
        "price_breaks": price_breaks_from_payload(
            product.get("prices"), currency=currency
        ),
        "has_alternates": False,
        "source": "Newark",
        "manufacturer": manufacturer,
        "description": description,
        "mouser_part_number": "",
        "manufacturer_part_number": product.get("translatedManufacturerPartNumber", "")
        or product.get("manufacturerPartNumber", ""),
        "image_url": normalize_supplier_image_url(
            product.get("image") or product.get("imageUrl"),
            provider="Newark",
        ),
        "datasheet_url": product.get("datasheetUrl", "") or product.get("datasheet", ""),
        "package": package,
        "pin_count": pin_count,
        "mounting_style": mounting_style,
        "architecture": architecture,
        "channel_count": channel_count,
        "voltage_range": voltage_range,
        "supply_voltage_min": supply_voltage_min,
        "supply_voltage_max": supply_voltage_max,
        "bandwidth_mhz": bandwidth_mhz,
        "slew_rate_v_us": slew_rate_v_us,
        "input_offset_mv": input_offset_mv,
        "quiescent_current_ma": quiescent_current_ma,
        "input_bias_na": input_bias_na,
        "gbw_mhz": gbw_mhz,
    }
    from integrations.compliance_evidence import build_supplier_compliance_evidence

    normalized["packaging"] = extract_nested_value(product, ["packaging", "packagingType"]) or ""
    normalized["minimum_order_quantity"] = product.get("minimumOrderQuantity") or product.get("minOrderQuantity")
    normalized["pack_quantity"] = product.get("orderMultiple") or product.get("packSize")
    normalized["compliance_evidence"] = build_supplier_compliance_evidence(
        source="Newark",
        product=product,
        product_url=normalized.get("product_detail_url") or "",
        manufacturer=manufacturer,
        mpn=(
            product.get("translatedManufacturerPartNumber")
            or product.get("manufacturerPartNumber")
            or ""
        ),
    )
    return normalized


def extract_newark_price(product: dict) -> float | None:
    """First price-break unit cost, or ``None`` when Newark did not supply one.

    Missing / unparsable / non-positive values are never coerced to ``0.0``.
    """
    prices = product.get("prices") if isinstance(product, dict) else None
    if not isinstance(prices, (list, tuple)) or not prices:
        return None
    first = prices[0]
    if not isinstance(first, dict) or first.get("cost") in (None, ""):
        return None
    try:
        value = price_number(first.get("cost"))
    except (ValueError, TypeError, AttributeError):
        return None
    if value is None or value <= 0:
        return None
    return float(value)


def extract_newark_stock(product: dict) -> int | None:
    """On-hand level, or ``None`` when Newark did not report stock.

    An explicit reported ``0`` stays ``0``; absent / malformed is ``None``.
    """
    stock = product.get("stock") if isinstance(product, dict) else None
    if not isinstance(stock, dict) or stock.get("level") in (None, ""):
        return None
    level = stock.get("level")
    if isinstance(level, bool):
        return None
    try:
        parsed = int(float(str(level).replace(",", "").strip()))
    except (ValueError, TypeError):
        return None
    return parsed if parsed >= 0 else None


def extract_newark_lead_time_weeks(product: dict):
    stock = product.get("stock", {})

    if not isinstance(stock, dict):
        return None

    lead_days = stock.get("leastLeadTime")

    try:
        if lead_days is None:
            return None

        return round(float(lead_days) / 7, 1)

    except (ValueError, TypeError):
        return None


def infer_newark_lifecycle(product: dict) -> str:
    from integrations.lifecycle_labels import lifecycle_label

    # The generic status can describe availability. Only explicit lifecycle
    # labels establish a manufacturer's lifecycle state.
    labels = [lifecycle_label(product.get(key)).casefold()
              for key in ("lifecycleStatus", "productStatus", "status")]
    combined = " ".join(labels)

    if re.search(r"\b(?:obsolete|discontinued|eol|end of life)\b", combined):
        return "Obsolete"

    if "not recommended" in combined or "nrnd" in combined:
        return "NRND"

    if any(re.search(r"\b(?:inactive|not active|not in production)\b", label) for label in labels):
        return "Unknown"

    if any(label in {"active", "in production", "production", "current"} for label in labels):
        return "Active"

    return "Unknown"


def extract_package_from_text(text: str) -> str:
    text = str(text or "").upper()

    package_patterns = [
        r"\bPDIP[-\s]?(\d+)\b",
        r"\bDIP[-\s]?(\d+)\b",
        r"\bSOIC[-\s]?(\d+)\b",
        r"\bSOP[-\s]?(\d+)\b",
        r"\bTSSOP[-\s]?(\d+)\b",
        r"\bSOT[-\s]?223\b",
        r"\bTO[-\s]?220\b",
    ]

    for pattern in package_patterns:
        match = re.search(pattern, text)

        if match:
            matched_text = match.group(0)

            if "SOT" in matched_text:
                return "SOT-223"

            if "TO" in matched_text:
                return "TO-220"

            number = match.group(1)
            package_name = re.sub(r"[^A-Z]", "", matched_text)

            if "PDIP" in package_name:
                return f"PDIP-{number}"

            if "DIP" in package_name:
                return f"DIP-{number}"

            if "SOIC" in package_name:
                return f"SOIC-{number}"

            if "SOP" in package_name:
                return f"SOP-{number}"

            if "TSSOP" in package_name:
                return f"TSSOP-{number}"

    return ""


def extract_pin_count_from_text(text: str) -> int:
    return parse_pin_count_from_text(text, allow_bare_integer=False)


def extract_mounting_style_from_text(text: str) -> str:
    text = str(text or "").upper()

    if "SMD" in text or "SMT" in text or "SURFACE MOUNT" in text:
        return "SMD"

    if "THROUGH HOLE" in text or "DIP" in text or "PDIP" in text:
        return "Through Hole"

    return ""


def extract_nested_value(data: dict, keys: list):
    for key in keys:
        if key in data:
            return data[key]
    return None


def default_newark_result(part_number: str) -> dict:
    return {
        "source": "Newark",
        "searched_part_number": part_number,
        "lifecycle_status": "Unknown",
        "stock_total": None,
        "supplier_count": 0,
        "lead_time_weeks": None,
        "unit_price": None,
        "listing_verified": False,
        "listing_url_provenance": LISTING_PROVENANCE_UNAVAILABLE,
        "provenance_unavailable": True,
        "has_alternates": False,
        "manufacturer": "",
        "description": "",
        "mouser_part_number": "",
        "manufacturer_part_number": "",
        "product_detail_url": "",
        "image_url": "",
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
        "input_offset_mv": None,
        "quiescent_current_ma": None,
        "input_bias_na": None,
        "gbw_mhz": None,
    }

def infer_architecture_from_description(description: str) -> str:
    description = str(description).lower()

    if "op amp" in description or "operational amplifier" in description:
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

    if "dual" in description or "2 channels" in description or "2-channel" in description:
        return 2

    if "quad" in description or "4 channels" in description or "4-channel" in description:
        return 4

    if "single" in description or "1 channel" in description or "1-channel" in description:
        return 1

    return 0

def extract_voltage_range_from_text(text: str) -> str:
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*V\s*(?:to|-)\s*(\d+(?:\.\d+)?)\s*V",
        text,
        re.IGNORECASE,
    )

    if match:
        return f"{match.group(1)}V to {match.group(2)}V"

    return ""


def extract_voltage_limits(voltage_text: str):
    text = str(voltage_text or "").lower().replace(" ", "")

    matches = re.findall(r"(\d+(?:\.\d+)?)v", text)

    if len(matches) >= 2:
        return float(matches[0]), float(matches[1])

    if len(matches) == 1:
        value = float(matches[0])
        return value, value

    return None, None


def extract_bandwidth_mhz_from_text(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*MHz",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None


def extract_slew_rate_from_text(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*V\s*/\s*µs",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None


def extract_input_offset_mv_from_text(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*mV",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None


def extract_quiescent_current_ma_from_text(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*mA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None


def extract_input_bias_na_from_text(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*nA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None


def extract_gbw_mhz_from_text(text: str):
    return None
