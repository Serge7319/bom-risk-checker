"""Supplier provider health and degraded-data provenance helpers."""
from __future__ import annotations

import re
from typing import Any

from src.configuration_errors import ConfigurationError

PROVIDER_AVAILABLE = "AVAILABLE"
PROVIDER_SKIPPED = "SKIPPED_BY_POLICY"
PROVIDER_PART_NOT_FOUND = "PART_NOT_FOUND"
PROVIDER_NOT_CONFIGURED = "NOT_CONFIGURED"
PROVIDER_TIMEOUT = "TIMEOUT"
PROVIDER_RATE_LIMITED = "RATE_LIMITED"
PROVIDER_ERROR = "PROVIDER_ERROR"

_FAILURE_STATUSES = {
    PROVIDER_NOT_CONFIGURED,
    PROVIDER_TIMEOUT,
    PROVIDER_RATE_LIMITED,
    PROVIDER_ERROR,
}


def _strip_urls_and_query_secrets(message: str) -> str:
    """Remove credentialed URLs/query strings before user-facing sanitization."""
    text = str(message or "")
    text = re.sub(r"https?://\S+", "", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)\b(?:api[_-]?key|token|client_secret|password|authorization)=[^&\s]+",
        "",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def classify_provider_exception(error: Exception) -> str:
    if isinstance(error, ConfigurationError):
        return PROVIDER_NOT_CONFIGURED

    message = str(error or "").lower()
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int) and status == 429:
        return PROVIDER_RATE_LIMITED
    if "timeout" in message or "timed out" in message:
        return PROVIDER_TIMEOUT
    if "429" in message or "rate limit" in message or "too many requests" in message:
        return PROVIDER_RATE_LIMITED
    if isinstance(status, int) and status in {401, 403}:
        return PROVIDER_ERROR
    if "401" in message or "403" in message or "unauthorized" in message:
        return PROVIDER_ERROR
    return PROVIDER_ERROR


def sanitize_provider_message(error: Exception | str | None) -> str:
    """Return a user-safe provider message without secrets or raw internals."""
    if error is None:
        return "Supplier lookup failed."
    text = str(error).strip()
    if not text:
        return "Supplier lookup failed."
    # Strip credentialed URLs/query params before secret-marker checks so a
    # Newark/Element14 apiKey query string does not become an auth diagnosis.
    cleaned = _strip_urls_and_query_secrets(text)
    lowered = cleaned.lower()
    secret_markers = (
        "api_key",
        "apikey",
        "authorization",
        "bearer ",
        "client_secret",
        "password",
        "token=",
        " token",
        "token ",
    )
    if any(marker in lowered for marker in secret_markers):
        return "Supplier authentication or configuration failed."
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int) and status >= 500:
        return "Supplier lookup failed."
    if isinstance(status, int) and status in {401, 403}:
        return "Supplier authentication or configuration failed."
    if len(cleaned) > 160 or not cleaned:
        return "Supplier lookup failed."
    return cleaned


def provider_status_label(status: str) -> str:
    labels = {
        PROVIDER_AVAILABLE: "available",
        PROVIDER_SKIPPED: "not checked",
        PROVIDER_PART_NOT_FOUND: "part not found",
        PROVIDER_NOT_CONFIGURED: "not configured",
        PROVIDER_TIMEOUT: "timed out",
        PROVIDER_RATE_LIMITED: "rate limited",
        PROVIDER_ERROR: "provider error",
    }
    return labels.get(status, "unknown")


def summarize_provider_health(supplier_results: list[dict[str, Any]]) -> dict[str, Any]:
    configured = [
        result for result in supplier_results
        if result.get("provider_status") != PROVIDER_NOT_CONFIGURED
    ]
    available = [
        result for result in supplier_results
        if result.get("provider_status") == PROVIDER_AVAILABLE
    ]
    failed = [
        result for result in supplier_results
        if result.get("provider_status") in _FAILURE_STATUSES
        and result.get("provider_status") != PROVIDER_NOT_CONFIGURED
    ]
    part_not_found = [
        result for result in supplier_results
        if result.get("provider_status") == PROVIDER_PART_NOT_FOUND
    ]

    skipped_sources = sorted(str(row.get("source") or "Supplier") for row in supplier_results
                             if row.get("provider_status") == PROVIDER_SKIPPED)
    configured_count = len(configured)
    successful_count = len(available)
    # A no-hit is still a completed supplier response. Keep it separate from
    # an exact match and from a provider outage so the report never says that
    # a responding API failed to respond.
    responded_count = successful_count + len(part_not_found)
    has_verified_data = successful_count > 0

    failed_sources = sorted(
        {
            str(result.get("source") or "Supplier").strip()
            for result in failed
            if str(result.get("source") or "").strip()
        }
    )
    available_sources = sorted(
        str(result.get("source") or "Supplier").strip()
        for result in available
        if str(result.get("source") or "").strip()
    )
    not_configured_sources = sorted(
        str(result.get("source") or "Supplier").strip()
        for result in supplier_results
        if result.get("provider_status") == PROVIDER_NOT_CONFIGURED
        and str(result.get("source") or "").strip()
    )

    if configured_count == 0:
        summary_message = "No supplier integrations are configured for this analysis."
    elif has_verified_data and failed:
        summary_message = (
            f"{successful_count} of {configured_count} configured supplier sources returned an exact part match; "
            f"{len(part_not_found)} returned no matching part and {len(failed)} were unavailable."
        )
    elif has_verified_data:
        summary_message = (
            f"{successful_count} of {configured_count} configured supplier sources returned an exact part match; "
            f"{len(part_not_found)} returned no matching part."
        )
    elif failed and not part_not_found:
        summary_message = "Supplier data could not be verified during this analysis."
    elif failed and part_not_found:
        summary_message = (
            f"No exact part match was returned; {len(part_not_found)} supplier sources returned no match "
            f"and {len(failed)} were unavailable."
        )
    elif part_not_found and not failed:
        summary_message = (
            f"No configured supplier returned a matching part record; "
            f"all {responded_count} configured source(s) responded."
        )
    else:
        summary_message = "Supplier data could not be verified during this analysis."

    if skipped_sources:
        summary_message += f" Not checked by policy: {', '.join(skipped_sources)}."

    return {
        "skipped_sources": skipped_sources,
        "configured_count": configured_count,
        "successful_count": successful_count,
        "responded_count": responded_count,
        "no_match_count": len(part_not_found),
        "failed_count": len(failed),
        "part_not_found_count": len(part_not_found),
        "failed_sources": failed_sources,
        "available_sources": available_sources,
        "not_configured_sources": not_configured_sources,
        "has_verified_data": has_verified_data,
        "summary_message": summary_message,
    }


def unverified_supplier_reason_replacements() -> dict[str, str]:
    """Map misleading verified-style risk reasons to unverified wording."""
    return {
        "No stock available": "Stock could not be verified during this analysis",
        "Single-source supply risk": "Supplier coverage could not be verified during this analysis",
        "Limited supplier diversity": "Supplier diversity could not be verified during this analysis",
        "Limited supplier diversity with constrained inventory": (
            "Supplier diversity and inventory could not be verified during this analysis"
        ),
        "Lifecycle status is unknown": "Lifecycle status could not be verified during this analysis",
        "No alternate parts found": "Alternate availability could not be verified during this analysis",
    }
