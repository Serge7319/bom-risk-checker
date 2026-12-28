import re
import os
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar

from integrations.supplier_request_manager import primary_query_only, supplier_http_request
from integrations import supplier_telemetry as telemetry
from integrations.lifecycle_labels import lifecycle_label
import requests

from integrations.stock_coercion import parse_stock_total
from integrations.pin_count import parse_pin_count_from_text, resolve_pin_count
from src.secrets import get_secret
from src.part_images import normalize_supplier_image_url
from src.saved_bom_cost import price_breaks_from_payload, price_number
from src.normalizer import normalize_part_number


_BATCHER = ContextVar("mouser_primary_batcher", default=None)


@contextmanager
def mouser_primary_batches():
    """Coalesce concurrent primary exact searches within one BOM only."""
    enabled = os.getenv("CADIVOR_MOUSER_BATCH_ENABLED", "1") == "1"
    token = _BATCHER.set(MouserPrimaryBatcher() if enabled else None)
    try:
        yield
    finally:
        _BATCHER.reset(token)


class MouserPrimaryBatcher:
    def __init__(self):
        self.condition = threading.Condition()
        self.pending = []

    def lookup(self, mpn, manufacturer):
        # Pipe is the API delimiter. Keep invalid/unsupported inputs on the
        # existing single-part path without altering the submitted identity.
        if not 3 <= len(mpn) <= 40 or "|" in mpn:
            return _search_mouser_single(mpn, manufacturer=manufacturer)
        future = Future()
        with self.condition:
            while len(self.pending) >= 10:
                self.condition.wait()
            self.pending.append((mpn, manufacturer, future))
            leader = len(self.pending) == 1
            self.condition.notify_all()
            if leader:
                deadline = time.monotonic() + 0.08
                while len(self.pending) < 10 and time.monotonic() < deadline:
                    self.condition.wait(max(0, deadline - time.monotonic()))
                batch, self.pending = self.pending, []
                self.condition.notify_all()
        if leader:
            try:
                payload = {"SearchByPartRequest": {
                    "mouserPartNumber": "|".join(item[0] for item in batch),
                    "partSearchOptions": "Exact",
                }}
                parts, failed = _mouser_search_parts("partnumber", payload, get_secret("MOUSER_API_KEY", required=True))
                if failed:
                    raise RuntimeError("Mouser batch search did not return a usable response.")
                for number, maker, pending in batch:
                    key = normalize_part_number(number)
                    exact_rows = [p for p in parts if any(
                        str(p.get(field) or "").strip().casefold() == number.casefold()
                        for field in ("ManufacturerPartNumber", "MouserPartNumber")
                    )]
                    makers = {str(p.get("Manufacturer") or "").strip().casefold() for p in exact_rows}
                    match = _exact_mouser_part(exact_rows, key, manufacturer=maker)
                    if not maker and len(makers) > 1:
                        match = None
                    # A full response may be truncated. Only an individual
                    # exact query can establish a missing match in that case.
                    if not match and len(parts) >= 50:
                        pending.set_result(_search_mouser_single(number, manufacturer=maker))
                    elif match:
                        pending.set_result({**normalize_mouser_part(match), "retrieved_at": _utc_now_iso()})
                    else:
                        pending.set_result(default_part_result())
            except Exception as exc:
                for _, _, pending in batch:
                    if not pending.done():
                        pending.set_exception(exc)
        try:
            return future.result()
        except Exception as exc:
            response = getattr(exc, "response", None)
            if int(getattr(response, "status_code", 0) or 0) in {429, 503}:
                # Every member of a failed batch must be eligible for recovery.
                telemetry.event("Mouser", "lookup_local_queue")
            raise


def search_mouser_by_part_number(part_number: str, *, manufacturer: str = "") -> dict:
    number = str(part_number or "").strip()
    batcher = _BATCHER.get()
    if batcher is not None and primary_query_only() and number:
        return batcher.lookup(number, manufacturer)
    return _search_mouser_single(number, manufacturer=manufacturer)


