from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from integrations import supplier_telemetry as telemetry
from integrations.supplier_request_manager import (
    _PRIMARY_EXACT as _PRIMARY_QUERY_ONLY,
    primary_query_only,
    supplier_primary_query_only,
)
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
import re
import threading
import time
import random

from integrations.pin_count import sanitize_stored_pin_count
from integrations.stock_coercion import parse_stock_total
from integrations.provider_health import (
    PROVIDER_AVAILABLE,
    PROVIDER_ERROR,
    PROVIDER_NOT_CONFIGURED,
    PROVIDER_PART_NOT_FOUND,
    classify_provider_exception,
    sanitize_provider_message,
    summarize_provider_health,
)
from integrations.mouser_client import search_mouser_by_part_number
try:
    from integrations.mouser_client import search_mouser_catalog_candidates
except ImportError:
    def search_mouser_catalog_candidates(
        part_number,
        *,
        limit=12,
        include_family_search=True,
    ):
        return []
from integrations.digikey_client import search_digikey_by_part_number
try:
    from integrations.digikey_client import (
        search_digikey_catalog_candidates,
        search_digikey_substitutions,
    )
except ImportError:
    def search_digikey_substitutions(part_number: str) -> list[dict]:
        return []

    def search_digikey_catalog_candidates(
        part_number: str,
        *,
        include_family_search: bool = True,
        additional_search_terms: list[str] | None = None,
    ) -> list[dict]:
        return []
from src.alternative_classification import (
    is_non_component_catalog_candidate,
    merge_discovery_candidates,
    utc_now_iso,
)
from src.secrets import get_secret
from src.part_images import normalize_supplier_image_url
from src.normalizer import normalize_part_number

_MOUSER_PREFETCH = ContextVar("mouser_bom_prefetch", default=None)


def _mouser_identity(part_number, manufacturer):
    return (str(part_number or "").strip().casefold(), str(manufacturer or "").strip().casefold())


@contextmanager
def mouser_prefetch_scope(results):
    """Keep exact results only for the duration of this BOM analysis."""
    token = _MOUSER_PREFETCH.set(results)
    try:
        yield
    finally:
        _MOUSER_PREFETCH.reset(token)


def _measured_supplier_lookup(name, lookup, part_number, request_id, manufacturer, retry_limit):
    telemetry.event(name, "lookup_started")
    result = _safe_supplier_lookup(name, lookup, part_number, request_id, manufacturer, retry_limit)
    telemetry.event(name, "lookup_" + str(result.get("provider_status") or "UNKNOWN").lower())
    if result.get("local_deferral_reason") == "cooldown":
        telemetry.event(name, "lookup_local_cooldown")
    elif result.get("local_deferral_reason"):
        telemetry.event(name, "lookup_local_queue")
    return result


def prefetch_mouser_primary(part_number, manufacturer="", *, force_refresh=False):
    """Run the same authorized exact lookup before other BOM providers."""
    from integrations.supplier_diagnostics import resolve_supplier_diagnostic_request_id
    from integrations.supplier_request_manager import supplier_cache_bypass

    lookup = _supplier_lookup_callable("Mouser")
    if lookup is None or not str(part_number or "").strip():
        return None
    with supplier_primary_query_only(), (supplier_cache_bypass() if force_refresh else nullcontext()):
        with telemetry.capture_deferrals() as reasons:
            result = _measured_supplier_lookup(
                "Mouser", lookup, part_number, resolve_supplier_diagnostic_request_id(), manufacturer, 0
            )
    return _mouser_identity(part_number, manufacturer), (result, tuple(reasons))


# Supplier lookups fan out across BOM rows and providers. Keep a process-wide
# cap plus per-provider caps so BOM checks can finish promptly without creating
# an unbounded burst against any single distributor.
_SUPPLIER_REQUEST_LIMIT = threading.BoundedSemaphore(8)
_SUPPLIER_PROVIDER_LIMITS = {
    "digikey": threading.BoundedSemaphore(2),
    "mouser": threading.BoundedSemaphore(2),
    "newark": threading.BoundedSemaphore(2),
    "nexarsupply": threading.BoundedSemaphore(2),
}
_SUPPLIER_RETRY_LIMIT = 3


def _retryable_supplier_status(value: object) -> tuple[int | None, object | None]:
    response = getattr(value, "response", None)
    status = getattr(response, "status_code", None) or getattr(value, "status_code", None)
    headers = getattr(response, "headers", None)
    if isinstance(value, dict):
        status = status or value.get("status_code") or value.get("http_status")
        headers = value.get("headers") or headers
        if not status:
            match = re.search(r"\b(429|503)\b", str(value.get("error") or ""))
            status = int(match.group(1)) if match else None
    try:
        status_code = int(status) if status is not None else None
    except (TypeError, ValueError):
        status_code = None
    if status_code not in {429, 500, 502, 503, 504}:
        cause = getattr(value, "cause", None)
        if cause is not None and cause is not value:
            return _retryable_supplier_status(cause)
    return (status_code if status_code in {429, 500, 502, 503, 504} else None), headers


def _supplier_retry_delay(retry_index: int, headers: object | None) -> float:
    retry_after = ""
    if callable(getattr(headers, "get", None)):
        retry_after = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
    delay = None
    if retry_after:
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = None
    if delay is None:
        delay = random.uniform(0.5, 1.5) * 0.75 * (2 ** retry_index)
    # Honor a provider's Retry-After window when it is reasonable, and bound
    # malformed or extreme values so one request cannot stall an entire BOM.
    return max(0.0, min(60.0, delay))


def call_supplier_with_retry(
    lookup_func,
    *args,
    retry_limit: int | None = None,
    provider_name: str = "",
    cache_operation: bool = False,
    **kwargs,
):
    """Run a supplier API operation under the shared concurrency and retry policy.

    Bulk BOM analysis can set retry_limit=0 so a provider 429 or timeout is
    recorded as unavailable instead of holding the whole report in backoff.
    Other callers keep the established retry policy.
    """
    if cache_operation:
        from integrations.supplier_request_manager import cached_supplier_operation
        def valid_candidates(result):
            return (isinstance(result, list) and bool(result)
                    and all(isinstance(row, dict) and not row.get("error")
                            and row.get("status_code") not in (429, 500, 502, 503, 504)
                            and row.get("http_status") not in (429, 500, 502, 503, 504)
                            and row.get("provider_status") in (None, PROVIDER_AVAILABLE)
                            for row in result))
        return cached_supplier_operation(
            provider_name, "discovery:" + getattr(lookup_func, "__module__", "") + "." +
            getattr(lookup_func, "__qualname__", getattr(lookup_func, "__name__", "lookup")),
            [args, kwargs],
            lambda: call_supplier_with_retry(
                lookup_func, *args, retry_limit=retry_limit, provider_name=provider_name, **kwargs
            ),
            valid_candidates,
        )
    max_retries = (
        _SUPPLIER_RETRY_LIMIT
        if retry_limit is None
        else max(0, min(_SUPPLIER_RETRY_LIMIT, int(retry_limit)))
    )
    provider_key = re.sub(r"[^a-z0-9]+", "", str(provider_name or "").casefold())
    provider_limit = _SUPPLIER_PROVIDER_LIMITS.get(provider_key)
    from integrations.supplier_request_manager import supplier_seconds_remaining, supplier_slot
    for retry_index in range(max_retries + 1):
        try:
            if provider_limit is None:
                with supplier_slot(_SUPPLIER_REQUEST_LIMIT):
                    result = lookup_func(*args, **kwargs)
            else:
                with supplier_slot(provider_limit):
                    with supplier_slot(_SUPPLIER_REQUEST_LIMIT):
                        result = lookup_func(*args, **kwargs)
        except Exception as exc:
            status, headers = _retryable_supplier_status(exc)
            try:
                from requests.exceptions import Timeout as RequestsTimeout
                timed_out = isinstance(exc, (TimeoutError, RequestsTimeout))
            except ImportError:
                timed_out = isinstance(exc, TimeoutError)
            # The HTTP layer already records a shared cooldown on timeouts.
            # Retrying here would replace the original timeout with a pacing
            # error and misreport the provider as rate limited.
            if timed_out:
                raise
            delay = _supplier_retry_delay(retry_index, headers)
            if (status is None and not timed_out) or retry_index >= max_retries or delay > 8:
                raise
        else:
            status, headers = _retryable_supplier_status(result)
            delay = _supplier_retry_delay(retry_index, headers)
            if status is None or retry_index >= max_retries or delay > 8:
                return result
        # Release concurrency slots before backoff. Long Retry-After windows
        # are recorded by the HTTP layer and surfaced without holding a worker.
        remaining = supplier_seconds_remaining()
        if remaining is not None and delay >= remaining:
            raise TimeoutError("Supplier discovery time budget exceeded during retry")
        time.sleep(delay)

try:
    from integrations.newark_client import search_newark_by_part_number
    try:
        from integrations.newark_client import search_newark_catalog_candidates
    except ImportError:
        def search_newark_catalog_candidates(
            part_number,
            *,
            limit=12,
            include_family_search=True,
        ):
            return []
except ImportError as newark_import_error:
    _newark_import_error = newark_import_error

    def search_newark_by_part_number(part_number):
        raise RuntimeError("Newark supplier integration could not be loaded.") from _newark_import_error

    def search_newark_catalog_candidates(
        part_number,
        *,
        limit=12,
        include_family_search=True,
    ):
        raise RuntimeError("Newark supplier integration could not be loaded.") from _newark_import_error

try:
    from integrations.nexar_client import search_nexar_by_part_number
except ImportError as nexar_import_error:
    _nexar_import_error = nexar_import_error

    def search_nexar_by_part_number(part_number):
        raise RuntimeError("Nexar Supply integration could not be loaded.") from _nexar_import_error


def _empty_supplier_result(source_name: str, *, provider_status: str, error: str = "") -> dict:
    return {
        "source": source_name,
        "provider_status": provider_status,
        "error": error,
        "lifecycle_status": "Unknown",
        "stock_total": None,
        "supplier_count": None,
        "lead_time_weeks": None,
        "unit_price": 0.0,
        "has_alternates": False,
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
        "voltage_range": "",
        "architecture": "",
        "channel_count": 0,
        "supply_voltage_min": None,
        "supply_voltage_max": None,
        "bandwidth_mhz": None,
        "slew_rate_v_us": None,
    }


def _supplier_result_matches_request(source_name: str, requested: str, result: dict) -> bool:
    """Reject ranked/fuzzy results unless the returned identity matches the BOM MPN.

    Supplier-specific order numbers remain valid when the user entered that
    distributor number. A neighboring catalog result must never lend its stock
    or lifecycle status to the requested component.
    """
    requested_key = normalize_part_number(str(requested or "").strip())
    if not requested_key:
        return False
    returned_mpn = normalize_part_number(str(result.get("manufacturer_part_number") or "").strip())
    if returned_mpn and returned_mpn == requested_key:
        return True
    distributor_fields = {
        "DigiKey": ("digikey_part_number", "order_part_number"),
        "Mouser": ("mouser_part_number",),
        "Newark": ("newark_part_number", "element14_part_number"),
    }.get(str(source_name), ())
    return any(
        normalize_part_number(str(result.get(field) or "").strip()) == requested_key
        for field in distributor_fields
        if result.get(field)
    )


def _supplier_query_variants(part_number: object) -> tuple[str, ...]:
    """Try only case and separator formatting; never strip MPN suffixes.

    Distributors often index AMD flash order codes with a hyphen before the
    speed/package grade (AM29F010B-70EC). When the BOM omits that hyphen,
    retry the hyphenated form so exact identity can still resolve.
    """
    import re

    raw = str(part_number or "").strip()
    variants: list[str] = []

    def _add(value: object) -> None:
        candidate = str(value or "").strip()
        if candidate and candidate not in variants:
            variants.append(candidate)

    _add(raw)
    _add(raw.upper())
    compact = normalize_part_number(raw)
    _add(compact)
    if compact and "-" not in raw:
        # AM29F010B70EC → AM29F010B-70EC (speed/temp/package digit run).
        hyphenated = re.sub(
            r"([A-Za-z])(\d{2,}[A-Za-z]{0,4})$",
            r"\1-\2",
            compact,
            count=1,
        )
        _add(hyphenated)
        # IRF540N → IRF-540N style letter→digit boundary (first only).
        boundary = re.sub(r"([A-Za-z])(\d)", r"\1-\2", compact, count=1)
        _add(boundary)
    return tuple(variants)


