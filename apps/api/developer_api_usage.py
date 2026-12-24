"""Atomic workspace-level monthly developer API request accounting."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class UsageUnavailable(Exception):
    """The monthly allowance could not be checked safely."""


def consume(workspace_id: str, limit: int) -> bool:
    from apps.api import supabase_auth

    url = supabase_auth.supabase_url().rstrip("/")
    key = supabase_auth.supabase_service_role_key()
    if not url or not key or not workspace_id or limit < 1:
        raise UsageUnavailable("API usage metering is not configured.")
    request = Request(
        url + "/rest/v1/rpc/cadivor_consume_developer_api_request",
        data=json.dumps({"p_workspace_id": workspace_id, "p_limit": limit}).encode(),
        headers={"apikey": key, "Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=4) as response:
            result = json.loads(response.read(1024))
        if not isinstance(result, bool):
            raise ValueError("Invalid API usage response")
        return result
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        raise UsageUnavailable("API usage metering is temporarily unavailable.") from exc