def _search_mouser_single(part_number: str, *, manufacturer: str = "") -> dict:
    requested_key = normalize_part_number(str(part_number or "").strip())
    if not requested_key:
        return default_part_result()
    api_key = get_secret("MOUSER_API_KEY", required=True)

    part_number_payload = {
        "SearchByPartRequest": {
            "mouserPartNumber": str(part_number or "").strip(),
            "partSearchOptions": "Exact",
        }
    }
    parts, exact_errors = _mouser_search_parts(
        "partnumber", part_number_payload, api_key
    )
    exact_part = _exact_mouser_part(parts, requested_key, manufacturer=manufacturer)
    if exact_part:
        normalized = normalize_mouser_part(exact_part)
        normalized["retrieved_at"] = _utc_now_iso()
        return normalized

    if primary_query_only():
        if exact_errors:
            raise RuntimeError("Mouser exact search did not return a usable response.")
        return default_part_result()

    # SearchByPart is useful when the query is already a Mouser order number,
    # but some MPNs (including DHT11) are indexed only by the keyword endpoint.
    # Keep the same strict MPN validation after this broader search so a family
    # neighbor can never lend its stock, lifecycle, or datasheet to this part.
    keyword_payload = {
        "SearchByKeywordRequest": {
            "keyword": str(part_number or "").strip(),
            "records": 50,
            "startingRecord": 0,
        }
    }
    keyword_parts, keyword_errors = _mouser_search_parts(
        "keyword", keyword_payload, api_key
    )
    exact_part = _exact_mouser_part(keyword_parts, requested_key, manufacturer=manufacturer)
    if exact_part:
        normalized = normalize_mouser_part(exact_part)
        normalized["retrieved_at"] = _utc_now_iso()
        return normalized

    if exact_errors or keyword_errors:
        raise RuntimeError("Mouser did not return a usable search response.")
    return default_part_result()


def search_mouser_catalog_candidates(
    part_number: str,
    *,
    limit: int = 12,
    include_family_search: bool = True,
) -> list[dict]:
    """Return Mouser catalog leads without implying a substitute relationship.

    The full query can reveal package/order-code variants; an optional short
    family query broadens discovery. Every result remains a catalog match and
    must pass the normal engineering comparison before approval.
    """
    requested = str(part_number or "").strip()
    if not requested:
        return []
    api_key = get_secret("MOUSER_API_KEY", required=True)
    family = _catalog_family_search_term(requested) if include_family_search else ""
    terms = [requested]
    if family and family.casefold() != requested.casefold():
        terms.append(family)

    candidates: list[dict] = []
    seen: set[str] = set()
    had_error = False
    retrieved_at = _utc_now_iso()
    for term in terms:
        payload = {
            "SearchByKeywordRequest": {
                "keyword": term,
                "records": max(1, min(int(limit), 25)),
                "startingRecord": 0,
            }
        }
        parts, failed = _mouser_search_parts("keyword", payload, api_key)
        had_error = had_error or failed
        for part in parts:
            mpn = str(part.get("ManufacturerPartNumber") or "").strip()
            key = normalize_part_number(mpn)
            if not mpn or not key or key == normalize_part_number(requested) or key in seen:
                continue
            seen.add(key)
            normalized = normalize_mouser_part(part)
            category = _mouser_category_text(part)
            candidates.append({
                **normalized,
                "source": "Mouser",
                "evidence_type": "Distributor family search match" if family and term.casefold() == family.casefold() else "Distributor catalog match",
                "discovery_scope": "family_search" if family and term.casefold() == family.casefold() else "catalog_search",
                "discovery_query": term,
                "primary_category": category,
                "manufacturer_part_number": mpn,
                "retrieval_status": "ok",
                "retrieved_at": retrieved_at,
                "substitute_type": "Similar",
                "supplier_relationship_evidence": [],
            })
    if had_error and not candidates:
        raise RuntimeError("Mouser catalog candidate search did not return a usable response.")
    return candidates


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