def _canonical_lifecycle(status: object) -> str:
    text = " ".join(str(status or "").strip().casefold().replace("_", " ").split())
    if not text or text in {"unknown", "unverified", "n/a", "not available"}:
        return ""
    if any(term in text for term in ("obsolete", "end of life", "eol", "discontinued")):
        return "Obsolete"
    if "nrnd" in text or "not recommended" in text:
        return "NRND"
    if "replacement suggested" in text or "suggested replacement" in text:
        return "Replacement Suggested"
    if text in {"active", "in production", "production"}:
        return "Active"
    return str(status).strip()


def _resolve_lifecycle(results: list[dict]) -> tuple[str, list[dict], bool]:
    evidence = []
    for result in results:
        raw = str(result.get("lifecycle_status") or "").strip()
        canonical = _canonical_lifecycle(raw)
        if canonical:
            evidence.append({
                "source": str(result.get("source") or "Supplier"),
                "mpn": str(result.get("manufacturer_part_number") or ""),
                "product_url": str(result.get("product_detail_url") or ""),
                "status": raw,
                "normalized_status": canonical,
                "retrieved_at": result.get("retrieved_at"),
                "product_url": str(result.get("product_detail_url") or ""),
            })
    statuses = {row["normalized_status"] for row in evidence}
    if len(statuses) > 1:
        return "Conflicting supplier data", evidence, True
    if statuses:
        return next(iter(statuses)), evidence, False
    return "Unknown", evidence, False


def _invoke_supplier_lookup(
    lookup_func,
    part_number: str,
    *,
    source_name: str = "",
    manufacturer: str = "",
    retry_limit: int | None = None,
):
    """Call a supplier lookup, passing manufacturer only where supported.

    DigiKey workers run in a ThreadPoolExecutor, so manufacturer must be an
    explicit argument — ContextVar values from the parent thread do not apply.
    """
    requested_mfr = str(manufacturer or "").strip()

    def call_once():
        if requested_mfr and str(source_name or "") in {"DigiKey", "Mouser", "Newark"}:
            try:
                import inspect

                parameters = inspect.signature(lookup_func).parameters
            except (TypeError, ValueError):
                # Stubs / legacy callables may not expose an inspectable signature.
                try:
                    return lookup_func(part_number, manufacturer=requested_mfr)
                except TypeError:
                    # Older callables may only accept the part number.
                    pass
            else:
                accepts_kwargs = any(
                    parameter.kind is inspect.Parameter.VAR_KEYWORD
                    for parameter in parameters.values()
                )
                kwargs = {}
                if "manufacturer" in parameters or accepts_kwargs:
                    kwargs["manufacturer"] = requested_mfr
                if "preserve_manufacturer_mismatch" in parameters or accepts_kwargs:
                    # Retain an exact MPN under another brand for diagnostics only.
                    # _safe_supplier_lookup withholds its commercial evidence below.
                    kwargs["preserve_manufacturer_mismatch"] = True
                return lookup_func(part_number, **kwargs)
        return lookup_func(part_number)

    from integrations.supplier_request_manager import cached_supplier_lookup

    def valid(result):
        if requested_mfr:
            if not isinstance(result, dict):
                return False
            try:
                from apps.api.manufacturer_identity import manufacturers_match
                if not manufacturers_match(requested_mfr, result.get("manufacturer"), mpn=part_number):
                    return False
            except Exception:
                return False
        return (
            isinstance(result, dict)
            and not result.get("error")
            and result.get("stock_total") is not None
            and result.get("status_code") not in (429, 500, 502, 503, 504)
            and result.get("provider_status") in (None, PROVIDER_AVAILABLE)
            and bool(result.get("manufacturer_part_number"))
            and _supplier_result_matches_request(source_name, part_number, result)
        )

    return cached_supplier_lookup(
        source_name, part_number, requested_mfr,
        lambda: call_supplier_with_retry(
            call_once, retry_limit=retry_limit, provider_name=source_name,
        ),
        valid,
    )


def _safe_supplier_lookup(
    source_name,
    lookup_func,
    part_number,
    request_id: str = "",
    manufacturer: str = "",
    retry_limit: int | None = None,
):
    from integrations.supplier_diagnostics import (
        attach_supplier_diagnostic,
        resolve_supplier_diagnostic_request_id,
        log_supplier_diagnostic,
    )
    from src.performance_timing import (
        emit_timing,
        normalize_provider,
        supplier_outcome_from_status,
        timing_enabled,
    )
    import time as _time

    # Resolve once; do not mutate the process-wide AF request-id stack from worker
    # threads (concurrent set/reset would race). Pass the id explicitly to logs.
    resolved_request_id = resolve_supplier_diagnostic_request_id(request_id)
    requested_mfr = str(manufacturer or "").strip()

    started = _time.perf_counter() if timing_enabled() else None
    try:
        if lookup_func is None:
            result = _empty_supplier_result(
                source_name,
                provider_status=PROVIDER_NOT_CONFIGURED,
                error=f"{source_name} is not configured",
            )
            diagnostic = log_supplier_diagnostic(
                request_id=resolved_request_id,
                supplier=str(source_name),
                stage="lookup",
                provider_status=PROVIDER_NOT_CONFIGURED,
                error_message=result.get("error", ""),
            )
            attach_supplier_diagnostic(result, diagnostic)
            if started is not None:
                emit_timing(
                    "supplier.lookup",
                    duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                    outcome="unavailable",
                    provider=normalize_provider(source_name),
                    operation="lookup",
                )
            return result

        result = None
        last_nonmatching_result = None
        variants = (str(part_number or "").strip(),) if primary_query_only() else _supplier_query_variants(part_number)
        for query_variant in variants:
            candidate_result = _invoke_supplier_lookup(
                lookup_func,
                query_variant,
                source_name=str(source_name or ""),
                manufacturer=requested_mfr,
                retry_limit=retry_limit,
            )
            if not candidate_result:
                continue
            if candidate_result.get("error"):
                result = candidate_result
                break
            if _supplier_result_matches_request(
                source_name, part_number, candidate_result
            ):
                result = candidate_result
                break
            last_nonmatching_result = candidate_result
        if result is None:
            result = last_nonmatching_result

        if not result:
            result = _empty_supplier_result(
                source_name,
                provider_status=PROVIDER_ERROR,
                error=f"No response from {source_name}",
            )
            diagnostic = log_supplier_diagnostic(
                request_id=resolved_request_id,
                supplier=str(source_name),
                stage="lookup",
                provider_status=PROVIDER_ERROR,
                error_message=result.get("error", ""),
            )
            attach_supplier_diagnostic(result, diagnostic)
            if started is not None:
                emit_timing(
                    "supplier.lookup",
                    duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                    outcome="error",
                    provider=normalize_provider(source_name),
                    operation="lookup",
                )
            return result

        result["source"] = source_name
        result.setdefault("package", "")
        result.setdefault("pin_count", 0)
        result.setdefault("mounting_style", "")
        result.setdefault("image_url", "")
        result.setdefault("datasheet_url", "")
        result.setdefault("voltage_range", "")
        result.setdefault("architecture", "")
        result.setdefault("channel_count", 0)
        result.setdefault("supply_voltage_min", None)
        result.setdefault("supply_voltage_max", None)

        if result.get("error"):
            result["provider_status"] = PROVIDER_ERROR
            result["error"] = sanitize_provider_message(result.get("error"))
            diagnostic = log_supplier_diagnostic(
                request_id=resolved_request_id,
                supplier=str(source_name),
                stage="lookup",
                provider_status=PROVIDER_ERROR,
                error_message=result.get("error", ""),
            )
            attach_supplier_diagnostic(result, diagnostic)
            if started is not None:
                emit_timing(
                    "supplier.lookup",
                    duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                    outcome="error",
                    provider=normalize_provider(source_name),
                    operation="lookup",
                )
            return result

        if (
            not str(result.get("manufacturer_part_number") or "").strip()
            or not _supplier_result_matches_request(source_name, part_number, result)
        ):
            result = _empty_supplier_result(
                source_name,
                provider_status=PROVIDER_PART_NOT_FOUND,
            )
            result.pop("error", None)
            diagnostic = log_supplier_diagnostic(
                request_id=resolved_request_id,
                supplier=str(source_name),
                stage="lookup",
                provider_status=PROVIDER_PART_NOT_FOUND,
            )
            attach_supplier_diagnostic(result, diagnostic)
            if started is not None:
                emit_timing(
                    "supplier.lookup",
                    duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                    outcome="empty",
                    provider=normalize_provider(source_name),
                    operation="lookup",
                )
            return result

        # DigiKey brand constraint: reject a hit that does not match the
        # explicitly requested manufacturer (worker-thread safe).
        if requested_mfr and str(source_name or "") in {"DigiKey", "Mouser", "Newark", "Nexar Supply"}:
            result_mfr = str(result.get("manufacturer") or "").strip()
            brand_ok = False
            try:
                from apps.api.manufacturer_identity import manufacturers_match

                brand_ok = bool(
                    result_mfr
                    and manufacturers_match(
                        requested_mfr, result_mfr, mpn=part_number
                    )
                )
            except Exception:  # noqa: BLE001
                brand_ok = bool(
                    result_mfr
                    and result_mfr.casefold() == requested_mfr.casefold()
                )
            if not brand_ok:
                mismatch_listing_url = str(
                    result.get("product_detail_url") or result.get("url") or ""
                ).strip()
                result = _empty_supplier_result(
                    source_name,
                    provider_status=PROVIDER_PART_NOT_FOUND,
                )
                result["identity_mismatch"] = {
                    "requested_manufacturer": requested_mfr,
                    "supplier_manufacturer": result_mfr,
                    "mpn": str(part_number or "").strip(),
                    "listing_url": mismatch_listing_url,
                }
                result.pop("error", None)
                diagnostic = log_supplier_diagnostic(
                    request_id=resolved_request_id,
                    supplier=str(source_name),
                    stage="lookup",
                    provider_status=PROVIDER_PART_NOT_FOUND,
                    error_message=(
                        f"No {source_name} exact match for manufacturer {requested_mfr}"
                    ),
                )
                attach_supplier_diagnostic(result, diagnostic)
                if started is not None:
                    emit_timing(
                        "supplier.lookup",
                        duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                        outcome="empty",
                        provider=normalize_provider(source_name),
                        operation="lookup",
                    )
                return result

        result["provider_status"] = PROVIDER_AVAILABLE
        result.pop("error", None)
        result["stock_total"] = parse_stock_total(result.get("stock_total"))
        # Missing price stays explicit via ``unit_price_known``; legacy numeric
        # consumers keep 0.0 as a "no price" sentinel, never a real price.
        raw_price = result.get("unit_price")
        result["unit_price_known"] = isinstance(raw_price, (int, float)) and raw_price > 0
        if raw_price is None:
            result["unit_price"] = 0.0
        if not str(result.get("retrieved_at") or "").strip():
            result["retrieved_at"] = utc_now_iso()
        from integrations.compliance_evidence import stamp_supplier_compliance_evidence

        stamp_supplier_compliance_evidence(result, str(result.get("retrieved_at") or ""))
        if started is not None:
            emit_timing(
                "supplier.lookup",
                duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                outcome=supplier_outcome_from_status(PROVIDER_AVAILABLE),
                provider=normalize_provider(source_name),
                operation="lookup",
            )
        return result

    except Exception as error:
        provider_status = classify_provider_exception(error)
        safe_message = sanitize_provider_message(error)
        diagnostic = log_supplier_diagnostic(
            request_id=resolved_request_id,
            supplier=str(source_name),
            stage="lookup",
            provider_status=provider_status,
            error_message=safe_message,
            exception_type=type(error).__name__,
            error=error,
            subreason=str(getattr(error, "subreason", "") or ""),
        )
        if started is not None:
            emit_timing(
                "supplier.lookup",
                duration_ms=round((_time.perf_counter() - started) * 1000.0, 1),
                outcome=supplier_outcome_from_status(provider_status),
                provider=normalize_provider(source_name),
                operation="lookup",
            )

        result = _empty_supplier_result(
            source_name,
            provider_status=provider_status,
            error=safe_message,
        )
        from integrations.supplier_request_manager import SupplierLocalDeferred
        if isinstance(error, SupplierLocalDeferred):
            result["local_deferral_reason"] = error.reason
        attach_supplier_diagnostic(result, diagnostic)
        return result


