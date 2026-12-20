"""Bounded reuse of Home risk assessments for identical saved evidence."""
from collections import OrderedDict
from hashlib import sha256
import json
from threading import Lock
from time import monotonic
from typing import Any

from src.risk_engine import calculate_risk

_LOCK = Lock()
_CACHE: OrderedDict[tuple[str, str, bytes], tuple[float, list[dict[str, Any]]]] = OrderedDict()
_TTL_SECONDS = 30
_MAX_REPORTS = 64
_MAX_PARTS = 8192


def home_report_assessments(
    workspace_id: str, report_id: str, parts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return read-only assessments, keyed by the complete current evidence.

    The short expiry also allows timestamp-dependent evidence checks to refresh.
    Large reports bypass the cache to keep memory use bounded.
    """
    if not parts or len(parts) > _MAX_PARTS:
        return [calculate_risk(part) for part in parts]
    try:
        encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str).encode()
        key = (workspace_id, report_id, sha256(encoded).digest())
    except (TypeError, ValueError):
        return [calculate_risk(part) for part in parts]
    now = monotonic()
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < _TTL_SECONDS:
            _CACHE.move_to_end(key)
            return cached[1]
        if cached:
            del _CACHE[key]
    result = [calculate_risk(part) for part in parts]
    with _LOCK:
        _CACHE[key] = (now, result)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _MAX_REPORTS or sum(len(item[1]) for item in _CACHE.values()) > _MAX_PARTS:
            _CACHE.popitem(last=False)
    return result