def _mouser_category_text(part: dict) -> str:
    values = []
    for key in ("PrimaryCategory", "ProductCategory", "Category", "CategoryName"):
        value = part.get(key)
        if isinstance(value, dict):
            value = value.get("Name") or value.get("CategoryName") or value.get("DisplayName")
        if isinstance(value, (list, tuple)):
            values.extend(str(item).strip() for item in value if str(item).strip())
        elif value:
            values.append(str(value).strip())
    return " / ".join(dict.fromkeys(value for value in values if value))


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _mouser_search_parts(
    endpoint: str,
    payload: dict,
    api_key: str,
) -> tuple[list[dict], bool]:
    """Return catalog rows and whether the distributor request failed."""
    url = f"https://api.mouser.com/api/v1/search/{endpoint}?apiKey={api_key}"
    try:
        response = supplier_http_request("Mouser", requests.post, url, json=payload, timeout=15)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        from integrations.supplier_request_manager import SupplierLocalDeferred
        if isinstance(exc, SupplierLocalDeferred):
            if primary_query_only() or telemetry.capturing_deferrals():
                raise
            return [], True
        # The shared supplier lookup layer owns 429/503 backoff. Preserve those
        # HTTP failures so it can retry instead of treating them as empty search.
        response = getattr(exc, "response", None)
        if int(getattr(response, "status_code", 0) or 0) in {429, 503}:
            # The shared HTTP layer has already set the provider backoff.
            # Mark this identity for recovery, including the last batch.
            telemetry.event("Mouser", "locally_deferred")
            raise
        # A rejected part-number mode should not prevent the keyword lookup.
        return [], True

    if not isinstance(data, dict):
        return [], True
    search_results = data.get("SearchResults") or {}
    if not isinstance(search_results, dict):
        return [], True
    parts = [
        row for row in (search_results.get("Parts") or [])
        if isinstance(row, dict)
    ]
    errors = data.get("Errors") or []
    return parts, bool(errors and not parts)


def _exact_mouser_part(
    parts: list[dict], requested_key: str, *, manufacturer: str = ""
) -> dict | None:
    if not requested_key:
        return None
    for field in ("ManufacturerPartNumber", "MouserPartNumber"):
        for part in parts:
            if not isinstance(part, dict):
                continue
            returned_key = normalize_part_number(
                str(part.get(field) or "").strip()
            )
            if returned_key and returned_key == requested_key:
                if manufacturer:
                    from apps.api.manufacturer_identity import manufacturers_match
                    if not manufacturers_match(manufacturer, part.get("Manufacturer"),
                                               mpn=str(part.get("ManufacturerPartNumber") or "")):
                        continue
                return part
    return None