def _supplier_lookup_callable(source_name: str):
    """Return a lookup callable only when the distributor credentials are configured."""
    configured = {
        "Mouser": ("MOUSER_API_KEY", search_mouser_by_part_number),
        "DigiKey": ("DIGIKEY_CLIENT_ID", search_digikey_by_part_number),
        "Newark": ("NEWARK_API_KEY", search_newark_by_part_number),
    }
    from integrations.supplier_capacity import current_scope
    from integrations.supplier_request_manager import live_preview_active
    if (source_name == "Mouser" and current_scope() and not live_preview_active()
        and os.getenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED") != "1"):
        return None
    if source_name == "Nexar Supply":
        if os.getenv("CADIVOR_NEXAR_SAAS_LICENSE_APPROVED") != "1":
            return None
        has_client_id = any(
            _provider_configured(name)
            for name in ("NEXAR_CLIENT_ID", "OCTOPART_CLIENT_ID")
        )
        has_client_secret = any(
            _provider_configured(name)
            for name in ("NEXAR_CLIENT_SECRET", "OCTOPART_CLIENT_SECRET")
        )
        return search_nexar_by_part_number if has_client_id and has_client_secret else None
    entry = configured.get(source_name)
    if not entry:
        return None
    secret_names, lookup_func = entry
    if isinstance(secret_names, str):
        secret_names = (secret_names,)
    if any(_provider_configured(name) for name in secret_names):
        return lookup_func
    return None


def _legacy_mpn_review_leads(
    part_number: str,
    supplier_results: list[dict],
) -> list[dict]:
    """Search curated related order codes as leads, never as original-part evidence."""
    from integrations.legacy_mpn_routes import legacy_mpn_route

    route = legacy_mpn_route(part_number)
    if route is None:
        return []
    source_status = {
        str(row.get("source") or ""): str(row.get("provider_status") or "")
        for row in supplier_results
        if isinstance(row, dict)
    }
    tasks = []
    for candidate_mpn in route.get("query_mpns") or ():
        for source_name in ("Mouser", "DigiKey", "Newark"):
            if source_status.get(source_name) != PROVIDER_PART_NOT_FOUND:
                continue
            lookup = _supplier_lookup_callable(source_name)
            if lookup is not None:
                tasks.append((source_name, lookup, str(candidate_mpn)))
    if not tasks:
        return []

    def search_review_candidate(source_name, lookup, query_mpn):
        try:
            result = call_supplier_with_retry(
                lookup,
                query_mpn,
                provider_name=source_name,
            )
        except Exception:
            return None
        if not isinstance(result, dict) or result.get("error"):
            return None
        returned_mpn = str(result.get("manufacturer_part_number") or "").strip()
        if not returned_mpn:
            return None
        if normalize_part_number(returned_mpn) != normalize_part_number(query_mpn):
            return None
        if normalize_part_number(returned_mpn) == normalize_part_number(part_number):
            return None
        return {
            "mpn": returned_mpn,
            "supplier": source_name,
            "manufacturer": str(result.get("manufacturer") or "").strip(),
            "product_url": str(result.get("product_detail_url") or "").strip(),
            "evidence_scope": "review_only_related_mpn",
            "retrieved_at": str(result.get("retrieved_at") or utc_now_iso()),
        }

    leads = []
    with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as executor:
        futures = [
            telemetry.submit(executor, search_review_candidate, source_name, lookup, query_mpn)
            for source_name, lookup, query_mpn in tasks
        ]
        for future in as_completed(futures):
            lead = future.result()
            if lead is not None:
                leads.append(lead)
    deduped = {}
    for lead in leads:
        key = (
            normalize_part_number(lead.get("mpn")),
            str(lead.get("supplier") or "").casefold(),
        )
        deduped[key] = lead
    return sorted(deduped.values(), key=lambda row: (row["mpn"], row["supplier"]))


def get_supplier_results(
    part_number,
    request_id: str = "",
    manufacturer: str = "",
    *,
    retry_limit: int | None = None,
    force_digikey: bool = False,
    risk_hint: str | None = None,
):
    from integrations.supplier_diagnostics import resolve_supplier_diagnostic_request_id

    resolved_request_id = resolve_supplier_diagnostic_request_id(request_id)
    requested_mfr = str(manufacturer or "").strip()
    suppliers = [
        ("Mouser", _supplier_lookup_callable("Mouser")),
        ("DigiKey", _supplier_lookup_callable("DigiKey")),
        ("Newark", _supplier_lookup_callable("Newark")),
        ("Nexar Supply", _supplier_lookup_callable("Nexar Supply")),
    ]

    def measured_lookup(source_name, lookup):
        return _measured_supplier_lookup(
            source_name, lookup, part_number, resolved_request_id, requested_mfr, retry_limit
        )

    # Exact lookups are ordered so the scarce DigiKey allowance is spent
    # only on missing or unresolved identities. Each adapter still applies
    # its shared pacing and budget controls.
    by_name = dict(suppliers)
    results = []
    for name in ("Mouser", "Newark"):
        prefetched = _MOUSER_PREFETCH.get() if name == "Mouser" else None
        key = _mouser_identity(part_number, requested_mfr)
        if prefetched is not None and key in prefetched:
            result, reasons = prefetched[key]
            telemetry.replay_deferrals(reasons)
            results.append(dict(result))
        elif by_name[name] is None:
            from integrations.supplier_capacity import current_scope
            restricted = name == "Mouser" and current_scope() and os.getenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED") != "1"
            results.append({"source": name, "provider_status": "SKIPPED_BY_POLICY" if restricted else "NOT_CONFIGURED",
                            "stock_total": None, "unit_price": None})
        else:
            results.append(measured_lookup(name, by_name[name]))
    if force_digikey or _needs_digikey_target(results, part_number, requested_mfr, risk_hint):
        results.append(measured_lookup("DigiKey", by_name["DigiKey"]))
    else:
        telemetry.event("DigiKey", "lookup_skipped_by_policy")
        results.append({"source": "DigiKey", "provider_status": "SKIPPED_BY_POLICY",
                        "skip_reason": "Exact distributor evidence covers the requested fields",
                        "stock_total": None, "unit_price": None})
    if by_name["Nexar Supply"] is not None:
        results.append(measured_lookup("Nexar Supply", by_name["Nexar Supply"]))
    return results


def _needs_digikey_target(results, part_number, requested_manufacturer, risk_hint=None):
    """Only exact, identity-matched evidence can satisfy the routing guard."""
    from apps.api.manufacturer_identity import manufacturers_match

    def exact(value):
        return str(value or "").strip().casefold()

    wanted = exact(part_number)
    valid = []
    for row in results:
        if not isinstance(row, dict) or row.get("provider_status") != PROVIDER_AVAILABLE or row.get("error"):
            continue
        maker = str(row.get("manufacturer") or "").strip()
        if (not wanted or exact(row.get("manufacturer_part_number")) != wanted or not maker
            or not row.get("retrieved_at")
            or (requested_manufacturer and not manufacturers_match(requested_manufacturer, maker, mpn=part_number))):
            continue
        valid.append(row)
    if not valid:
        return True
    # Ambiguous manufacturer identities cannot be combined into coverage.
    if any(not manufacturers_match(valid[0]["manufacturer"], row["manufacturer"], mpn=part_number)
           for row in valid[1:]):
        return True
    lifecycle = {_canonical_lifecycle(row.get("lifecycle_status")) for row in valid} - {""}
    # A known obsolete or NRND part is still verified. Conflicting or
    # unrecognized lifecycle evidence needs an independent lookup.
    return len(lifecycle) != 1 or not lifecycle <= {"Active", "NRND", "Obsolete", "Replacement Suggested"}


def _two_verified_active_offers(results, part_number, requested_manufacturer):
    """Require independent, exact and commercially usable evidence from both sources."""
    import math
    from apps.api.manufacturer_identity import manufacturers_match

    def exact(value):
        return "".join(str(value or "").split()).casefold()

    wanted = exact(part_number)
    if not wanted:
        return False
    offers = {row.get("source"): row for row in results if isinstance(row, dict)}
    if set(offers) != {"Mouser", "DigiKey"}:
        return False
    makers = []
    for row in offers.values():
        maker = str(row.get("manufacturer") or "").strip()
        price, stock = row.get("unit_price"), parse_stock_total(row.get("stock_total"))
        if (row.get("provider_status") != PROVIDER_AVAILABLE or row.get("error")
            or exact(row.get("manufacturer_part_number")) != wanted
            or _canonical_lifecycle(row.get("lifecycle_status")) != "Active"
            or not maker or not str(row.get("retrieved_at") or "").strip()
            or isinstance(price, bool) or not isinstance(price, (int, float))
            or not math.isfinite(price) or price <= 0 or stock is None):
            return False
        if requested_manufacturer and not manufacturers_match(requested_manufacturer, maker, mpn=part_number):
            return False
        makers.append(maker)
    return bool(manufacturers_match(makers[0], makers[1], mpn=part_number))


def get_first_exact_supplier_result(part_number: str, request_id: str = "") -> dict:
    """Return the first exact-MPN supplier record that includes a datasheet.

    Review packets need only identity-safe source evidence. Waiting for every
    configured distributor made the review action wait for the slowest API,
    even after one supplier had already returned the requested part and its
    datasheet. Prefer that complete exact result as soon as it arrives. If no
    supplier provides a datasheet, return the best exact-MPN record after all
    suppliers finish so the caller can report that documentation is missing.
    """
    from integrations.supplier_diagnostics import (
        resolve_supplier_diagnostic_request_id,
    )

    requested = normalize_part_number(str(part_number or "").strip())
    if not requested:
        return {}

    resolved_request_id = resolve_supplier_diagnostic_request_id(request_id)
    suppliers = [
        ("Mouser", _supplier_lookup_callable("Mouser")),
        ("DigiKey", _supplier_lookup_callable("DigiKey")),
        ("Newark", _supplier_lookup_callable("Newark")),
        ("Nexar Supply", _supplier_lookup_callable("Nexar Supply")),
    ]
    executor = ThreadPoolExecutor(max_workers=len(suppliers))
    futures = {
        telemetry.submit(
            executor, _safe_supplier_lookup,
            source_name,
            lookup_func,
            part_number,
            resolved_request_id,
            "",
        ): source_name
        for source_name, lookup_func in suppliers
    }
    exact_results = []
    returned_early = False
    try:
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception:
                continue
            if not isinstance(result, dict):
                continue
            if result.get("provider_status") != PROVIDER_AVAILABLE:
                continue
            returned_mpn = normalize_part_number(
                str(result.get("manufacturer_part_number") or "").strip()
            )
            if returned_mpn != requested:
                continue
            exact_results.append(result)
            datasheet_url = str(result.get("datasheet_url") or "").strip()
            if datasheet_url.startswith(("https://", "http://")):
                returned_early = True
                return result

        if exact_results:
            return max(
                exact_results,
                key=lambda result: bool(
                    str(result.get("product_detail_url") or "").startswith(
                        ("https://", "http://")
                    )
                ),
            )
        return {}
    finally:
        # Running distributor requests have bounded HTTP timeouts. Do not keep
        # the Streamlit interaction blocked after an exact datasheet is ready.
        executor.shutdown(wait=not returned_early, cancel_futures=returned_early)


def _get_best_part_data_uncached(
    part_number: str,
    manufacturer: str = "",
    *,
    supplier_retry_limit: int | None = None,
    force_digikey: bool = False,
    risk_hint: str | None = None,
) -> dict:
    from integrations.supplier_diagnostics import resolve_supplier_diagnostic_request_id

    # Resolve AF request_id via stack/last-id so Streamlit cache_data executions
    # still correlate diagnostics even when ContextVar is empty in this frame.
    # Tests may stub get_supplier_results with a one-arg callable — keep compatible.
    request_id = resolve_supplier_diagnostic_request_id()
    requested_mfr = str(manufacturer or "").strip()
    try:
        supplier_results = get_supplier_results(
            part_number,
            request_id=request_id,
            manufacturer=requested_mfr,
            retry_limit=supplier_retry_limit,
            force_digikey=force_digikey,
            risk_hint=risk_hint,
        )
    except TypeError:
        try:
            supplier_results = get_supplier_results(part_number, request_id=request_id)
        except TypeError:
            supplier_results = get_supplier_results(part_number)

    requested_mpn_key = normalize_part_number(str(part_number or "").strip())
    valid_results = sorted([
        result for result in supplier_results
        if result.get("provider_status") == PROVIDER_AVAILABLE
        and result.get("manufacturer_part_number")
        and requested_mpn_key
        and normalize_part_number(str(result.get("manufacturer_part_number") or "").strip())
        == requested_mpn_key
    ], key=lambda result: str(result.get("source") or ""))
    unfiltered_valid_results = list(valid_results)

    # When a brand was requested, never aggregate a different manufacturer's hit
    # as the verified original identity.
    if requested_mfr and valid_results:
        try:
            from apps.api.manufacturer_identity import manufacturers_match
        except Exception:  # noqa: BLE001
            manufacturers_match = None  # type: ignore[assignment]
        matched = []
        for row in valid_results:
            row_mfr = str(row.get("manufacturer") or "").strip()
            if not row_mfr:
                continue
            if manufacturers_match and manufacturers_match(
                requested_mfr, row_mfr, mpn=part_number
            ):
                matched.append(row)
            elif (
                not manufacturers_match
                and row_mfr.casefold() == requested_mfr.casefold()
            ):
                matched.append(row)
        valid_results = matched

    if not requested_mfr and valid_results:
        # A generic MPN can be sold by more than one manufacturer. Do not sum
        # those manufacturers' stock or borrow price, lifecycle, or datasheet
        # fields across them. Ask for the BOM manufacturer before scoring it.
        try:
            from apps.api.manufacturer_identity import manufacturers_match
        except Exception:  # noqa: BLE001
            manufacturers_match = None
        manufacturer_groups: list[list[dict]] = []
        for result in valid_results:
            label = str(result.get("manufacturer") or "").strip()
            if not label:
                continue
            matching_group = next(
                (
                    group for group in manufacturer_groups
                    if manufacturers_match and manufacturers_match(
                        label,
                        str(group[0].get("manufacturer") or ""),
                        mpn=part_number,
                    )
                ),
                None,
            )
            if matching_group is None:
                manufacturer_groups.append([result])
            else:
                matching_group.append(result)
        if len(manufacturer_groups) > 1:
            aggregated = default_aggregated_result(part_number, supplier_results)
            provider_health = dict(aggregated.get("provider_health") or {})
            provider_health["has_verified_data"] = False
            provider_health["summary_message"] = (
                f"{part_number} matched multiple manufacturers: "
                f"{', '.join(str(group[0].get('manufacturer') or '').strip() for group in manufacturer_groups)}. "
                "Add the manufacturer to the BOM to select the correct source; values were withheld."
            )
            aggregated.update({
                "supplier_data_verified": False,
                "provider_health": provider_health,
                "identity_status": "ambiguous",
                "manufacturer_choices": [
                    {
                        "manufacturer": str(group[0].get("manufacturer") or "").strip(),
                        "suppliers": sorted({
                            str(row.get("source") or "").strip()
                            for row in group if str(row.get("source") or "").strip()
                        }),
                        "product_urls": sorted({
                            str(row.get("product_detail_url") or "").strip()
                            for row in group if str(row.get("product_detail_url") or "").strip()
                        }),
                    }
                    for group in manufacturer_groups
                ],
                "supplier_offers": [],
            })
            return aggregated

    if not valid_results:
        aggregated = default_aggregated_result(part_number, supplier_results)
        aggregated["supplier_offers"] = []
        # A provider answering is not enough to mark this BOM identity verified.
        # Manufacturer-filtered lookups must not inherit the provider-health
        # "has data" flag from an exact MPN under a different brand.
        provider_health = dict(aggregated.get("provider_health") or {})
        provider_health["has_verified_data"] = False
        mismatches = [
            dict(row.get("identity_mismatch") or {})
            for row in supplier_results
            if isinstance(row, dict) and isinstance(row.get("identity_mismatch"), dict)
        ]
        if requested_mfr:
            try:
                from apps.api.manufacturer_identity import manufacturers_match
            except Exception:  # noqa: BLE001
                manufacturers_match = None
            for row in unfiltered_valid_results:
                row_mfr = str(row.get("manufacturer") or "").strip()
                if not row_mfr:
                    continue
                matches = bool(
                    manufacturers_match and manufacturers_match(
                        requested_mfr, row_mfr, mpn=part_number
                    )
                ) if manufacturers_match else row_mfr.casefold() == requested_mfr.casefold()
                if not matches:
                    mismatches.append({
                        "requested_manufacturer": requested_mfr,
                        "supplier_manufacturer": row_mfr,
                        "mpn": str(row.get("manufacturer_part_number") or part_number),
                        "source": str(row.get("source") or ""),
                        "product_url": str(row.get("product_detail_url") or ""),
                    })
        aggregated["supplier_data_verified"] = False
        aggregated["identity_status"] = "manufacturer_mismatch" if mismatches else "unresolved"
        aggregated["requested_manufacturer"] = requested_mfr
        aggregated["manufacturer_mismatches"] = mismatches
        if mismatches:
            supplier_brands = sorted({
                str(row.get("supplier_manufacturer") or "").strip()
                for row in mismatches
                if str(row.get("supplier_manufacturer") or "").strip()
            })
            provider_health["summary_message"] = (
                f"Exact MPN results were returned for {', '.join(supplier_brands)}, "
                f"not the requested manufacturer {requested_mfr}; supplier values were withheld."
            )
        elif requested_mfr:
            provider_health["summary_message"] = (
                f"No exact supplier result was verified for {part_number} from "
                f"{requested_mfr}; supplier values were withheld."
            )
        else:
            provider_health["summary_message"] = (
                f"No exact authorized-supplier result was verified for {part_number}."
            )
        aggregated["provider_health"] = provider_health
        from integrations.legacy_mpn_routes import legacy_mpn_route, legacy_route_status

        # Related order codes and family searches belong to discovery, never
        # the primary exact verification pass.
        route = None if primary_query_only() else legacy_mpn_route(part_number)
        if route is not None:
            # Only attribute distributor metrics through a narrow list of
            # manufacturer-documented orderable codes. Family-level searches
            # and unverified near matches remain review leads, never scored
            # evidence. The candidate lookup itself enforces an exact MPN
            # match before returning any supplier metrics.
            order_code_search_attempted = False
            for order_code in route.get("assessment_order_codes") or ():
                if not isinstance(order_code, dict):
                    continue
                candidate_mpn = str(order_code.get("mpn") or "").strip()
                order_code_manufacturer = str(order_code.get("manufacturer") or "").strip()
                if not candidate_mpn:
                    continue
                if requested_mfr:
                    try:
                        from apps.api.manufacturer_identity import manufacturers_match

                        order_code_matches = bool(
                            order_code_manufacturer
                            and manufacturers_match(
                                requested_mfr, order_code_manufacturer, mpn=part_number
                            )
                        )
                    except Exception:  # noqa: BLE001
                        order_code_matches = bool(
                            order_code_manufacturer
                            and order_code_manufacturer.casefold() == requested_mfr.casefold()
                        )
                    if not order_code_matches:
                        continue
                try:
                    candidate_data = (
                        get_best_part_data(candidate_mpn, manufacturer=order_code_manufacturer)
                        if order_code_manufacturer
                        else get_best_part_data(candidate_mpn)
                    )
                except Exception:
                    candidate_data = {}
                if not isinstance(candidate_data, dict):
                    candidate_data = {}
                candidate_health = candidate_data.get("provider_health") or {}
                if not isinstance(candidate_health, dict):
                    candidate_health = {}
                try:
                    order_code_search_attempted = order_code_search_attempted or int(
                        candidate_health.get("configured_count") or 0
                    ) > 0
                except (TypeError, ValueError):
                    pass
                returned_mpn = str(
                    candidate_data.get("manufacturer_part_number") or ""
                ).strip()
                if (
                    not candidate_data.get("supplier_data_verified")
                    or normalize_part_number(returned_mpn)
                    != normalize_part_number(candidate_mpn)
                ):
                    continue

                mapped = dict(candidate_data)
                mapped["mpn"] = str(part_number or "").strip()
                mapped["searched_part_number"] = str(part_number or "").strip()
                mapped["requested_mpn"] = str(part_number or "").strip()
                mapped["assessment_basis"] = "manufacturer_documented_order_code"
                mapped["assessment_evidence_mpn"] = returned_mpn
                mapped["assessment_basis_note"] = (
                    f"Risk evidence is from manufacturer-listed order code {returned_mpn} "
                    f"for BOM part {str(part_number or '').strip()}. Verify the installed "
                    "device/package and ordering code before procurement release."
                )
                identity_source = str(order_code.get("source_url") or "").strip()
                mapped["alternate_search_status"] = (
                    f"Manufacturer-listed order code matched: {returned_mpn}. "
                    f"{str(order_code.get('basis') or '').strip()} Live distributor values "
                    "are for this exact order code; confirm the BOM package and ordering "
                    "suffix before release."
                    + (f" Manufacturer reference: {identity_source}" if identity_source else "")
                )
                mapped["legacy_mpn_review_leads"] = [{
                    "mpn": returned_mpn,
                    "supplier": str(mapped.get("source") or ""),
                    "manufacturer": str(order_code.get("manufacturer") or ""),
                    "product_url": str(mapped.get("product_detail_url") or ""),
                    "evidence_scope": "manufacturer_documented_order_code",
                    "retrieved_at": str(mapped.get("retrieved_at") or utc_now_iso()),
                }]
                return mapped

            searched = any(
                str(row.get("provider_status") or "") == PROVIDER_PART_NOT_FOUND
                for row in supplier_results
                if isinstance(row, dict)
            )
            # A family-level route is still discovery-only. For recognized
            # order-code mappings, the exact candidate lookup above already
            # queried the listed codes; avoid a duplicate second API request.
            leads = (
                _legacy_mpn_review_leads(part_number, supplier_results)
                if searched and not route.get("assessment_order_codes")
                else []
            )
            aggregated["legacy_mpn_review_leads"] = leads
            aggregated["alternate_search_status"] = legacy_route_status(
                part_number,
                leads,
                searched=searched or order_code_search_attempted,
            )
        return aggregated

    stock_by_result = {
        id(result): parse_stock_total(result.get("stock_total"))
        for result in valid_results
    }
    stock_known_results = [
        result for result in valid_results if stock_by_result[id(result)] is not None
    ]
    selected_result = max(
        valid_results,
        key=lambda result: (
            stock_by_result[id(result)] is not None,
            stock_by_result[id(result)] if stock_by_result[id(result)] is not None else -1,
            str(result.get("source") or ""),
        ),
    )
    best_result = dict(selected_result)
    # Keep the primary supplier selection driven by stock, but do not lose a
    # usable exact-part listing URL just because that provider omitted one.
    # The originating supplier is recorded separately so the UI can label the
    # link accurately without implying it is the source of the selected price.
    if not str(best_result.get("product_detail_url") or "").strip():
        linked_result = next(
            (
                result
                for result in sorted(
                    valid_results,
                    key=lambda row: (
                        stock_by_result[id(row)] is not None,
                        stock_by_result[id(row)] if stock_by_result[id(row)] is not None else -1,
                        str(row.get("source") or ""),
                    ),
                    reverse=True,
                )
                if str(result.get("product_detail_url") or "").startswith(("https://", "http://"))
            ),
            None,
        )
        if linked_result is not None:
            best_result["product_detail_url"] = str(linked_result.get("product_detail_url") or "")
            best_result["product_detail_url_source"] = str(linked_result.get("source") or "")

    # Identity evidence must retain the supplier that returned its listing.
    # The stock-selected result can be Newark while its fallback product link
    # comes from DigiKey or Mouser; pairing that link with the selected stock
    # source makes the evidence reconciler reject an otherwise exact response.
    from src.supplier_source_identity import supplier_listing_url_is_valid

    identity_candidates = [selected_result] + [
        result for result in valid_results if result is not selected_result
    ]
    identity_result = next(
        (
            result for result in identity_candidates
            if supplier_listing_url_is_valid(
                result.get("source"), result.get("product_detail_url")
            )
        ),
        None,
    )
    if identity_result is None:
        identity_result = next(
            (
                result for result in identity_candidates
                if not str(result.get("product_detail_url") or "").strip()
            ),
            selected_result,
        )
    identity_url = str(identity_result.get("product_detail_url") or "").strip()
    if not supplier_listing_url_is_valid(identity_result.get("source"), identity_url):
        identity_url = ""
    # Keep the public listing fields consistent with the separate provenance
    # object so report links are never labeled as Newark while pointing to a
    # DigiKey or Mouser page (or vice versa).
    best_result["product_detail_url"] = identity_url
    best_result["product_detail_url_source"] = str(identity_result.get("source") or "")
    best_result["datasheet_url"] = str(identity_result.get("datasheet_url") or "")
    best_result["identity_evidence"] = {
        "source": str(identity_result.get("source") or ""),
        "manufacturer_part_number": str(
            identity_result.get("manufacturer_part_number") or ""
        ),
        "manufacturer": str(identity_result.get("manufacturer") or ""),
        "product_detail_url": identity_url,
        "datasheet_url": str(identity_result.get("datasheet_url") or ""),
        "retrieved_at": str(identity_result.get("retrieved_at") or ""),
        "provider_status": str(identity_result.get("provider_status") or "AVAILABLE"),
        "supplier_data_verified": True,
    }

    total_market_stock = (
        sum(int(stock_by_result[id(result)]) for result in stock_known_results)
        if stock_known_results else None
    )

    source_names = sorted({
        result.get("source", "")
        for result in valid_results
        if result.get("source")
    })

    best_result["supplier_count"] = len(valid_results)
    best_result["total_market_stock"] = total_market_stock
    best_result["stock_total"] = stock_by_result[id(selected_result)]
    best_result["sources_available"] = ", ".join(source_names)
    best_result["all_supplier_results"] = supplier_results
    provider_health = summarize_provider_health(supplier_results)
    best_result["provider_health"] = provider_health
    best_result["supplier_data_verified"] = provider_health["has_verified_data"]
    compliance_evidence = _aggregate_compliance_evidence(valid_results)
    best_result["compliance_evidence"] = compliance_evidence
    for kind, evidence in compliance_evidence.items():
        reported_value = str(evidence.get("reported_value") or "").strip()
        best_result[f"{kind}_status"] = reported_value
        best_result[f"{kind}_source"] = str(evidence.get("source") or "")
        best_result[f"{kind}_source_url"] = str(evidence.get("source_url") or "")
        best_result[f"{kind}_evidence_class"] = str(
            evidence.get("evidence_class") or ""
        )
        best_result[f"{kind}_retrieved_at"] = str(evidence.get("retrieved_at") or "")
    if "rohs" in compliance_evidence:
        best_result["rohs_source_url"] = str(compliance_evidence["rohs"].get("source_url") or "")
    if "reach" in compliance_evidence:
        best_result["reach_source_url"] = str(compliance_evidence["reach"].get("source_url") or "")
    if "pfas" in compliance_evidence:
        best_result["pfas_source_url"] = str(compliance_evidence["pfas"].get("source_url") or "")
    best_result["stock_data_sources"] = sorted({
        str(result.get("source") or "") for result in stock_known_results
        if result.get("source")
    })
    # This flag describes the stock snapshot for exact matching results. Keep
    # provider query coverage separate: a timeout can leave market coverage
    # partial, while two or more exact supplier readings may still establish
    # that the known stock covers the BOM quantity.
    stock_rows_have_timestamps = all(
        str(result.get("retrieved_at") or "").strip()
        for result in stock_known_results
    )
    best_result["stock_data_complete"] = bool(
        valid_results
        and stock_known_results
        and len(stock_known_results) == len(valid_results)
        and stock_rows_have_timestamps
    )
    best_result["stock_evidence"] = [
        {
            "source": str(result.get("source") or "Supplier"),
            "manufacturer": str(result.get("manufacturer") or ""),
            "mpn": str(result.get("manufacturer_part_number") or part_number),
            "stock": stock_by_result[id(result)],
            "retrieved_at": result.get("retrieved_at"),
            "product_url": str(result.get("product_detail_url") or ""),
        }
        for result in stock_known_results
    ]
    lifecycle_status, lifecycle_evidence, lifecycle_conflict = _resolve_lifecycle(valid_results)
    best_result["lifecycle_status"] = lifecycle_status
    best_result["lifecycle_evidence"] = lifecycle_evidence
    best_result["lifecycle_conflict"] = lifecycle_conflict

    lead_time_rows = [
        result for result in sorted(valid_results, key=lambda row: str(row.get("source") or ""))
        if result.get("lead_time_weeks") not in (None, "")
    ]
    best_result["lead_time_evidence"] = [
        {
            "source": str(result.get("source") or "Supplier"),
            "manufacturer": str(result.get("manufacturer") or ""),
            "mpn": str(result.get("manufacturer_part_number") or part_number),
            "weeks": result.get("lead_time_weeks"),
            "retrieved_at": result.get("retrieved_at"),
            "product_url": str(result.get("product_detail_url") or ""),
        }
        for result in lead_time_rows
    ]
    if best_result.get("lead_time_weeks") in (None, "") and lead_time_rows:
        best_result["lead_time_weeks"] = lead_time_rows[0].get("lead_time_weeks")
        best_result["lead_time_source"] = lead_time_rows[0].get("source")
    elif best_result.get("lead_time_weeks") not in (None, ""):
        best_result["lead_time_source"] = best_result.get("source")
    selected_lead_time = next(
        (
            evidence for evidence in best_result["lead_time_evidence"]
            if str(evidence.get("source") or "").casefold()
            == str(best_result.get("lead_time_source") or "").casefold()
            and str(evidence.get("weeks") if evidence.get("weeks") is not None else "")
            == str(best_result.get("lead_time_weeks") if best_result.get("lead_time_weeks") is not None else "")
        ),
        {},
    )
    best_result["lead_time_retrieved_at"] = selected_lead_time.get("retrieved_at")

    # Borrow missing category / package / pin-count / mounting-style data
    # from any exact-MPN supplier response that has it. In particular, Mouser
    # and Newark exact-part endpoints often omit category metadata that
    # DigiKey returns for the same exact manufacturer part.
    if not best_result.get("primary_category") and not best_result.get("category"):
        for result in valid_results:
            category = str(
                result.get("primary_category") or result.get("category")
                or result.get("Category") or ""
            ).strip()
            if category:
                best_result["primary_category"] = category
                best_result["category"] = category
                break
    if not best_result.get("package"):
        for result in valid_results:
            if result.get("package"):
                best_result["package"] = result.get("package")
                break

    if not best_result.get("pin_count"):
        for result in valid_results:
            if result.get("pin_count"):
                best_result["pin_count"] = result.get("pin_count")
                break

    best_result["pin_count"] = sanitize_stored_pin_count(
        best_result.get("pin_count"),
        package_text=best_result.get("package", ""),
    )

    if not best_result.get("mounting_style"):
        for result in valid_results:
            if result.get("mounting_style"):
                best_result["mounting_style"] = result.get("mounting_style")
                break

    if not best_result.get("image_url"):
        for result in valid_results:
            image_url = normalize_supplier_image_url(
                result.get("image_url"), provider=result.get("source", "")
            )
            if image_url:
                best_result["image_url"] = image_url
                break

    if not best_result.get("datasheet_url"):
        for result in valid_results:
            if result.get("datasheet_url"):
                best_result["datasheet_url"] = result.get("datasheet_url")
                break

    if not best_result.get("voltage_range"):
        for result in valid_results:
            if result.get("voltage_range"):
                best_result["voltage_range"] = result.get("voltage_range")
                break

    if best_result.get("supply_voltage_min") is None:
        for result in valid_results:
            if result.get("supply_voltage_min") is not None:
                best_result["supply_voltage_min"] = result.get("supply_voltage_min")
                break

    if best_result.get("supply_voltage_max") is None:
        for result in valid_results:
            if result.get("supply_voltage_max") is not None:
                best_result["supply_voltage_max"] = result.get("supply_voltage_max")
                break

    if not best_result.get("architecture"):
        for result in valid_results:
            if result.get("architecture"):
                best_result["architecture"] = result.get("architecture")
                break

    if not best_result.get("channel_count"):
        for result in valid_results:
            if result.get("channel_count"):
                best_result["channel_count"] = result.get("channel_count")
                break

    if best_result.get("bandwidth_mhz") is None:
        for result in valid_results:
            if result.get("bandwidth_mhz") is not None:
                best_result["bandwidth_mhz"] = result.get("bandwidth_mhz")
                break

    if best_result.get("slew_rate_v_us") is None:
        for result in valid_results:
            if result.get("slew_rate_v_us") is not None:
                best_result["slew_rate_v_us"] = result.get("slew_rate_v_us")
                break

    if best_result.get("input_offset_mv") is None:
        for result in valid_results:
            if result.get("input_offset_mv") is not None:
                best_result["input_offset_mv"] = result.get("input_offset_mv")
                break

    if best_result.get("quiescent_current_ma") is None:
        for result in valid_results:
            if result.get("quiescent_current_ma") is not None:
                best_result["quiescent_current_ma"] = result.get("quiescent_current_ma")
                break

    if best_result.get("input_bias_na") is None:
        for result in valid_results:
            if result.get("input_bias_na") is not None:
                best_result["input_bias_na"] = result.get("input_bias_na")
                break

    # Passive-component specifications must survive supplier selection. The
    # highest-stock supplier often has less parametric data than DigiKey; copy
    # verified values instead of presenting them as unavailable downstream.
    from src.component_family_profiles import all_parametric_keys

    for field_name in all_parametric_keys(include_common=False):
        if not best_result.get(field_name):
            for result in valid_results:
                if result.get(field_name):
                    best_result[field_name] = result.get(field_name)
                    break

    for field_name in (
        "capacitance", "resistance", "inductance", "tolerance", "rated_voltage",
        "dielectric", "power_rating", "temperature_coefficient", "esr", "dcr",
        "rated_current", "saturation_current",
    ):
        if not best_result.get(field_name):
            for result in valid_results:
                if result.get(field_name):
                    best_result[field_name] = result.get(field_name)
                    break

    if best_result.get("gbw_mhz") is None:
        for result in valid_results:
            if result.get("gbw_mhz") is not None:
                best_result["gbw_mhz"] = result.get("gbw_mhz")
                break

    best_result.setdefault("package", "")
    best_result.setdefault("pin_count", 0)
    best_result.setdefault("mounting_style", "")
    best_result.setdefault("datasheet_url", "")
    best_result.setdefault("voltage_range", "")
    best_result.setdefault("architecture", "")
    best_result.setdefault("channel_count", 0)
    best_result.setdefault("supply_voltage_min", None)
    best_result.setdefault("supply_voltage_max", None)
    best_result.setdefault("bandwidth_mhz", None)
    best_result.setdefault("slew_rate_v_us", None)
    best_result.setdefault("input_offset_mv", None)
    best_result.setdefault("quiescent_current_ma", None)
    best_result.setdefault("input_bias_na", None)
    best_result.setdefault("gbw_mhz", None)
    from src.saved_bom_cost import collect_supplier_offers

    best_result["supplier_offers"] = collect_supplier_offers(
        valid_results,
        mpn=str(best_result.get("manufacturer_part_number") or part_number),
    )
    for field_name in (
        "capacitance",
        "resistance",
        "inductance",
        "tolerance",
        "rated_voltage",
        "dielectric",
        "power_rating",
        "temperature_coefficient",
        "esr",
        "dcr",
        "rated_current",
        "saturation_current",
        "device_type",
        "reverse_voltage",
        "forward_current",
    ):
        best_result.setdefault(field_name, "")

    return best_result


def get_best_part_data(
    part_number: str,
    manufacturer: str = "",
    *,
    supplier_retry_limit: int | None = None,
    risk_hint: str | None = None,
) -> dict:
    """Aggregate independently cached provider evidence, including current failures."""
    return _get_best_part_data_uncached(
        part_number,
        manufacturer,
        supplier_retry_limit=supplier_retry_limit,
        risk_hint=risk_hint,
    )


# Compatibility for existing local test and development cache resets.
def _clear_local_supplier_cache():
    from integrations.supplier_request_manager import clear_local_cache
    clear_local_cache()


get_best_part_data.clear = _clear_local_supplier_cache


def refresh_best_part_data(
    part_number: str,
    manufacturer: str = "",
    *,
    supplier_retry_limit: int | None = None,
    risk_hint: str | None = None,
    force_digikey: bool = False,
) -> dict:
    """Bypass shared evidence reads for an explicit live refresh."""
    from integrations.supplier_request_manager import supplier_cache_bypass
    with supplier_cache_bypass():
        return _get_best_part_data_uncached(
            part_number, manufacturer, supplier_retry_limit=supplier_retry_limit, force_digikey=force_digikey, risk_hint=risk_hint
        )


def _provider_configured(secret_name: str) -> bool:
    try:
        return bool(str(get_secret(secret_name, required=False) or "").strip())
    except Exception:
        return False


def _provider_discovery_status(source_name: str) -> dict:
    secret_map = {
        "DigiKey": ("DIGIKEY_CLIENT_ID",),
        "Mouser": ("MOUSER_API_KEY",),
        "Newark": ("NEWARK_API_KEY",),
        "Nexar Supply": ("NEXAR_CLIENT_ID", "NEXAR_CLIENT_SECRET"),
    }
    if source_name == "Nexar Supply" and os.getenv("CADIVOR_NEXAR_SAAS_LICENSE_APPROVED") != "1":
        return {"lookup": "not_configured", "catalog": "not_configured", "substitutions": "not_supported",
                "message": "Nexar commercial licensing has not been approved."}
    secret_names = secret_map.get(source_name, ())
    configured = bool(secret_names) and all(
        _provider_configured(name) for name in secret_names
    )
    if source_name == "Nexar Supply" and not configured:
        configured = (
            any(_provider_configured(name) for name in ("NEXAR_CLIENT_ID", "OCTOPART_CLIENT_ID"))
            and any(_provider_configured(name) for name in ("NEXAR_CLIENT_SECRET", "OCTOPART_CLIENT_SECRET"))
        )
    if not configured:
        is_relationship_provider = source_name == "DigiKey"
        return {
            "substitutions": "not_configured" if is_relationship_provider else "not_supported",
            "catalog": "not_configured",
            "family_search": "not_configured",
            "parametric_search": "not_configured" if is_relationship_provider else "not_requested",
            "lookup": "not_configured",
            "message": f"{source_name} credentials are not configured.",
        }
    return {
        "substitutions": "not_supported",
        "catalog": "available",
        "family_search": "available",
        "lookup": "available",
        "message": "Catalog results are discovery leads, not confirmed substitutes.",
    }


def _parametric_catalog_search_terms(source_part: dict | None) -> list[str]:
    """Build a conservative distributor query from verified source attributes."""
    part = source_part if isinstance(source_part, dict) else {}
    from src.datasheet_comparison import infer_component_family

    family = infer_component_family(part)
    family_fields = {
        "Capacitor": ("capacitance", "rated_voltage", "dielectric", "package"),
        "Resistor": ("resistance", "tolerance", "power_rating", "package"),
        "Inductor": ("inductance", "rated_current", "saturation_current", "package"),
    }
    keys = family_fields.get(family, ())
    # Supplier descriptions sometimes carry the values when structured
    # parameters are absent. Extract only explicit unit-bearing tokens.
    part = dict(part)
    description = str(part.get("description") or "")
    if family == "Capacitor":
        patterns = {
            "capacitance": r"\b\d+(?:\.\d+)?\s*[uµμnpm]F\b",
            "rated_voltage": r"\b\d+(?:\.\d+)?\s*V\b",
            "dielectric": r"\b(?:X[5678][RSLTUV]|C0G|NP0|Y5V|Z5U)\b",
            "package": r"\b(?:0201|0402|0603|0805|1206|1210|1812|2220)\b",
        }
        for key, pattern in patterns.items():
            match = re.search(pattern, description, re.IGNORECASE)
            if not part.get(key) and match:
                part[key] = match.group()
    values: list[str] = []
    for key in keys:
        value = str(part.get(key) or "").strip()
        if not value:
            continue
        value = (
            value.replace("µ", "u")
            .replace("μ", "u")
            .replace("±", "")
            .replace("Ω", "ohm")
            .replace("Ω", "ohm")
        )
        if key == "package":
            value = value.split()[0]
        value = re.sub(
            r"(?<=\d)\s+(?=(?:uF|mF|nF|pF|V|A|W|ohm|uH|mH|nH)\b)",
            "",
            value,
            flags=re.IGNORECASE,
        )
        value = " ".join(value.split())
        if value and value.casefold() not in {item.casefold() for item in values}:
            values.append(value)
    if len(values) < 2:
        return []
    family_query = {
        "Capacitor": "ceramic capacitor",
        "Resistor": "resistor",
        "Inductor": "inductor",
    }[family]
    return [" ".join((*values, family_query))]


def discover_alternative_candidates(
    part_number: str,
    *,
    include_family_search: bool = True,
    original_data: dict | None = None,
    manufacturer: str = "",
    supplier_retry_limit: int | None = None,
    targeted_only: bool = False,
    single_fallback: bool = False,
) -> dict:
    """Discover explicit substitutes and catalog candidates across configured sources.

    When ``manufacturer`` is provided, drop catalog/explicit rows whose supplier
    manufacturer clearly conflicts with the requested brand (including exact-MPN
    lineage aliases). Rows with a blank manufacturer stay as needs-verification leads.
    """
    requested = str(part_number or "").strip()
    requested_mfr = str(manufacturer or "").strip()
    retrieved_at = utc_now_iso()
    discovery = {
        "original_mpn": requested,
        "retrieved_at": retrieved_at,
        "requested_manufacturer": requested_mfr,
        "providers": {},
        "explicit_count": 0,
        "explicit_raw_count": 0,
        "explicit_retained_count": 0,
        "catalog_count": 0,
        "catalog_raw_count": 0,
        "catalog_retained_count": 0,
        "manufacturer_filtered_count": 0,
        "non_component_catalog_filtered_count": 0,
        "non_component_explicit_filtered_count": 0,
        "catalog_filter_summary": "",
        "provider_failures": [],
        "candidates": [],
        "has_incomplete_evidence": False,
    }
    if not requested:
        return discovery

    explicit_substitutes: list[dict] = []
    catalog_candidates: list[dict] = []
    # Punctuation variants + curated legacy family bases expand discovery only.
    # Exact identity still requires normalize_part_number equality elsewhere.
    query_variants = list(_supplier_query_variants(requested))
    try:
        from integrations.legacy_mpn_routes import legacy_mpn_route

        route = legacy_mpn_route(requested)
        if route is not None:
            for family_mpn in route.get("query_mpns") or ():
                candidate = str(family_mpn or "").strip()
                if candidate and candidate not in query_variants:
                    query_variants.append(candidate)
    except Exception:
        pass
    primary_query = query_variants[0] if query_variants else requested
    extra_family_terms = [
        term for term in query_variants[1:]
        if term and term.casefold() != primary_query.casefold()
    ]

    def _search_digikey() -> tuple[str, dict, list[dict], list[dict], Exception | None]:
        status = {
            "substitutions": "available",
            "catalog": "available",
            "family_search": "ok" if include_family_search else "not_requested",
            "parametric_search": "not_requested",
            "lookup": "available",
            "message": "",
        }
        if not _provider_configured("DIGIKEY_CLIENT_ID"):
            status.update({
                "substitutions": "not_configured",
                "catalog": "not_configured",
                "family_search": "not_configured",
                "parametric_search": "not_configured",
                "lookup": "not_configured",
                "message": "DigiKey credentials are not configured.",
            })
            return "DigiKey", status, [], [], None
        explicit: list[dict] = []
        catalog: list[dict] = []
        errors: list[str] = []
        try:
            explicit = call_supplier_with_retry(
                search_digikey_substitutions,
                primary_query,
                retry_limit=supplier_retry_limit,
                provider_name="DigiKey",
                cache_operation=True,
            )
            status["substitutions"] = "ok"
        except Exception as error:
            status["substitutions"] = "error"
            status["provider_status"] = classify_provider_exception(error)
            errors.append(sanitize_provider_message(error))
        if targeted_only:
            status["catalog"] = "not_requested"
            status["family_search"] = "not_requested"
            status["message"] = " ".join(errors)
            return "DigiKey", status, explicit, [], None
        try:
            parametric_terms = _parametric_catalog_search_terms(original_data)
            additional = list(dict.fromkeys([*(parametric_terms or []), *extra_family_terms]))
            catalog = call_supplier_with_retry(
                search_digikey_catalog_candidates,
                primary_query,
                include_family_search=include_family_search,
                additional_search_terms=additional or None,
                retry_limit=supplier_retry_limit,
                provider_name="DigiKey",
                cache_operation=True,
            )
            status["catalog"] = "ok"
            status["parametric_search"] = "ok" if parametric_terms else "not_requested"
            status["parametric_count"] = sum(
                1 for row in catalog
                if isinstance(row, dict)
                and str(row.get("discovery_scope") or "").casefold() == "parametric_search"
            )
        except Exception as error:
            status["catalog"] = "error"
            status["parametric_search"] = "error" if original_data else "not_requested"
            if include_family_search:
                status["family_search"] = "error"
            errors.append(sanitize_provider_message(error))
        if errors:
            status["message"] = " ".join(dict.fromkeys(errors))
        status["explicit_count"] = len(explicit)
        status["explicit_raw_count"] = len(explicit)
        status["explicit_retained_count"] = len(explicit)
        status["catalog_count"] = len(catalog)
        status["catalog_raw_count"] = len(catalog)
        status["catalog_retained_count"] = len(catalog)
        # Uniform shape: (source, status, primary_rows, secondary_rows, error)
        return "DigiKey", status, explicit, catalog, None

    def _search_catalog_provider(
        source_name: str, search_func, query: str | None = None, parametric: bool = False
    ) -> tuple[str, dict, list[dict], list[dict], Exception | None]:
        from integrations.newark_client import NewarkCatalogPartialResultsError

        status = _provider_discovery_status(source_name)
        from integrations.supplier_capacity import current_scope
        if (source_name == "Mouser" and current_scope()
            and os.getenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED") != "1"):
            status.update(lookup="skipped_by_policy", message="Mouser storage rights are not configured.")
            return source_name, status, [], [], None
        # Unconfigured: report configuration accurately and skip catalog requests.
        if status.get("lookup") == "not_configured":
            return source_name, status, [], [], None
        try:
            candidates = call_supplier_with_retry(
                search_func,
                query or requested,
                include_family_search=False if query else include_family_search,
                retry_limit=supplier_retry_limit,
                provider_name=source_name,
                cache_operation=True,
            )
            if parametric:
                candidates = [{**row, "discovery_scope": "parametric_search",
                               "discovery_query": query,
                               "evidence_type": "Distributor parametric keyword match"}
                              for row in candidates if isinstance(row, dict)]
            status.update({
                "catalog": "ok",
                "family_search": "ok" if include_family_search else "not_requested",
                "catalog_count": len(candidates),
                "catalog_raw_count": len(candidates),
                "catalog_retained_count": len(candidates),
                "message": "Catalog results are discovery leads, not confirmed substitutes.",
            })
            return source_name, status, candidates, [], None
        except NewarkCatalogPartialResultsError as error:
            cause = error.cause if isinstance(getattr(error, "cause", None), Exception) else error
            provider_status = classify_provider_exception(cause)
            safe_message = sanitize_provider_message(cause)
            partial_rows = list(error.candidates or [])
            status.update({
                "catalog": "partial",
                "family_search": "error" if include_family_search else "not_requested",
                "lookup": "available",
                "catalog_count": len(partial_rows),
                "catalog_raw_count": len(partial_rows),
                "catalog_retained_count": len(partial_rows),
                "message": safe_message,
                "provider_status": provider_status,
                "exception_type": type(cause).__name__,
                "failure_subreason": str(
                    getattr(cause, "subreason", "")
                    or getattr(error, "subreason", "")
                    or ""
                ),
                "failed_term": str(getattr(error, "failed_term", "") or ""),
                "partial_candidates": True,
            })
            return source_name, status, partial_rows, [], cause
        except Exception as error:
            provider_status = classify_provider_exception(error)
            safe_message = sanitize_provider_message(error)
            status.update({
                "catalog": "error",
                "family_search": "error" if include_family_search else "not_requested",
                "lookup": "error",
                "message": safe_message,
                "provider_status": provider_status,
                "exception_type": type(error).__name__,
                "failure_subreason": str(getattr(error, "subreason", "") or ""),
            })
            return source_name, status, [], [], error

    from integrations.supplier_diagnostics import (
        log_supplier_diagnostic,
        resolve_supplier_diagnostic_request_id,
    )

    discovery_request_id = resolve_supplier_diagnostic_request_id()
    catalog_failures: list[tuple[str, dict, Exception | None]] = []
    catalog_zero_results: list[str] = []

    from contextvars import copy_context

    with ThreadPoolExecutor(max_workers=3) as executor:
        catalog_futures = set()
        searches = [
            ("DigiKey", "DIGIKEY_CLIENT_ID", _search_digikey, ()),
            ("Mouser", "MOUSER_API_KEY", _search_catalog_provider, ("Mouser", search_mouser_catalog_candidates)),
            ("Newark", "NEWARK_API_KEY", _search_catalog_provider, ("Newark", search_newark_catalog_candidates)),
        ]
        if single_fallback:
            # Bulk supply refresh runs one bounded catalog query per blocker.
            # Distribute blockers across configured providers without serial
            # substitute and catalog requests for the same part.
            terms = _parametric_catalog_search_terms(original_data)
            query = terms[0] if terms else requested
            providers = [
                ("Mouser", search_mouser_catalog_candidates),
                ("Newark", search_newark_catalog_candidates),
                ("DigiKey", search_digikey_catalog_candidates),
            ]
            available = [(name, func) for name, func in providers
                         if _provider_discovery_status(name).get("lookup") != "not_configured"]
            if available:
                index = int.from_bytes(requested.casefold().encode()[:8], "little") % len(available)
                name, func = available[index]
                def bounded_catalog():
                    from integrations.supplier_request_manager import supplier_seconds_remaining
                    remaining = supplier_seconds_remaining()
                    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bulk-catalog")
                    future = pool.submit(copy_context().run, _search_catalog_provider, name, func, query, bool(terms))
                    try:
                        return future.result(timeout=min(4.0, remaining) if remaining is not None else 4.0)
                    except TimeoutError as exc:
                        status = _provider_discovery_status(name)
                        status.update(catalog="error", lookup="error", message="Catalog query timed out.")
                        return name, status, [], [], exc
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
                future = executor.submit(copy_context().run, bounded_catalog)
                futures = {future: name}
                catalog_futures.add(future)
            else:
                futures = {}
            discovery["has_incomplete_evidence"] = True
        elif targeted_only:
            # Prefer actual substitute relationships. When unavailable, empty,
            # or unstocked, search other distributors without waiting for a
            # throttled DigiKey cooldown. Catalog matches remain unapproved leads.
            futures = {}
            def bounded_substitutes():
                from integrations.supplier_request_manager import supplier_time_budget
                # Reserve time in the discovery budget for other distributors.
                with supplier_time_budget(2.5):
                    return _search_digikey()
            explicit = executor.submit(copy_context().run, bounded_substitutes)
            result = explicit.result()
            futures[explicit] = "DigiKey"
            status, rows = result[1], result[2]
            discovery["providers"]["DigiKey"] = dict(status)
            def stocked(row):
                try:
                    required = max(1, int((original_data or {}).get("_discovery_required_units") or 1))
                    return float(row.get("stock_total") or 0) >= required
                except (TypeError, ValueError, OverflowError):
                    return False
            if status.get("substitutions") != "ok" or not any(stocked(row) for row in rows):
                terms = _parametric_catalog_search_terms(original_data)
                query = terms[0] if terms else requested
                fallbacks = [
                    ("Mouser", "MOUSER_API_KEY", search_mouser_catalog_candidates),
                    ("Newark", "NEWARK_API_KEY", search_newark_catalog_candidates),
                ]
                if terms and status.get("substitutions") == "ok":
                    fallbacks.append(("DigiKey", "DIGIKEY_CLIENT_ID", search_digikey_catalog_candidates))
                for name, credential, search_func in fallbacks:
                    if _provider_configured(credential):
                        future = executor.submit(copy_context().run, _search_catalog_provider,
                                                 name, search_func, query, bool(terms))
                        futures[future] = name
                        catalog_futures.add(future)
            discovery["has_incomplete_evidence"] = True
        else:
            futures = {executor.submit(copy_context().run, func, *args): name
                       for name, _, func, args in searches}
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as error:
                safe_message = sanitize_provider_message(error)
                # A provider failure is partial coverage; it never means that
                # no compatible or market alternatives exist.
                source_name = futures[future]
                status = {
                    "substitutions": "error",
                    "catalog": "error",
                    "family_search": "error" if include_family_search else "not_requested",
                    "parametric_search": "error" if original_data else "not_requested",
                    "lookup": "error",
                    "message": safe_message,
                    "provider_status": classify_provider_exception(error),
                    "exception_type": type(error).__name__,
                    "failure_subreason": str(getattr(error, "subreason", "") or ""),
                }
                result = (source_name, status, [], [], error)
            source_name, status, primary_rows, secondary_rows, failure_exc = result
            if targeted_only and source_name == "DigiKey":
                if future in catalog_futures:
                    discovery["providers"][source_name].update(
                        {key: value for key, value in status.items() if key != "substitutions"}
                    )
            else:
                discovery["providers"][source_name] = status
            if source_name == "DigiKey" and future not in catalog_futures:
                explicit_substitutes.extend(primary_rows)
                catalog_candidates.extend(secondary_rows)
            else:
                catalog_candidates.extend(primary_rows)

            catalog_state = str(status.get("catalog") or "").strip().casefold()
            lookup_state = str(status.get("lookup") or "").strip().casefold()
            if lookup_state == "not_configured" or catalog_state == "not_configured":
                # Configuration gap only — never treat as an upstream catalog failure.
                discovery["has_incomplete_evidence"] = True
                continue

            if (
                lookup_state == "error"
                or catalog_state in {"error", "partial"}
                or str(status.get("substitutions") or "").strip().casefold() == "error"
            ):
                discovery["has_incomplete_evidence"] = True
                if (
                    lookup_state == "error"
                    or catalog_state in {"error", "partial"}
                    or str(status.get("substitutions") or "").strip().casefold() == "error"
                ):
                    if source_name not in discovery["provider_failures"]:
                        discovery["provider_failures"].append(source_name)
                    if catalog_state in {"error", "partial"} and failure_exc is not None:
                        catalog_failures.append((source_name, status, failure_exc))
                    elif catalog_state == "error":
                        catalog_failures.append((source_name, status, failure_exc))
            elif (
                source_name in {"Mouser", "Newark"}
                and catalog_state == "ok"
                and int(status.get("catalog_count") or 0) == 0
            ):
                # Defer zero-result diagnostics until merged candidates are known.
                catalog_zero_results.append(source_name)

    from src.alternative_classification import normalize_mpn_for_comparison

    def _tag_channel(rows: list[dict], channel: str) -> list[dict]:
        tagged: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            payload = dict(row)
            payload["discovery_channel"] = channel
            tagged.append(payload)
        return tagged

    def _count_by_source(rows: list[dict]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            source = str(row.get("source") or row.get("Supplier") or "").strip()
            if not source:
                continue
            counts[source] = counts.get(source, 0) + 1
        return counts

    def _unique_channel_count(rows: list[dict], channel: str) -> int:
        keys: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("discovery_channel") or "").casefold() != channel:
                continue
            key = normalize_mpn_for_comparison(
                str(row.get("manufacturer_part_number") or "")
            )
            if key:
                keys.add(key)
        return len(keys)

    catalog_raw_total = 0
    explicit_raw_total = 0
    for status in discovery["providers"].values():
        if not isinstance(status, dict):
            continue
        try:
            raw_catalog = int(
                status.get("catalog_raw_count")
                if status.get("catalog_raw_count") is not None
                else status.get("catalog_count")
                or 0
            )
        except (TypeError, ValueError):
            raw_catalog = 0
        try:
            raw_explicit = int(
                status.get("explicit_raw_count")
                if status.get("explicit_raw_count") is not None
                else status.get("explicit_count")
                or 0
            )
        except (TypeError, ValueError):
            raw_explicit = 0
        status["catalog_raw_count"] = max(0, raw_catalog)
        status["explicit_raw_count"] = max(0, raw_explicit)
        catalog_raw_total += max(0, raw_catalog)
        explicit_raw_total += max(0, raw_explicit)
    discovery["catalog_raw_count"] = catalog_raw_total
    discovery["explicit_raw_count"] = explicit_raw_total

    explicit_substitutes = _tag_channel(explicit_substitutes, "explicit")
    catalog_candidates = _tag_channel(catalog_candidates, "catalog")

    manufacturer_filtered_catalog = 0
    if requested_mfr and not targeted_only:
        try:
            from apps.api.manufacturer_identity import manufacturers_match
        except Exception:  # noqa: BLE001
            manufacturers_match = None  # type: ignore[assignment]

        def _brand_allowed(row: dict) -> bool:
            row_mfr = str(row.get("manufacturer") or "").strip()
            if not row_mfr:
                return True
            if manufacturers_match:
                return bool(
                    manufacturers_match(requested_mfr, row_mfr, mpn=requested)
                )
            return row_mfr.casefold() == requested_mfr.casefold()

        before_catalog = len(catalog_candidates)
        before_explicit = len(explicit_substitutes)
        explicit_substitutes = [row for row in explicit_substitutes if _brand_allowed(row)]
        catalog_candidates = [row for row in catalog_candidates if _brand_allowed(row)]
        manufacturer_filtered_catalog = max(0, before_catalog - len(catalog_candidates))
        manufacturer_filtered_explicit = max(
            0, before_explicit - len(explicit_substitutes)
        )
        if manufacturer_filtered_catalog or manufacturer_filtered_explicit:
            discovery["has_incomplete_evidence"] = True
            discovery["manufacturer_filter_applied"] = True
        # Catalog-only count for filter summaries (explicit tracked separately).
        discovery["manufacturer_filtered_count"] = manufacturer_filtered_catalog
        discovery["manufacturer_filtered_explicit_count"] = (
            manufacturer_filtered_explicit
        )

    non_component_catalog_filtered = sum(
        1 for row in catalog_candidates
        if isinstance(row, dict) and is_non_component_catalog_candidate(row)
    )
    non_component_explicit_filtered = sum(
        1 for row in explicit_substitutes
        if isinstance(row, dict) and is_non_component_catalog_candidate(row)
    )
    discovery["non_component_catalog_filtered_count"] = non_component_catalog_filtered
    discovery["non_component_explicit_filtered_count"] = non_component_explicit_filtered
    if non_component_catalog_filtered or non_component_explicit_filtered:
        discovery["has_incomplete_evidence"] = True
        discovery["component_filter_applied"] = True

    # Per-provider retained after manufacturer/lineage filter (pre-dedup),
    # catalog channel only — never mix in explicit substitutions.
    catalog_retained_by_source = _count_by_source(catalog_candidates)
    explicit_retained_by_source = _count_by_source(explicit_substitutes)
    for source_name, status in discovery["providers"].items():
        if not isinstance(status, dict):
            continue
        status["catalog_retained_count"] = int(
            catalog_retained_by_source.get(source_name, 0)
        )
        if "explicit_raw_count" in status or "explicit_count" in status:
            status["explicit_retained_count"] = int(
                explicit_retained_by_source.get(source_name, 0)
            )

    merged = merge_discovery_candidates(
        explicit_substitutes,
        catalog_candidates,
        original_mpn=requested,
    )
    catalog_retained = _unique_channel_count(merged, "catalog")
    explicit_retained = _unique_channel_count(merged, "explicit")
    # Refresh per-provider retained from unique post-dedup merged rows.
    catalog_merged_by_source: dict[str, set[str]] = {}
    explicit_merged_by_source: dict[str, set[str]] = {}
    for row in merged:
        if not isinstance(row, dict):
            continue
        channel = str(row.get("discovery_channel") or "").casefold()
        source = str(row.get("source") or row.get("Supplier") or "").strip()
        key = normalize_mpn_for_comparison(
            str(row.get("manufacturer_part_number") or "")
        )
        if not source or not key:
            continue
        bucket = (
            catalog_merged_by_source
            if channel == "catalog"
            else explicit_merged_by_source if channel == "explicit" else None
        )
        if bucket is None:
            continue
        bucket.setdefault(source, set()).add(key)
    for source_name, status in discovery["providers"].items():
        if not isinstance(status, dict):
            continue
        status["catalog_retained_count"] = len(
            catalog_merged_by_source.get(source_name, set())
        )
        if "explicit_raw_count" in status or "explicit_count" in status:
            status["explicit_retained_count"] = len(
                explicit_merged_by_source.get(source_name, set())
            )

    discovery["explicit_count"] = len(explicit_substitutes)
    discovery["explicit_retained_count"] = explicit_retained
    discovery["catalog_count"] = len(catalog_candidates)
    discovery["catalog_retained_count"] = catalog_retained
    discovery["candidates"] = merged
    filter_bits: list[str] = []
    if manufacturer_filtered_catalog:
        filter_bits.append(
            f"{manufacturer_filtered_catalog} catalog leads removed by "
            "manufacturer/lineage filter"
        )
    if non_component_catalog_filtered:
        filter_bits.append(
            f"{non_component_catalog_filtered} catalog development tools, boards, "
            "modules, breakouts, or kits excluded as non-component listings"
        )
    if non_component_explicit_filtered:
        filter_bits.append(
            f"{non_component_explicit_filtered} supplier substitution leads excluded "
            "because they are development tools, boards, modules, breakouts, or kits"
        )
    catalog_dedup_removed = max(
        0,
        len(catalog_candidates) - non_component_catalog_filtered - catalog_retained,
    )
    if catalog_dedup_removed:
        filter_bits.append(
            f"{catalog_dedup_removed} duplicate or incomplete-MPN catalog leads removed"
        )
    if catalog_raw_total and catalog_retained < catalog_raw_total:
        filter_bits.append(
            f"{catalog_raw_total} raw catalog matches → {catalog_retained} retained"
        )
    discovery["catalog_filter_summary"] = "; ".join(dict.fromkeys(filter_bits))

    # Emit correlated catalog-search diagnostics only after all suppliers settle.
    retained = bool(merged)
    for source_name in catalog_zero_results:
        log_supplier_diagnostic(
            request_id=discovery_request_id,
            supplier=source_name,
            stage="catalog_search",
            provider_status=PROVIDER_PART_NOT_FOUND,
            subreason="zero_results",
            retained_candidates=retained,
        )
    for source_name, status, failure_exc in catalog_failures:
        provider_status = str(
            status.get("provider_status")
            or (
                classify_provider_exception(failure_exc)
                if failure_exc is not None
                else PROVIDER_ERROR
            )
        )
        log_supplier_diagnostic(
            request_id=discovery_request_id,
            supplier=source_name,
            stage="catalog_search",
            provider_status=provider_status,
            error_message=str(status.get("message") or ""),
            exception_type=str(
                status.get("exception_type")
                or (type(failure_exc).__name__ if failure_exc is not None else "")
            ),
            error=failure_exc,
            subreason=str(status.get("failure_subreason") or ""),
            retained_candidates=retained,
        )
    return discovery


def search_supplier_alternatives(part_number: str) -> list[dict]:
    """Return ranked supplier evidence without treating catalog matches as direct substitutes.

    Never stop discovery after the first distributor relationship. A valid
    direct substitute may coexist with catalog/family candidates that reveal
    ordering-code variants the substitutions endpoint did not return.
    """
    discovery = discover_alternative_candidates(part_number)
    return list(discovery.get("candidates") or [])


def default_aggregated_result(part_number: str, supplier_results: list) -> dict:
    provider_health = summarize_provider_health(supplier_results)
    return {
        "source": "No supplier match",
        "searched_part_number": part_number,
        "mpn": part_number,
        "manufacturer_part_number": part_number,
        "manufacturer": "",
        "description": "",
        "lifecycle_status": "Unknown",
        "stock_total": None,
        "supplier_count": None,
        "lead_time_weeks": None,
        "unit_price": 0.0,
        "has_alternates": False,
        "product_detail_url": "",
        "package": "",
        "pin_count": 0,
        "mounting_style": "",
        "total_market_stock": None,
        "stock_data_sources": [],
        "stock_data_complete": False,
        "lifecycle_evidence": [],
        "lifecycle_conflict": False,
        "lead_time_evidence": [],
        "compliance_evidence": {},
        "sources_available": "",
        "all_supplier_results": supplier_results,
        "provider_health": provider_health,
        "supplier_data_verified": provider_health["has_verified_data"],
        "voltage_range": "",
        "architecture": "",
        "channel_count": 0,
        "supply_voltage_min": None,
        "supply_voltage_max": None,
        "bandwidth_mhz": None,
        "slew_rate_v_us": None,
    }


def _compliance_reading(kind: str, value: str) -> tuple[str, str]:
    """Map common distributor wording to a cautious semantic result.

    The raw supplier wording is preserved on every reading. This key only
    decides whether two declarations are contradictory; it is not a Cadivor
    compliance determination.
    """
    import re

    text = " ".join(str(value or "").strip().casefold().split())
    compact = re.sub(r"[^a-z0-9]+", "", text)
    unknown = {
        "", "unknown", "tba", "tbd", "not stated", "not reported",
        "not provided", "not available", "pending", "n/a", "na",
    }
    if text in unknown or compact in {"unknown", "tba", "tbd", "pending", "na"}:
        return "unknown", ""

    if kind == "rohs":
        if "compliant" in compact and "exempt" in compact:
            return "compliant", "exemption"
        if any(term in compact for term in ("noncompliant", "notcompliant", "notrohscompliant", "notcompliance")):
            return "noncompliant", ""
        if compact in {"no", "false"}:
            return "noncompliant", ""
        if "compliant" in compact or compact in {"yes", "true"}:
            return "compliant", ""
    elif kind == "reach":
        if "unaffected" in compact or "notaffected" in compact:
            return "unaffected", ""
        if "affected" in compact or "present" in compact:
            return "affected", ""
        # Generic "compliant" and yes/no declarations do not establish REACH
        # SVHC affected/unaffected status. Preserve them without inferring it.
    elif kind == "pfas":
        if any(term in compact for term in ("pfasfree", "nopfas", "notdetected", "nonepresent")):
            return "not_reported_present", ""
        if any(term in compact for term in ("pfasdetected", "containspfas", "pfaspresent")):
            return "reported_present", ""
    return f"unclassified:{compact}", ""


def _aggregate_compliance_evidence(results: list[dict]) -> dict[str, dict]:
    """Preserve raw supplier declarations and distinguish gaps from conflicts."""
    output: dict[str, dict] = {}
    for kind in ("rohs", "reach", "pfas"):
        readings = []
        for result in results:
            root = result.get("compliance_evidence")
            node = root.get(kind) if isinstance(root, dict) else None
            if not isinstance(node, dict):
                continue
            value = str(node.get("reported_value") or node.get("status") or "").strip()
            if not value:
                continue
            evidence = dict(node)
            evidence.setdefault("source", str(result.get("source") or ""))
            evidence.setdefault("manufacturer", str(result.get("manufacturer") or ""))
            evidence.setdefault(
                "mpn", str(result.get("manufacturer_part_number") or "")
            )
            evidence.setdefault("retrieved_at", str(result.get("retrieved_at") or ""))
            evidence.setdefault(
                "source_url", str(result.get("product_detail_url") or "")
            )
            readings.append(evidence)
        if not readings:
            continue
        semantic_readings = [
            _compliance_reading(
                kind,
                str(reading.get("reported_value") or reading.get("status") or ""),
            )
            for reading in readings
        ]
        claims = {
            key for key, _qualifier in semantic_readings
            if key != "unknown" and not key.startswith("unclassified:")
        }
        qualifiers = {
            qualifier for key, qualifier in semantic_readings
            if key in claims and qualifier
        }
        has_unknown = any(key == "unknown" for key, _qualifier in semantic_readings)
        has_unclassified = any(
            key.startswith("unclassified:") for key, _qualifier in semantic_readings
        )
        sources = list(dict.fromkeys(
            str(reading.get("source") or "").strip()
            for reading in readings
            if str(reading.get("source") or "").strip()
        ))
        retrieved_at = max(
            (str(reading.get("retrieved_at") or "").strip() for reading in readings),
            default="",
        )
        primary = readings[0]
        conflict = len(claims) > 1
        partial = not conflict and bool(
            (has_unknown and claims)
            or has_unclassified
            or qualifiers
        )
        if conflict:
            reported_value = "Conflicting supplier declarations"
        elif partial and claims:
            reported_value = "Supplier declarations are partial; review the source values"
        elif len(qualifiers) == 1 and "exemption" in qualifiers:
            reported_value = "Supplier reports RoHS compliance; an exemption is noted"
        elif claims == {"compliant"}:
            reported_value = "Supplier reports RoHS compliant"
        elif claims == {"unaffected"}:
            reported_value = "Supplier reports REACH unaffected"
        elif claims == {"affected"}:
            reported_value = "Supplier reports REACH affected"
        elif claims == {"not_reported_present"}:
            reported_value = "Supplier reports no PFAS detected/present"
        elif claims == {"reported_present"}:
            reported_value = "Supplier reports PFAS detected/present"
        elif len(claims) == 1:
            reported_value = str(readings[0].get("reported_value") or readings[0].get("status") or "").strip()
        else:
            reported_value = str(readings[0].get("reported_value") or readings[0].get("status") or "").strip()

        if conflict or partial:
            output[kind] = {
                **primary,
                "reported_value": reported_value,
                "conflict": conflict,
                "partial": partial,
                "review_note": (
                    f"Supplier records make opposing {kind.upper()} declarations; review the raw values."
                    if conflict
                    else f"Supplier {kind.upper()} coverage is partial or qualified; review the raw values."
                ),
                "reported_values": readings,
                "sources": readings,
                "source": ", ".join(sources),
                "retrieved_at": retrieved_at,
                "evidence_class": "live-authorized-supplier",
            }
        else:
            output[kind] = {
                **primary,
                "reported_value": reported_value,
                "conflict": False,
                "partial": False,
                "sources": readings,
                "source": ", ".join(sources) or str(primary.get("source") or ""),
                "retrieved_at": retrieved_at,
                "evidence_class": "live-authorized-supplier",
            }
    return output
