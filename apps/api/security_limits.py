"""Shared rate limits for sensitive API operations."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class RateLimitUnavailable(Exception):
    pass


def client_address(request) -> str:
    # Railway supplies X-Real-IP at its public edge. Do not trust arbitrary
    # X-Forwarded-For values. Local requests use the ASGI peer address.
    if os.environ.get("RAILWAY_ENVIRONMENT_ID") and request.headers.get("x-railway-request-id"):
        candidate = request.headers.get("x-real-ip") or ""
    else:
        candidate = request.client.host if request.client else ""
    try:
        return str(ipaddress.ip_address(candidate.strip()))
    except ValueError:
        return "unknown"


def allowed(bucket: str, identity: str, limit: int, window: int) -> bool:
    from apps.api import supabase_auth

    url = supabase_auth.supabase_url().rstrip("/")
    key = supabase_auth.supabase_service_role_key()
    if not url or not key or not identity:
        raise RateLimitUnavailable("Rate limiting is unavailable.")
    identity_hash = hmac.new(
        key.encode(), (bucket + "\\0" + identity).encode(), hashlib.sha256
    ).hexdigest()
    req = Request(
        url + "/rest/v1/rpc/cadivor_rate_limit_hit",
        data=json.dumps({
            "p_bucket": bucket, "p_identity_hash": identity_hash,
            "p_limit": limit, "p_window": window,
        }).encode(),
        headers={
            "apikey": key, "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=4) as response:
            result = json.loads(response.read(1024))
        if not isinstance(result, bool):
            raise ValueError("Invalid rate limit response")
        return result
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        raise RateLimitUnavailable("Rate limiting is temporarily unavailable.") from exc