def normalize_mouser_part(part: dict) -> dict:
    availability = part.get("Availability", "")
    stock_total = extract_stock_number(availability)

    package = extract_mouser_attribute(
        part,
        ["Package / Case", "Package", "Supplier Device Package"],
    )

    if not package:
        package = extract_package_from_text(part.get("Description", ""))

    mounting_style = extract_mouser_attribute(
        part,
        ["Mounting Style", "Mounting Type"],
    )

    pin_count_text = extract_mouser_attribute(
        part,
        [
            "Number of Pins",
            "Pin Count",
            "Number of Terminations",
            "Number of Balls",
            "Ball Count",
        ],
    )
    pin_count = resolve_pin_count(
        explicit_count_text=pin_count_text,
        package_text=package,
    )

    voltage_text = extract_mouser_attribute(
        part,
        [
            "Supply Voltage",
            "Operating Supply Voltage",
            "Operating Voltage",
            "Voltage - Supply",
            "Vcc",
        ],
    )

    supply_voltage_min, supply_voltage_max = extract_voltage_limits(voltage_text)

    description = part.get("Description", "")
    architecture = infer_architecture_from_description(description)
    channel_count = infer_channel_count_from_description(description)

    bandwidth_text = extract_mouser_attribute(
        part,
        ["Gain Bandwidth Product", "Bandwidth", "GBW"],
    )
    bandwidth_mhz = extract_frequency_mhz(bandwidth_text)

    slew_rate_text = extract_mouser_attribute(part, ["Slew Rate"])
    slew_rate_v_us = extract_slew_rate_v_us(slew_rate_text)

    input_offset_text = extract_mouser_attribute(
        part,
        ["Input Offset Voltage", "Voltage - Input Offset"],
    )
    input_offset_mv = extract_voltage_mv(input_offset_text)

    input_bias_text = extract_mouser_attribute(
        part,
        ["Input Bias Current", "Current - Input Bias"],
    )
    input_bias_na = extract_current_na(input_bias_text)

    quiescent_current_text = extract_mouser_attribute(
        part,
        ["Supply Current", "Current - Supply", "Quiescent Current"],
    )
    quiescent_current_ma = extract_current_ma(quiescent_current_text)

    gbw_mhz = None

    from src.component_family_profiles import mouser_parametric_map

    parametric = {}
    skip_keys = {
        "package",
        "pin_count",
        "mounting_style",
        "voltage_range",
        "lifecycle_status",
    }
    for key, names in mouser_parametric_map().items():
        if key in skip_keys:
            continue
        value = extract_mouser_attribute(part, names)
        if value:
            parametric[key] = value
    temperature_range = extract_mouser_attribute(
        part, ["Operating Temperature", "Temperature Range"]
    )
    if temperature_range:
        parametric.setdefault("temperature_range", temperature_range)

    normalized = {
        "lifecycle_status": infer_lifecycle_status(part),
        "stock_total": stock_total,
        "unit_price": extract_mouser_price(part),
        "currency": _mouser_recorded_currency(part),
        "unit_price_currency": _mouser_recorded_currency(part),
        "price_breaks": price_breaks_from_payload(part.get("PriceBreaks")),
        "supplier_count": 1,
        "lead_time_weeks": extract_mouser_lead_time_weeks(part),
        "has_alternates": False,
        "source": "Mouser",
        "manufacturer": part.get("Manufacturer", ""),
        "description": description,
        "architecture": architecture,
        "mouser_part_number": part.get("MouserPartNumber", ""),
        "manufacturer_part_number": part.get("ManufacturerPartNumber", ""),
        "product_detail_url": part.get("ProductDetailUrl", ""),
        "image_url": normalize_supplier_image_url(
            part.get("ImagePath") or part.get("ImageURL") or part.get("ImageUrl"),
            provider="Mouser",
        ),
        "datasheet_url": part.get("DataSheetUrl", ""),
        "package": package,
        "pin_count": pin_count,
        "mounting_style": mounting_style,
        "channel_count": channel_count,
        "voltage_range": voltage_text,
        "supply_voltage_min": supply_voltage_min,
        "supply_voltage_max": supply_voltage_max,
        "bandwidth_mhz": bandwidth_mhz,
        "slew_rate_v_us": slew_rate_v_us,
        "input_offset_mv": input_offset_mv,
        "input_bias_na": input_bias_na,
        "quiescent_current_ma": quiescent_current_ma,
        "gbw_mhz": gbw_mhz,
        **parametric,
    }
    from integrations.compliance_evidence import build_supplier_compliance_evidence

    normalized["compliance_evidence"] = build_supplier_compliance_evidence(
        source="Mouser",
        product=part,
        product_url=normalized.get("product_detail_url") or "",
        manufacturer=str(part.get("Manufacturer") or ""),
        mpn=str(part.get("ManufacturerPartNumber") or ""),
    )
    return normalized


def default_part_result() -> dict:
    return {
        "lifecycle_status": "Unknown",
        "stock_total": None,
        "unit_price": None,
        "supplier_count": 0,
        "lead_time_weeks": None,
        "has_alternates": False,
        "source": "Mouser",
        "manufacturer": "",
        "description": "",
        "mouser_part_number": "",
        "manufacturer_part_number": "",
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
        "input_offset_mv": None,
        "input_bias_na": None,
        "quiescent_current_ma": None,
        "gbw_mhz": None,
    }


def extract_mouser_attribute(part: dict, target_names: list) -> str:
    """Extract a Mouser attribute using exact match, then longest safe alias."""
    attributes = part.get("ProductAttributes", []) or []
    normalized_targets = [str(target or "").strip() for target in target_names if str(target or "").strip()]
    if not normalized_targets:
        return ""

    for target in normalized_targets:
        target_key = target.casefold()
        for attribute in attributes:
            name = str(attribute.get("AttributeName", "")).strip()
            if name.casefold() == target_key:
                return str(attribute.get("AttributeValue", "")).strip()

    generic = {"type", "function", "series", "family", "technology"}
    best_value = ""
    best_score = 0
    for attribute in attributes:
        name = str(attribute.get("AttributeName", "")).strip()
        name_key = name.casefold()
        value = str(attribute.get("AttributeValue", "")).strip()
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

def extract_voltage_limits(voltage_text: str):
    text = str(voltage_text or "").lower().replace(" ", "")

    matches = re.findall(r"(\d+(?:\.\d+)?)v", text)

    if len(matches) >= 2:
        return float(matches[0]), float(matches[1])

    if len(matches) == 1:
        value = float(matches[0])
        return value, value

    return None, None


def extract_stock_number(availability: str) -> int | None:
    """Return on-hand stock only when Mouser text explicitly reports it."""
    return parse_stock_total(availability)


def extract_mouser_lead_time_weeks(part: dict) -> int | float | None:
    """Parse Mouser's explicit product lead-time field into weeks.

    Mouser reports this at the product level, so it applies to the listing's
    price tiers. Unknown units and ranges remain unknown instead of being
    guessed.
    """
    if not isinstance(part, dict):
        return None
    raw = next(
        (
            part.get(key)
            for key in (
                "LeadTime",
                "Lead Time",
                "lead_time",
                "leadTime",
                "FactoryLeadTime",
                "Factory Lead Time",
            )
            if part.get(key) not in (None, "")
        ),
        None,
    )
    text = " ".join(str(raw or "").strip().split())
    if not text or re.search(r"\d+(?:\.\d+)?\s*(?:-|–|to)\s*\d+(?:\.\d+)?", text, re.IGNORECASE):
        return None
    match = re.search(
        r"(?<![\d.])(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>weeks?|wks?|wk|days?|d)\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    try:
        amount = float(match.group("amount"))
    except (TypeError, ValueError):
        return None
    weeks = amount / 7 if match.group("unit").lower().startswith("d") else amount
    if weeks <= 0:
        return None
    return int(weeks) if weeks.is_integer() else weeks


def extract_mouser_price(part: dict) -> float | None:
    """First price-break unit price, or ``None`` when Mouser supplied none.

    Missing / unparsable / non-positive values are never coerced to ``0.0``.
    """
    price_breaks = part.get("PriceBreaks") if isinstance(part, dict) else None
    if not isinstance(price_breaks, list) or not price_breaks:
        return None
    first_break = price_breaks[0]
    if not isinstance(first_break, dict):
        return None
    return price_number(first_break.get("Price", ""))


def _mouser_recorded_currency(part: dict) -> str:
    """Return the currency attached to the selected (first) Mouser price break."""
    price_breaks = part.get("PriceBreaks") or []
    if not isinstance(price_breaks, list) or not price_breaks:
        return ""
    first_break = price_breaks[0]
    if not isinstance(first_break, dict):
        return ""
    return str(first_break.get("Currency") or first_break.get("currency") or "").strip()


def infer_lifecycle_status(part: dict) -> str:
    lifecycle = lifecycle_label(part.get("LifecycleStatus"))
    if lifecycle:
        return lifecycle

    description = str(part.get("Description", "")).lower()
    availability = str(part.get("Availability", "")).lower()
    suggested_replacement = str(part.get("SuggestedReplacement", "")).lower()

    if "obsolete" in description or "obsolete" in availability:
        return "Obsolete"

    if "not recommended" in description or "nrnd" in description:
        return "NRND"

    if suggested_replacement:
        return "Replacement Suggested"

    # Product listing and on-hand stock do not establish manufacturer lifecycle.
    return "Unknown"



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

def extract_frequency_mhz(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*MHz",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*kHz",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) / 1000

    return None

def extract_slew_rate_v_us(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*V\s*/\s*(?:µ|u)s",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    return None

def extract_voltage_mv(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*mV",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*µV",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) / 1000

    return None

def extract_current_na(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*nA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:µ|u)A",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) * 1000

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*mA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) * 1_000_000

    return None

def extract_current_ma(text: str):
    text = str(text or "")

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*mA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1))

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:µ|u)A",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) / 1000

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*nA",
        text,
        re.IGNORECASE,
    )

    if match:
        return float(match.group(1)) / 1_000_000

    return None
