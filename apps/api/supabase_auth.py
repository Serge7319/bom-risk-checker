"""Production Cadivor Supabase Auth for the Next.js migration API.

Verifies Supabase-issued access tokens server-side via Auth ``get_user`` using
the anon/publishable key. The API uses a service-role client only for restricted
billing-profile writes after a verified sign-in; that key never reaches the web
client. Workspace membership is stored only in the dedicated
``CADIVOR_MIGRATION_DATABASE_URL`` store — not in Streamlit production tables.

Sandbox HS256 auth remains in ``apps.api.sandbox_auth`` and stays fail-closed
when ``is_production_runtime()`` is true.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from typing import Any, Callable

from apps.api.sandbox_auth import (
    AuthContext,
    AuthError,
    AuthNotConfiguredError,
    get_auth_store,
    is_production_runtime,
)
from apps.api.workspace_store import migration_database_url

_TEST_WORKSPACE_PREFIX = "ws-next-prod-test"
TRIAL_DAYS = 14
_ENTITLEMENT_CACHE_TTL_SECONDS = 20
_ENTITLEMENT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ENTITLEMENT_CACHE_LOCK = threading.RLock()
_ENTITLEMENT_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="auth-entitlements")
_ENTITLEMENT_INFLIGHT: dict[str, Future] = {}
_AUTH_READ_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="auth-runtime")
_AUTH_READ_SLOTS = threading.BoundedSemaphore(16)
_VERIFY_LOCK = threading.Lock()
_VERIFY_INFLIGHT: dict[str, Future] = {}
_MFA_FACTOR_CACHE_TTL_SECONDS = 5
_MFA_FACTOR_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_MFA_FACTOR_CACHE_LOCK = threading.RLock()
_AUTH_HTTP = threading.local()


def supabase_url() -> str:
    return (os.environ.get("SUPABASE_URL") or "").strip()


def supabase_anon_key() -> str:
    """Anon/publishable key only — never service_role."""
    return (
        (os.environ.get("SUPABASE_KEY") or "").strip()
        or (os.environ.get("SUPABASE_ANON_KEY") or "").strip()
    )


def supabase_service_role_key() -> str:
    """Return the server-only key used for verified billing-profile writes."""
    return (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()


def missing_config_vars() -> list[str]:
    """Return required env var *names* that are unset (never values)."""
    from apps.api.workspace_store import allow_ephemeral_file_store

    missing: list[str] = []
    if not supabase_url():
        missing.append("SUPABASE_URL")
    if not supabase_anon_key():
        missing.append("SUPABASE_KEY")
    # Dedicated migration Postgres is required on Railway; local/tests may use
    # the explicit ephemeral file store.
    if not migration_database_url() and not allow_ephemeral_file_store():
        missing.append("CADIVOR_MIGRATION_DATABASE_URL")
    return missing


def supabase_auth_configured() -> bool:
    return not missing_config_vars()


def signup_enabled() -> bool:
    """Signup stays off until an operator enables verified-email onboarding."""
    return (
        is_production_runtime()
        and (os.environ.get("CADIVOR_SELF_SERVE_SIGNUP_ENABLED") or "").strip() == "1"
        and (os.environ.get("CADIVOR_SIGNUP_EMAIL_CONFIRMATION_CONFIRMED") or "").strip() == "1"
        and (os.environ.get("CADIVOR_SIGNUP_ABUSE_PROTECTION_CONFIRMED") or "").strip() == "1"
        and supabase_auth_configured()
        and bool(supabase_service_role_key())
        and bool(_signup_redirect_url())
        and (os.environ.get("CADIVOR_SIGNUP_CAPTCHA_REQUIRED") or "").strip() != "1"
    )


def _signup_redirect_url() -> str:
    """Return a same-origin HTTPS confirmation URL, or empty when not safe."""
    value = (os.environ.get("CADIVOR_SIGNUP_REDIRECT_URL") or "").strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return ""
    origin = f"https://{parsed.netloc}".rstrip("/").lower()
    allowed = {
        item.strip().rstrip("/").lower()
        for item in (os.environ.get("CADIVOR_WEB_ORIGINS") or "").split(",")
        if item.strip()
    }
    return value if origin in allowed else ""


def _normalize_datetime(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _trial_fields(membership: dict[str, Any]) -> dict[str, Any]:
    started = _normalize_datetime(membership.get("trial_started_at"))
    ends = _normalize_datetime(membership.get("trial_ends_at"))
    if not started:
        started_dt = datetime.now(timezone.utc)
        started = started_dt.isoformat()
    else:
        started_dt = datetime.fromisoformat(started)
    if not ends:
        ends = (started_dt + timedelta(days=14)).isoformat()
    ends_dt = datetime.fromisoformat(ends)
    status = str(membership.get("subscription_status") or "trialing")
    remaining_seconds = (ends_dt - datetime.now(timezone.utc)).total_seconds()
    if status == "trialing" and remaining_seconds <= 0:
        status = "trial_expired"
    remaining_days = max(0, int((max(0.0, remaining_seconds) + 86399) // 86400))
    return {
        "trial_started_at": started,
        "trial_ends_at": ends,
        "trial_status": status,
        "trial_days_remaining": remaining_days,
    }


def account_entitlements(access_token: str) -> dict[str, Any]:
    """Read authoritative billing entitlements through the Supabase Edge Function.

    The Edge Function reads ``public.users`` with its service-role client after
    verifying this user's JWT. A profile row selected with the user's own JWT
    is not trusted for plan or role because ordinary profile-update policies
    must not become a billing authorization boundary.
    """
    from apps.api import subscription_billing_service

    cache_key = _token_fingerprint(access_token)
    now = time.monotonic()
    with _ENTITLEMENT_CACHE_LOCK:
        cached = _ENTITLEMENT_CACHE.get(cache_key)
        if cached and now - cached[0] < _ENTITLEMENT_CACHE_TTL_SECONDS:
            return dict(cached[1])

    try:
        result, status = subscription_billing_service.request_action(
            access_token=access_token,
            action="entitlements",
            timeout_seconds=5,
        )
    except subscription_billing_service.SubscriptionBillingError:
        snapshot = {"plan": "Subscription inactive"}
    else:
        if status != 200 or result.get("ok") is not True:
            snapshot = {"plan": "Subscription inactive"}
        else:
            allowed_plans = {
                "Student",
                "Trial",
                "Trial expired",
                "Grandfathered beta",
                "Subscription inactive",
                "Starter",
                "Professional",
                "Business",
                "Enterprise",
            }
            plan = str(result.get("plan") or "")
            if plan not in allowed_plans:
                plan = "Subscription inactive"
            snapshot = {"plan": plan, "pricing_version": "option_b" if result.get("pricing_version") == "option_b" else "legacy"}
            platform_role = str(result.get("role") or "").strip().lower()
            if platform_role in {"admin", "user"}:
                snapshot["platform_role"] = platform_role
            for field in (
                "trial_started_at",
                "trial_ends_at",
                "trial_status",
                "trial_days_remaining",
            ):
                if field in result:
                    snapshot[field] = result[field]
            if isinstance(result.get("api_access_addon_active"), bool):
                snapshot["api_access_addon_active"] = result["api_access_addon_active"]
            addon_capacity = result.get("monitored_parts_addon_capacity")
            if isinstance(addon_capacity, int) and not isinstance(addon_capacity, bool):
                snapshot["monitored_parts_addon_capacity"] = max(0, min(100_000, addon_capacity))
            credits = result.get("usage_credits")
            if isinstance(credits, dict):
                snapshot["usage_credits"] = {
                    key: max(0, int(value))
                    for key, value in credits.items()
                    if key in {"bom_analysis", "monitored_part"} and isinstance(value, (int, float))
                }

    with _ENTITLEMENT_CACHE_LOCK:
        _ENTITLEMENT_CACHE[cache_key] = (now, dict(snapshot))
        if len(_ENTITLEMENT_CACHE) > 512:
            expired = [
                key for key, (created, _) in _ENTITLEMENT_CACHE.items()
                if now - created >= _ENTITLEMENT_CACHE_TTL_SECONDS
            ]
            for key in expired:
                _ENTITLEMENT_CACHE.pop(key, None)
            while len(_ENTITLEMENT_CACHE) > 512:
                _ENTITLEMENT_CACHE.pop(next(iter(_ENTITLEMENT_CACHE)))
    return snapshot


def invalidate_account_entitlements(access_token: str) -> None:
    """Drop a cached billing snapshot after a successful billing mutation."""
    if not access_token:
        return
    with _ENTITLEMENT_CACHE_LOCK:
        _ENTITLEMENT_CACHE.pop(_token_fingerprint(access_token), None)


def trial_expired(context: dict[str, Any]) -> bool:
    """Expired trials may keep reading saved data but cannot run new analyses."""
    if str(context.get("trial_status") or "trialing") not in {"trialing", "trial_expired"}:
        return False
    if context.get("trial_status") == "trial_expired":
        return True
    end = _normalize_datetime(context.get("trial_ends_at"))
    return bool(end and datetime.now(timezone.utc) >= datetime.fromisoformat(end))


def describe_supabase_auth() -> dict[str, Any]:
    missing = missing_config_vars()
    ready = not missing
    service_role_ready = bool(supabase_service_role_key())
    setup_required = [f"Set {name} on the production Next API service only." for name in missing]
    if not service_role_ready:
        setup_required.append(
            "Set SUPABASE_SERVICE_ROLE_KEY on the production Next API service only; "
            "never set it on the Next web service."
        )
    if missing:
        setup_required.extend(
            [
                "CADIVOR_MIGRATION_DATABASE_URL must be a dedicated production "
                "migration Postgres — not the Streamlit Supabase database URL "
                "and not the sandbox migration DB.",
                "Keep CADIVOR_SANDBOX_AUTH_SECRET unset/unused on production; "
                "sandbox HS256 remains fail-closed.",
            ]
        )
    return {
        "mode": "supabase-jwt-membership" if ready else "unconfigured",
        "production_auth": True,
        "sandbox_only": False,
        "production_runtime": is_production_runtime(),
        "token_verification": "server-side-supabase-get-user" if ready else None,
        "workspace_source": "migration_membership_table" if ready else None,
        "client_workspace_id_trusted": False,
        "service_role_used": service_role_ready,
        "server_side_trial_provisioning_ready": service_role_ready,
        "migration_database_separate_from_streamlit_store": True,
        "missing_config_vars": missing,
        "setup_required": setup_required,
    }


def _require_configured() -> tuple[str, str]:
    missing = missing_config_vars()
    if missing:
        raise AuthNotConfiguredError(
            "Supabase Auth is not configured for this API. "
            f"Missing: {', '.join(missing)}"
        )
    return supabase_url(), supabase_anon_key()


def _client(*, flow_type: str | None = None):
    from supabase import create_client

    url, key = _require_configured()
    if flow_type:
        from supabase import ClientOptions

        return create_client(url, key, options=ClientOptions(flow_type=flow_type))
    return create_client(url, key)


def _service_role_client():
    """Create an API-only client for writes after Supabase Auth verified a user."""
    from supabase import create_client

    url = supabase_url()
    key = supabase_service_role_key()
    if not url:
        raise AuthNotConfiguredError(
            "Supabase URL is not configured for billing provisioning."
        )
    if not key:
        raise AuthNotConfiguredError("Server-side billing provisioning is not configured.")
    return create_client(url, key)


def _verified_jwt_claims(access_token: str) -> dict[str, Any]:
    """Read claims after Supabase Auth has validated the token with get_user()."""
    parts = (access_token or "").split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = parts[1].replace("-", "+").replace("_", "/")
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.b64decode(payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def require_admin_assurance(access_token: str) -> None:
    """Require aal2 for privileged operations after Supabase validates the token."""
    if _verified_jwt_claims(access_token).get("aal") != "aal2":
        raise AuthError(
            "Two-step verification is required for admin access. Set it up in Settings → Security, then sign in again.",
            403,
        )


def _mfa_factor_rows(
    access_token: str,
    user_id: str,
    *,
    force_refresh: bool = False,
) -> list[dict[str, str]]:
    """Read safe factor metadata from Supabase Auth; never cache TOTP secrets."""
    if not _verified_jwt_claims(access_token):
        # Supabase access tokens are JWTs. This also keeps isolated auth mocks
        # that use opaque fixture tokens from reaching the real Auth service.
        return []
    now = time.monotonic()
    with _MFA_FACTOR_CACHE_LOCK:
        cached = _MFA_FACTOR_CACHE.get(user_id)
        if (
            not force_refresh
            and cached is not None
            and now - cached[0] < _MFA_FACTOR_CACHE_TTL_SECONDS
        ):
            return [dict(row) for row in cached[1]]

    import urllib.request

    url, key = _require_configured()
    req = urllib.request.Request(
        # Supabase returns the signed-in user's MFA factors in the authenticated
        # user record. This is the same user-scoped source used by
        # supabase.auth.mfa.listFactors(); there is no GET /factors route.
        f"{url.rstrip('/')}/auth/v1/user",
        method="GET",
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": key,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:  # noqa: S310 — Auth host from env
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AuthError(
            "Cadivor could not verify your authenticator settings. Try again shortly.",
            503,
        ) from exc

    if not isinstance(payload, dict) or str(payload.get("id") or "").strip() != user_id:
        raise AuthError(
            "Cadivor could not verify your authenticator settings. Try again shortly.",
            503,
        )
    rows = payload.get("factors")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise AuthError(
            "Cadivor could not verify your authenticator settings. Try again shortly.",
            503,
        )

    safe_rows: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        factor_id = str(row.get("id") or "").strip()
        factor_type = str(row.get("factor_type") or row.get("type") or "").strip().lower()
        status = str(row.get("status") or "").strip().lower()
        if not factor_id or not factor_type or not status:
            continue
        safe_rows.append(
            {
                "id": factor_id,
                "factor_type": factor_type,
                "status": status,
                "friendly_name": str(row.get("friendly_name") or "Authenticator app")[:80],
            }
        )

    with _MFA_FACTOR_CACHE_LOCK:
        _MFA_FACTOR_CACHE[user_id] = (time.monotonic(), [dict(row) for row in safe_rows])
        if len(_MFA_FACTOR_CACHE) > 2048:
            for stale_id, (cached_at, _) in list(_MFA_FACTOR_CACHE.items()):
                if time.monotonic() - cached_at >= _MFA_FACTOR_CACHE_TTL_SECONDS:
                    _MFA_FACTOR_CACHE.pop(stale_id, None)
    return safe_rows


def _require_mfa_step_up(
    access_token: str,
    user_id: str,
    *,
    force_refresh: bool = False,
    verified_user: Any = None,
) -> None:
    claims = _verified_jwt_claims(access_token)
    if claims.get("aal", "aal1") == "aal2":
        return
    # resolve_bearer has just fetched this user from Supabase Auth. Its
    # response already contains the same factors returned by /auth/v1/user.
    # Reuse only that verified response to avoid a second network round trip.
    if verified_user is not None:
        actual_id = str((verified_user.get("id") if isinstance(verified_user, dict)
                         else getattr(verified_user, "id", "")) or "")
        if actual_id != user_id:
            raise AuthError("Cadivor could not verify your authenticator settings.", 503)
        factors = (verified_user.get("factors") if isinstance(verified_user, dict)
                   else getattr(verified_user, "factors", None))
        if factors is not None and not isinstance(factors, list):
            raise AuthError("Cadivor could not verify your authenticator settings.", 503)
        verified_totp = [
            factor for factor in (factors or [])
            if str((factor.get("factor_type") or factor.get("type") if isinstance(factor, dict)
                    else getattr(factor, "factor_type", "")) or "").lower() == "totp"
            and str((factor.get("status") if isinstance(factor, dict)
                     else getattr(factor, "status", "")) or "").lower() == "verified"
        ]
    else:
        verified_totp = [
            row for row in _mfa_factor_rows(access_token, user_id, force_refresh=force_refresh)
            if row["factor_type"] == "totp" and row["status"] == "verified"
        ]
    if verified_totp:
        raise AuthError(
            "Enter a current authenticator code to finish signing in.",
            401,
        )


def mfa_status(access_token: str, user_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
    factors = [
        row
        for row in _mfa_factor_rows(access_token, user_id, force_refresh=force_refresh)
        if row["factor_type"] == "totp"
    ]
    enabled = any(row["status"] == "verified" for row in factors)
    return {
        "status": "enabled" if enabled else "not_enabled",
        "enabled": enabled,
        "label": (
            "Enabled · authenticator app"
            if enabled
            else "Optional · not enabled"
        ),
        "factors": factors,
        "recovery_note": (
            "Supabase does not issue recovery codes. Add a backup authenticator "
            "on a separate device before relying on two-step verification."
        ),
    }


def _pending_mfa_login(
    access_token: str,
    user_id: str,
    email: str,
    *,
    refresh_token: str = "",
    expires_in: int = 3600,
) -> dict[str, Any] | None:
    """Return a limited pending session when a verified TOTP must be completed."""
    claims = _verified_jwt_claims(access_token)
    if claims.get("aal", "aal1") == "aal2":
        return None
    verified_totp = [
        row
        for row in _mfa_factor_rows(access_token, user_id, force_refresh=True)
        if row["factor_type"] == "totp" and row["status"] == "verified"
    ]
    if not verified_totp:
        return None
    return {
        "mfa_required": True,
        "access_token": access_token,
        **({"refresh_token": refresh_token} if refresh_token else {}),
        "token_type": "bearer",
        "expires_in": expires_in,
        "email": email,
        "user_id": user_id,
        "mfa_factors": verified_totp,
        "mode": "supabase-jwt",
    }


def _user_scoped_client(access_token: str):
    """Anon-key client authorized as this user for scoped reads and RLS-aware RPCs."""
    client = _client()
    token = (access_token or "").strip()
    if not token:
        raise AuthError("Missing bearer token")
    try:
        client.postgrest.auth(token)
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Could not authorize the billing profile client", 503) from exc
    return client


def _rpc(access_token: str, function_name: str, payload: dict[str, Any] | None = None) -> Any:
    """Call an RLS-aware PostgREST RPC with the caller's bearer token."""
    client = _user_scoped_client(access_token)
    try:
        result = client.rpc(function_name, payload or {}).execute()
    except Exception as exc:  # noqa: BLE001
        message = str(getattr(exc, "message", "") or exc).strip()
        normalized = message.lower()
        code = str(getattr(exc, "code", "") or "").strip().upper()
        status = int(getattr(exc, "status_code", 0) or 0)
        if status in {401, 403} or "administrator access is required" in normalized:
            raise AuthError("Platform administrator access is required.", 403)
        if (
            "must retain at least one administrator" in normalized
            or "must retain at least one active administrator" in normalized
            or "active member to receive ownership" in normalized
            or "account deletion is pending" in normalized
        ):
            raise AuthError(message, 409)
        if "user was not found" in normalized or "account was not found" in normalized:
            raise AuthError("Account not found.", 404)
        if status == 404 or code == "PGRST202" or "could not find the function" in normalized:
            raise AuthError("Account management is not available until the database migration is applied.", 503)
        if message:
            raise AuthError(message[:300], 400 if status and status < 500 else 503)
        raise AuthError("Account management is temporarily unavailable.", 503) from exc
    return getattr(result, "data", result)


def admin_runtime_access(access_token: str) -> dict[str, Any]:
    """Read the caller's active-account and maintenance state from Supabase."""
    result = _rpc(access_token, "cadivor_admin_runtime_access")
    if not isinstance(result, list) or not result or not isinstance(result[0], dict):
        raise AuthError("Platform access could not be verified.", 503)
    access = result[0]
    if not isinstance(access.get("maintenance_mode"), bool):
        raise AuthError("Platform availability could not be verified.", 503)
    return access


def require_active_account(access_token: str) -> dict[str, Any]:
    """Reject suspended accounts and return their trusted runtime state."""
    access = admin_runtime_access(access_token)
    return _check_active_access(access)


def _check_active_access(access: dict[str, Any]) -> dict[str, Any]:
    status = str(access.get("account_status") or "").strip().lower()
    if status == "suspended":
        raise AuthError("This account is suspended. Contact Cadivor support for help.", 403)
    if status != "active":
        raise AuthError("Account access could not be verified.", 503)
    return access


def _workspace_auth_request(method: str, path: str, token: str) -> Any:
    """Reuse TLS connections without sharing mutable user headers between requests."""
    import requests

    url, key = _require_configured()
    session = getattr(_AUTH_HTTP, "session", None)
    if session is None:
        session = requests.Session()
        _AUTH_HTTP.session = session
    try:
        session.cookies.clear()
        response = session.request(
            method, url.rstrip("/") + path,
            headers={"apikey": key, "Authorization": "Bearer " + token, "Accept": "application/json"},
            timeout=(3.05, 10), allow_redirects=False,
            **({"json": {}} if method == "POST" else {}),
        )
        if response.status_code in (401, 403):
            raise AuthError("Invalid token", 401)
        if response.status_code != 200:
            raise ValueError("Auth provider rejected request")
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise AuthError("Workspace authentication could not be verified.", 503) from exc
    finally:
        session.cookies.clear()


def _workspace_runtime_access(access_token: str) -> dict[str, Any]:
    rows = _workspace_auth_request("POST", "/rest/v1/rpc/cadivor_admin_runtime_access", access_token)
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict) or not isinstance(rows[0].get("maintenance_mode"), bool):
        raise AuthError("Platform availability could not be verified.", 503)
    return _check_active_access(rows[0])


def admin_platform_overview(access_token: str) -> dict[str, Any]:
    result = _rpc(access_token, "cadivor_admin_overview")
    if not isinstance(result, list) or not result or not isinstance(result[0], dict):
        raise AuthError("Platform settings could not be loaded.", 503)
    planned = _rpc(access_token, "cadivor_admin_get_planned_maintenance")
    if not isinstance(planned, list) or not planned or not isinstance(planned[0], dict):
        raise AuthError("Planned maintenance settings could not be loaded.", 503)
    return {**result[0], **planned[0]}


def admin_set_planned_maintenance(
    *,
    access_token: str,
    message: str,
    starts_at: str | None,
    ends_at: str | None,
) -> None:
    _rpc(
        access_token,
        "cadivor_admin_set_planned_maintenance",
        {
            "next_message": message,
            "next_starts_at": starts_at,
            "next_ends_at": ends_at,
        },
    )


def public_service_status() -> dict[str, Any]:
    """Read the minimal public status fields under anon RLS and column grants."""
    response = (
        _client()
        .table("admin_platform_settings")
        .select(
            "maintenance_mode,maintenance_message,planned_maintenance_message,"
            "planned_maintenance_starts_at,planned_maintenance_ends_at"
        )
        .eq("singleton", True)
        .limit(1)
        .execute()
    )
    rows = getattr(response, "data", response)
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise AuthError("Cadivor service status is temporarily unavailable.", 503)
    status = rows[0]
    return {
        "maintenance_mode": bool(status.get("maintenance_mode")),
        "maintenance_message": str(status.get("maintenance_message") or ""),
        "planned_maintenance_message": str(status.get("planned_maintenance_message") or ""),
        "planned_maintenance_starts_at": _normalize_datetime(
            status.get("planned_maintenance_starts_at")
        ),
        "planned_maintenance_ends_at": _normalize_datetime(
            status.get("planned_maintenance_ends_at")
        ),
    }


def admin_set_maintenance_mode(
    *, access_token: str, enabled: bool, message: str
) -> None:
    _rpc(
        access_token,
        "cadivor_admin_set_maintenance",
        {"next_enabled": bool(enabled), "next_message": message},
    )


def admin_list_accounts(access_token: str) -> list[dict[str, Any]]:
    result = _rpc(access_token, "cadivor_admin_list_users_v2")
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise AuthError("The account list could not be loaded.", 503)
    return result


def admin_get_account_profile(*, access_token: str, target_user_id: str) -> dict[str, Any]:
    result = _rpc(
        access_token,
        "cadivor_admin_get_user_profile_v1",
        {"target_user_id": target_user_id},
    )
    if not isinstance(result, dict) or not result.get("id"):
        raise AuthError("Account not found.", 404)
    return result


def admin_set_account_status(
    *, access_token: str, target_user_id: str, status: str, reason: str = ""
) -> None:
    _rpc(
        access_token,
        "cadivor_admin_set_account_status",
        {
            "target_user_id": target_user_id,
            "next_status": status,
            "reason": reason,
        },
    )


def _token_fingerprint(access_token: str) -> str:
    return hashlib.sha256(access_token.encode("utf-8")).hexdigest()


def _start_entitlements(access_token: str) -> Future:
    """Share one billing read across concurrent requests for a verified token."""
    key = _token_fingerprint(access_token)
    with _ENTITLEMENT_CACHE_LOCK:
        cached = _ENTITLEMENT_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < _ENTITLEMENT_CACHE_TTL_SECONDS:
            ready = Future()
            ready.set_result(dict(cached[1]))
            return ready
        existing = _ENTITLEMENT_INFLIGHT.get(key)
        if existing is not None:
            return existing
        future = _ENTITLEMENT_EXECUTOR.submit(account_entitlements, access_token)
        _ENTITLEMENT_INFLIGHT[key] = future
        def finished(done):
            with _ENTITLEMENT_CACHE_LOCK:
                if _ENTITLEMENT_INFLIGHT.get(key) is done:
                    _ENTITLEMENT_INFLIGHT.pop(key, None)
        future.add_done_callback(finished)
        return future


def _clear_entitlement_cache(access_token: str) -> None:
    with _ENTITLEMENT_CACHE_LOCK:
        _ENTITLEMENT_CACHE.pop(_token_fingerprint(access_token), None)


def _subscription_status_for_plan(plan: str) -> str:
    normalized = str(plan or "").strip().lower()
    if normalized == "trial":
        return "trialing"
    if normalized in {"trial expired", "expired trial"}:
        return "trial_expired"
    if normalized in {
        "starter",
        "professional",
        "business",
        "enterprise",
        "student",
        "grandfathered beta",
    }:
        return "active"
    return "inactive"


def _sync_membership_with_billing_profile(
    *,
    user_id: str,
    profile: dict[str, Any],
) -> dict[str, Any] | None:
    """Copy billing plan/trial fields onto the migration membership row."""
    plan = str(profile.get("plan") or "Subscription inactive").strip()
    started = _normalize_datetime(profile.get("trial_started_at"))
    ends = _normalize_datetime(profile.get("trial_ends_at"))
    return get_auth_store().sync_membership_from_billing(
        user_id=user_id,
        plan=plan,
        trial_started_at=started,
        trial_ends_at=ends,
        subscription_status=_subscription_status_for_plan(plan),
    )


def provision_billing_after_verified_signin(
    *,
    access_token: str,
    user: Any,
) -> dict[str, Any]:
    """Ensure ``public.users`` Trial (or report-only inactive) once after verify.

    Call only from the password sign-in path after email verification — not from
    bearer resolution. Idempotent under repeat and concurrent sign-ins: never
    overwrites paid, Student, or grandfathered rows. One-time-report signup
    metadata yields Subscription inactive (no trial). Syncs migration membership
    so billing and entitlements agree. Failures raise a clear, retryable error.
    """
    from src.services.user_provisioning import (
        UserProvisioningError,
        ensure_user_profile,
    )

    if not user_email_verified(user):
        raise AuthError("Verify your email address before signing in", 403)

    user_id, _email = _user_payload(user)
    try:
        scoped = _user_scoped_client(access_token)
        profile, _created = ensure_user_profile(
            scoped,
            user,
            operation="next_api_verified_signin_provision",
            trusted_write_client_factory=_service_role_client,
        )
    except UserProvisioningError as exc:
        raise AuthError(str(exc) or "Could not start your trial. Sign in again.", 503) from exc
    except AuthError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AuthError(
            "Could not start your trial. Sign in again in a moment.",
            503,
        ) from exc

    if not isinstance(profile, dict):
        raise AuthError(
            "Could not start your trial. Sign in again in a moment.",
            503,
        )
    _sync_membership_with_billing_profile(user_id=user_id, profile=profile)
    _clear_entitlement_cache(access_token)
    return profile


def _workspace_ids_for_owner(user_id: str, email: str) -> tuple[str, str]:
    slug = re.sub(r"[^a-z0-9]+", "-", (email or "owner").lower()).strip("-")[:24] or "owner"
    short = re.sub(r"[^a-f0-9]", "", user_id.lower())[:12] or uuid.uuid4().hex[:12]
    workspace_id = f"{_TEST_WORKSPACE_PREFIX}-{short}"
    workspace_name = "Engineering workspace"
    return workspace_id, workspace_name


def _accept_invitations(
    user_id: str,
    email: str,
    *,
    strict: bool,
    prefer_invite_id: str | None = None,
) -> list[dict[str, Any]]:
    """Accept pending invitations for a verified, authenticated Supabase user.

    Callers have already established ``email_confirmed_at`` and the user id via
    Supabase ``get_user``; the invitation's workspace and role are resolved
    server-side. ``strict`` makes failures fatal - required before any
    personal-workspace provisioning so an unreadable invitation table can never
    be bypassed by silently creating an empty workspace.
    """
    from apps.api import team_service

    try:
        return team_service.accept_pending_invitations(
            user_id=user_id, email=email, prefer_invite_id=prefer_invite_id
        )
    except team_service.TeamError as exc:
        if strict:
            raise AuthError(exc.detail, exc.status_code) from exc
        return []
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise AuthError(
                "We could not check your workspace invitations. Try again shortly.", 503
            ) from exc
        return []


def ensure_owner_membership(
    *,
    user_id: str,
    email: str,
    plan: str = "Trial",
    workspace_name: str | None = None,
    allow_create: bool = False,
    accept_invites: str = "if_missing",
    prefer_invite_id: str | None = None,
    identity_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reuse a membership or provision an owner only when creation is explicitly allowed.

    Pending, unexpired invitations for the verified email are accepted *before*
    any personal workspace is created (``accept_invites`` is ``"if_missing"``,
    ``"always"``, or ``"never"``). Membership is authoritative in the migration
    database; see ``apps.api.team_service``.
    """
    if not user_id or not email:
        raise AuthError("Authenticated user missing id or email")
    if not migration_database_url():
        railway_env = (os.environ.get("RAILWAY_ENVIRONMENT") or "").strip()
        allow_file = (os.environ.get("CADIVOR_ALLOW_EPHEMERAL_FILE_STORE") or "").strip() == "1"
        if railway_env or not allow_file:
            raise AuthNotConfiguredError(
                "CADIVOR_MIGRATION_DATABASE_URL is required for Supabase membership"
            )
    store = get_auth_store()
    existing = (identity_snapshot.get("membership") if identity_snapshot is not None
                else store.membership_for_user(user_id))
    if accept_invites == "always" or (accept_invites == "if_missing" and not existing):
        accepted = _accept_invitations(
            user_id,
            email,
            strict=not existing,
            prefer_invite_id=prefer_invite_id,
        )
        if accepted:
            existing = store.membership_for_user(user_id)
            identity_snapshot = None
    if not existing and not allow_create:
        raise AuthError(
            "This account is not provisioned for Cadivor. Contact support for access.",
            403,
        )
    if not existing:
        require_work_email(email)
    if existing:
        workspace_id = str(existing["workspace_id"])
        existing_name = str(existing.get("workspace_name") or existing["workspace_id"])
        account = ((identity_snapshot.get("account") if identity_snapshot is not None
                    else store.find_user_by_email(email)) or {})
        stored_plan = (
            str(account.get("plan") or plan)
            if str(account.get("id") or "") == user_id
            else plan
        )
        return {
            "user_id": user_id,
            "email": email.strip().lower(),
            "workspace_id": workspace_id,
            "workspace": existing_name,
            "plan": stored_plan,
            **_trial_fields(existing),
        }
    else:
        workspace_id, existing_name = _workspace_ids_for_owner(user_id, email)
        desired_name = workspace_name or existing_name
    result = store.ensure_supabase_owner(
        user_id=user_id,
        email=email,
        workspace_id=workspace_id,
        workspace=desired_name,
        plan=plan,
    )
    return {
        "user_id": user_id,
        "email": email.strip().lower(),
        "workspace_id": str(result["workspace_id"]),
        "workspace": str(result.get("workspace") or desired_name),
        "plan": str(result.get("plan") or plan),
        **_trial_fields(result),
    }


def _user_payload(user: Any) -> tuple[str, str]:
    user_id = str(
        getattr(user, "id", None)
        or (user.get("id") if isinstance(user, dict) else "")
        or ""
    )
    email = str(
        getattr(user, "email", None)
        or (user.get("email") if isinstance(user, dict) else "")
        or ""
    ).strip().lower()
    if not user_id or not email:
        raise AuthError("Supabase user missing id or email")
    return user_id, email


def user_workspace_name(user: Any) -> str | None:
    metadata = getattr(user, "user_metadata", None) or (
        user.get("user_metadata") if isinstance(user, dict) else None
    )
    if not isinstance(metadata, dict):
        return None
    value = " ".join(str(metadata.get("workspace_name") or "").split())
    return value[:80] or None


def user_email_verified(user: Any) -> bool:
    for key in ("email_confirmed_at", "confirmed_at"):
        value = getattr(user, key, None) or (
            user.get(key) if isinstance(user, dict) else None
        )
        if value:
            return True
    return False


WORK_EMAIL_MESSAGE = "Please enter a valid work email address to unlock full audit details or create a workspace."


def require_work_email(email: str) -> str:
    """Use the same policy as the Auth hook, including operator exceptions."""
    normalized = (email or "").strip().lower()
    if len(normalized) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
        raise AuthError(WORK_EMAIL_MESSAGE, 400)
    try:
        allowed = _client().rpc("cadivor_valid_work_email", {"address": normalized}).execute().data
    except Exception as exc:  # noqa: BLE001
        raise AuthNotConfiguredError("Work email validation is temporarily unavailable.") from exc
    if allowed is not True:
        raise AuthError(WORK_EMAIL_MESSAGE, 400)
    return normalized


def validate_signup_fields(
    email: str,
    password: str,
    workspace_name: str,
    *,
    captcha_token: str | None = None,
) -> tuple[str, str, str | None]:
    """Validate signup payload + CAPTCHA before consent or account creation."""
    email_n = (email or "").strip().lower()
    workspace_n = " ".join((workspace_name or "").split())
    token = (captcha_token or "").strip() or None
    email_n = require_work_email(email_n)
    if len(password or "") < 12:
        raise AuthError("Use a password with at least 12 characters", 400)
    if not workspace_n or len(workspace_n) > 80:
        raise AuthError("Enter a workspace name of 1 to 80 characters", 400)
    captcha_required = (os.environ.get("CADIVOR_SIGNUP_CAPTCHA_REQUIRED") or "").strip() == "1"
    if captcha_required and not token:
        raise AuthError("Complete the security check and try again", 400)
    return email_n, workspace_n, token


def signup(
    email: str,
    password: str,
    workspace_name: str,
    *,
    captcha_token: str | None = None,
    marketing_attribution: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Request Supabase's verified-email signup; provision after verified login.

    Returns ``{"user_id": ...|None, "email": ...}``. ``user_id`` is set when
    Supabase returns a user object (common when email confirmation is required
    and no session is issued yet).
    """
    if not signup_enabled():
        raise AuthNotConfiguredError("Self-serve signup is not enabled")
    email_n, workspace_n, captcha_token = validate_signup_fields(
        email, password, workspace_name, captcha_token=captcha_token
    )
    _validate_new_password(password)
    from src.signup_intent import standard_trial_signup_metadata

    user_metadata: dict[str, Any] = {
        "workspace_name": workspace_n,
        **standard_trial_signup_metadata(),
    }
    if marketing_attribution:
        from apps.api.marketing_attribution import sanitize_marketing_attribution

        clean_attribution = sanitize_marketing_attribution(marketing_attribution)
        if clean_attribution:
            user_metadata["cadivor_marketing_attribution"] = clean_attribution
    options: dict[str, Any] = {
        "email_redirect_to": _signup_redirect_url(),
        "data": user_metadata,
    }
    if captcha_token:
        options["captcha_token"] = captcha_token
    try:
        response = _client().auth.sign_up(
            {"email": email_n, "password": password, "options": options}
        )
    except Exception as exc:  # noqa: BLE001
        raise AuthError(
            "We could not send the verification email. Try again shortly or sign in if you already have an account.",
            503,
        ) from exc
    session = getattr(response, "session", None) or (
        response.get("session") if isinstance(response, dict) else None
    )
    if session is not None:
        raise AuthNotConfiguredError(
            "Email confirmation must be enabled in Supabase before signup can be enabled"
        )
    user = getattr(response, "user", None) or (
        response.get("user") if isinstance(response, dict) else None
    )
    user_id = None
    if user is not None:
        user_id = str(getattr(user, "id", None) or (user.get("id") if isinstance(user, dict) else "") or "") or None
    return {"email": email_n, "user_id": user_id}


def _invite_hint(invite_token: str | None) -> str | None:
    if not invite_token:
        return None
    try:
        from apps.api import team_service

        return team_service.invite_id_for_token(invite_token)
    except Exception:  # noqa: BLE001
        return None


def login(
    email: str,
    password: str,
    *,
    requested_workspace_id: str | None = None,
    invite_token: str | None = None,
) -> dict[str, Any]:
    """Sign in via Cadivor Supabase Auth; ignore client workspace_id.

    ``invite_token`` is only a hint for which accepted invitation should become
    the active workspace; acceptance itself is by verified email match.
    """
    _ = requested_workspace_id
    _require_configured()
    email_n = (email or "").strip().lower()
    if not email_n or not password:
        raise AuthError("Invalid credentials")
    client = _client()
    try:
        result = client.auth.sign_in_with_password(
            {"email": email_n, "password": password}
        )
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Invalid credentials") from exc
    session = getattr(result, "session", None) or (
        result.get("session") if isinstance(result, dict) else None
    )
    user = getattr(result, "user", None) or (
        result.get("user") if isinstance(result, dict) else None
    )
    if session is None or user is None:
        raise AuthError("Invalid credentials")
    if not user_email_verified(user):
        raise AuthError("Verify your email address before signing in", 403)
    access_token = str(
        getattr(session, "access_token", None)
        or (session.get("access_token") if isinstance(session, dict) else "")
        or ""
    )
    refresh_token = str(
        getattr(session, "refresh_token", None)
        or (session.get("refresh_token") if isinstance(session, dict) else "")
        or ""
    )
    if not access_token:
        raise AuthError("Invalid credentials")
    require_active_account(access_token)
    user_id, user_email = _user_payload(user)
    expires_in = int(
        getattr(session, "expires_in", None)
        or (session.get("expires_in") if isinstance(session, dict) else 0)
        or 3600
    )
    pending_mfa = _pending_mfa_login(
        access_token,
        user_id,
        user_email,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )
    if pending_mfa:
        return pending_mfa
    return _complete_authenticated_login(
        access_token,
        user,
        invite_token=invite_token,
        refresh_token=refresh_token,
        session=session,
    )


def _complete_authenticated_login(
    access_token: str,
    user: Any,
    *,
    invite_token: str | None = None,
    refresh_token: str = "",
    session: Any = None,
) -> dict[str, Any]:
    """Create Cadivor workspace state only after Supabase MFA is satisfied."""
    user_id, user_email = _user_payload(user)
    if _is_google_user(user) and not get_auth_store().membership_for_user(user_id):
        raise AuthError("Complete workspace signup before signing in with Google.", 403)
    _require_mfa_step_up(access_token, user_id, force_refresh=True)
    membership = ensure_owner_membership(
        user_id=user_id,
        email=user_email,
        workspace_name=user_workspace_name(user),
        allow_create=signup_enabled(),
        accept_invites="always",
        prefer_invite_id=_invite_hint(invite_token),
    )
    provision_billing_after_verified_signin(access_token=access_token, user=user)
    # Re-read membership after billing sync so trial fields agree.
    refreshed = get_auth_store().membership_for_user(user_id) or {}
    entitlements = account_entitlements(access_token)
    # Prefer entitlement trial clock; fall back to synced membership when Edge
    # omits start/end but membership was aligned from public.users.
    trial_payload = {
        key: entitlements[key]
        for key in (
            "trial_started_at",
            "trial_ends_at",
            "trial_status",
            "trial_days_remaining",
        )
        if key in entitlements
    }
    if entitlements.get("plan") == "Trial":
        membership_trial = _trial_fields(refreshed or membership)
        for key in ("trial_started_at", "trial_ends_at"):
            if not trial_payload.get(key) and membership_trial.get(key):
                trial_payload[key] = membership_trial[key]
        if "trial_status" not in trial_payload:
            trial_payload["trial_status"] = membership_trial.get("trial_status")
        if "trial_days_remaining" not in trial_payload:
            trial_payload["trial_days_remaining"] = membership_trial.get(
                "trial_days_remaining"
            )
    claims = _verified_jwt_claims(access_token)
    expires_in = int(
        getattr(session, "expires_in", None)
        or (session.get("expires_in") if isinstance(session, dict) else 0)
        or max(0, int(claims.get("exp", 0) or 0) - int(time.time()))
        or 3600
    )
    return {
        "access_token": access_token,
        **({"refresh_token": refresh_token} if refresh_token else {}),
        "token_type": "bearer",
        "expires_in": expires_in,
        "email": membership["email"],
        "user_id": membership["user_id"],
        "workspace": membership["workspace"],
        "workspace_id": membership["workspace_id"],
        "plan": entitlements["plan"],
        "platform_role": entitlements.get("platform_role"),
        "mode": "supabase-jwt",
        "sandbox_only": False,
        "production_auth": True,
        **trial_payload,
    }


def _is_google_user(user: Any) -> bool:
    meta = getattr(user, "app_metadata", None) or (
        user.get("app_metadata") if isinstance(user, dict) else {}) or {}
    return meta.get("provider") == "google"


def verified_google_user(token: str) -> tuple[str, str]:
    try:
        response = _client().auth.get_user(token)
        user = getattr(response, "user", None)
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Invalid Google session.", 401) from exc
    if not user or not _is_google_user(user) or not user_email_verified(user):
        raise AuthError("A verified Google session is required.", 403)
    user_id, email = _user_payload(user)
    require_work_email(email)
    _require_mfa_step_up(token, user_id, force_refresh=True)
    require_active_account(token)
    return user_id, email


def complete_login_session(
    access_token: str,
    *,
    invite_token: str | None = None,
) -> dict[str, Any]:
    """Exchange a verified Supabase MFA session for a Cadivor app session."""
    _require_configured()
    if not access_token:
        raise AuthError("Missing bearer token")
    client = _client()
    try:
        response = client.auth.get_user(access_token)
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Invalid token") from exc
    user = getattr(response, "user", None) or (
        response.get("user") if isinstance(response, dict) else None
    )
    if user is None:
        raise AuthError("Invalid token")
    if not user_email_verified(user):
        raise AuthError("Verify your email address before signing in", 403)
    require_active_account(access_token)
    user_id, user_email = _user_payload(user)
    pending_mfa = _pending_mfa_login(access_token, user_id, user_email)
    if pending_mfa:
        return pending_mfa
    return _complete_authenticated_login(
        access_token,
        user,
        invite_token=invite_token,
    )


def logout(access_token: str) -> None:
    _require_configured()
    if not access_token:
        raise AuthError("Missing bearer token")
    get_auth_store().revoke(_token_fingerprint(access_token), exp=0)
    with _ENTITLEMENT_CACHE_LOCK:
        _ENTITLEMENT_CACHE.pop(_token_fingerprint(access_token), None)
    try:
        import urllib.request

        url, key = _require_configured()
        req = urllib.request.Request(
            f"{url.rstrip('/')}/auth/v1/logout",
            data=b"{}",
            method="POST",
            headers={
                "Authorization": f"Bearer {access_token}",
                "apikey": key,
                "Content-Type": "application/json",
            },
        )
        urllib.request.urlopen(req, timeout=10).read()  # noqa: S310 — Auth host from env
    except Exception:  # noqa: BLE001
        pass


def _start_runtime_access(
    access_token: str, *, pooled_http: bool = False, timings: dict[str, float] | None = None,
) -> Future | None:
    """Overlap the read-only account check with the identity query when capacity permits."""
    if not _AUTH_READ_SLOTS.acquire(blocking=False):
        return None
    def read_access():
        started = time.perf_counter()
        try:
            return (_workspace_runtime_access if pooled_http else require_active_account)(access_token)
        finally:
            if timings is not None:
                timings["runtime_check"] = round((time.perf_counter() - started) * 1000, 1)
    try:
        future = _AUTH_READ_EXECUTOR.submit(read_access)
    except BaseException:
        _AUTH_READ_SLOTS.release()
        raise
    future.add_done_callback(lambda _: _AUTH_READ_SLOTS.release())
    return future


def resolve_bearer(
    access_token: str, *, timings: dict[str, float] | None = None, home_read_only: bool = False,
    on_home_workspace_verified: Callable[[str], None] | None = None,
    pooled_http: bool = False,
) -> AuthContext:
    # Share only concurrent verification of the same bearer. No successful
    # authentication result is reused after the verification completes.
    if on_home_workspace_verified:
        return _resolve_bearer_uncached(access_token, timings=timings, home_read_only=home_read_only,
                                       on_home_workspace_verified=on_home_workspace_verified, pooled_http=pooled_http)
    key = ("workspace:" if pooled_http else "read:" if home_read_only else "full:") + _token_fingerprint(access_token)
    with _VERIFY_LOCK:
        future = _VERIFY_INFLIGHT.get(key)
        leader = future is None
        if leader:
            if len(_VERIFY_INFLIGHT) >= 256:
                raise AuthError("Authentication is temporarily busy. Please retry.", 503)
            future = Future()
            _VERIFY_INFLIGHT[key] = future
    if leader:
        measured: dict[str, float] = {}
        try:
            result = _resolve_bearer_uncached(access_token, timings=measured, home_read_only=home_read_only, pooled_http=pooled_http)
            future.set_result((result, measured))
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with _VERIFY_LOCK:
                _VERIFY_INFLIGHT.pop(key, None)
    started = time.perf_counter()
    result, measured = future.result()
    if timings is not None:
        timings.update(measured)
        if not leader:
            timings["auth_shared_wait"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def _resolve_bearer_uncached(
    access_token: str, *, timings: dict[str, float] | None = None, home_read_only: bool = False,
    on_home_workspace_verified: Callable[[str], None] | None = None,
    pooled_http: bool = False,
) -> AuthContext:
    started = time.perf_counter()
    def mark(name: str, since: float) -> None:
        if timings is not None:
            timings[name] = round((time.perf_counter() - since) * 1000, 1)
    _require_configured()
    if not access_token:
        raise AuthError("Missing bearer token")
    fingerprint = _token_fingerprint(access_token)
    store = get_auth_store()
    read_snapshot = getattr(store, "auth_identity_snapshot", None)
    if not callable(read_snapshot) and store.is_revoked(fingerprint):
        raise AuthError("Token revoked")
    # The account-state RPC is read-only and independently validates the
    # bearer. Overlap it with get_user on all protected reads. Its result is
    # never used until user, MFA and revocation checks pass.
    runtime_future = (_start_runtime_access(access_token, pooled_http=True, timings=timings) if pooled_http
                      else _start_runtime_access(access_token)) if callable(read_snapshot) else None
    auth_started = time.perf_counter()
    try:
        if pooled_http:
            user = _workspace_auth_request("GET", "/auth/v1/user", access_token)
        else:
            response = _client().auth.get_user(access_token)
            user = getattr(response, "user", None) or (
                response.get("user") if isinstance(response, dict) else None
            )
    except AuthError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Invalid token") from exc
    mark("supabase_user", auth_started)
    if user is None:
        raise AuthError("Invalid token")
    user_id, email = _user_payload(user)
    if not user_email_verified(user):
        raise AuthError("Verify your email address before using Cadivor", 403)
    _require_mfa_step_up(access_token, user_id, verified_user=user)
    identity_snapshot = None
    if callable(read_snapshot):
        # Both reads are independent and read-only. No membership provisioning
        # or billing request occurs until revocation has been checked.
        snapshot_started = time.perf_counter()
        identity_snapshot = (
            read_snapshot(user_id, email, fingerprint, pooled=True) if home_read_only
            else read_snapshot(user_id, email, fingerprint)
        )
        mark("identity", snapshot_started)
        if identity_snapshot.get("revoked"):
            raise AuthError("Token revoked")
        # A read-only Home snapshot may overlap the remaining account check.
        # The caller must still wait for full authorization before using it.
        membership = identity_snapshot.get("membership") or {}
        if home_read_only and on_home_workspace_verified and membership.get("workspace_id"):
            on_home_workspace_verified(str(membership["workspace_id"]))
    # Billing and account-state reads are independent once Auth and MFA have
    # verified the token. Membership provisioning still follows the active check.
    entitlements_future = None if home_read_only else _start_entitlements(access_token)
    account_started = time.perf_counter()
    runtime_access = runtime_future.result() if runtime_future else (
        _workspace_runtime_access(access_token) if pooled_http else require_active_account(access_token)
    )
    mark("account_wait", account_started)
    # Home reads do not use plan entitlements. Maintenance bypass still requires
    # the authoritative billing role, so resolve it whenever maintenance is on.
    if home_read_only and runtime_access.get("maintenance_mode"):
        entitlements_future = _start_entitlements(access_token)
    membership_started = time.perf_counter()
    membership = ensure_owner_membership(
        user_id=user_id,
        email=email,
        workspace_name=user_workspace_name(user),
        allow_create=signup_enabled() and not _is_google_user(user),
        identity_snapshot=identity_snapshot,
    )
    mark("membership", membership_started)
    # Trial / billing provisioning runs only on password sign-in, not here.
    entitlement_started = time.perf_counter()
    entitlements = entitlements_future.result() if entitlements_future else {"plan": "Unresolved"}
    mark("billing_wait", entitlement_started)
    mark("auth_total", started)
    trial_started = entitlements.get("trial_started_at")
    trial_ends = entitlements.get("trial_ends_at")
    if entitlements.get("plan") == "Trial":
        membership_trial = membership
        trial_started = trial_started or membership_trial.get("trial_started_at")
        trial_ends = trial_ends or membership_trial.get("trial_ends_at")
    return AuthContext(
        user_id=membership["user_id"],
        email=membership["email"],
        workspace_id=membership["workspace_id"],
        workspace=membership["workspace"],
        plan=entitlements["plan"],
        access_token=access_token,
        jti=fingerprint,
        mode="supabase-jwt",
        trial_started_at=trial_started,
        trial_ends_at=trial_ends,
        trial_status=entitlements.get("trial_status"),
        trial_days_remaining=entitlements.get("trial_days_remaining"),
        maintenance_mode=bool(runtime_access.get("maintenance_mode")),
        maintenance_message=str(runtime_access.get("maintenance_message") or ""),
        planned_maintenance_message=str(
            runtime_access.get("planned_maintenance_message") or ""
        ),
        planned_maintenance_starts_at=_normalize_datetime(
            runtime_access.get("planned_maintenance_starts_at")
        ),
        planned_maintenance_ends_at=_normalize_datetime(
            runtime_access.get("planned_maintenance_ends_at")
        ),
        platform_role=entitlements.get("platform_role"),
        pricing_version=entitlements.get("pricing_version", "legacy"),
        api_access_addon_active=entitlements.get("api_access_addon_active", False),
        monitored_parts_addon_capacity=entitlements.get("monitored_parts_addon_capacity", 0),
        usage_credits=entitlements.get("usage_credits", {}),
    )


# --------------------------------------------------------------------------
# Invitation account creation, password reset/change, session controls
# --------------------------------------------------------------------------

def _safe_redirect(candidate: str, allowed_origins: list[str]) -> str:
    """Return ``candidate`` only when it is an allowlisted, credential-free URL."""
    value = (candidate or "").strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.username or parsed.password:
        return ""
    local = parsed.hostname in {"localhost", "127.0.0.1"}
    if parsed.scheme != "https" and not (local and not is_production_runtime()):
        return ""
    origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/").lower()
    allowed = {item.strip().rstrip("/").lower() for item in allowed_origins if item.strip()}
    return value if origin in allowed else ""


def web_redirect_url(web_origin: str, path: str, allowed_origins: list[str]) -> str:
    """Allowlisted same-origin URL on the Next web app, or empty when unsafe."""
    configured = (os.environ.get("CADIVOR_INVITE_REDIRECT_URL") or "").strip()
    if path == "/login" and configured:
        safe = _safe_redirect(configured, allowed_origins)
        if safe:
            return safe
    return _safe_redirect(f"{web_origin.rstrip('/')}{path}", allowed_origins)


def signup_for_invitation(
    *,
    token: str,
    password: str,
    redirect_to: str,
    full_name: str | None = None,
    captcha_token: str | None = None,
) -> None:
    """Create a Supabase account for the invited address (verification required).

    Not the public self-serve route: it only works with a valid, unexpired
    invitation token, the email address comes from the stored invitation
    (never the browser), and Supabase email confirmation is still mandatory -
    login and every API request reject unverified users. No workspace or
    membership is created here; acceptance happens after verified sign-in.
    """
    from apps.api import team_service

    _require_configured()
    invite = team_service.valid_invitation_for_token(token)
    if invite is None:
        raise AuthError("This invitation is not valid or has expired.", 404)
    _validate_new_password(password)
    captcha_required = (os.environ.get("CADIVOR_SIGNUP_CAPTCHA_REQUIRED") or "").strip() == "1"
    if captcha_required and not (captcha_token or "").strip():
        raise AuthError("Complete the security check and try again", 400)
    metadata: dict[str, Any] = {}
    name = " ".join(str(full_name or "").split())[:120]
    if name:
        metadata["full_name"] = name
    options: dict[str, Any] = {"data": metadata}
    if redirect_to:
        options["email_redirect_to"] = redirect_to
    if captcha_token:
        options["captcha_token"] = captcha_token
    try:
        response = _client().auth.sign_up(
            {"email": str(invite["email"]), "password": password, "options": options}
        )
    except Exception as exc:  # noqa: BLE001
        raise AuthError(
            "We could not send the verification email. Try again shortly or sign in if you already have an account.",
            503,
        ) from exc
    session = getattr(response, "session", None) or (
        response.get("session") if isinstance(response, dict) else None
    )
    if session is not None:
        raise AuthNotConfiguredError(
            "Email confirmation must be enabled in Supabase before invitation signup can be used"
        )


def request_password_reset(email: str, *, redirect_to: str) -> None:
    """Ask Supabase Auth to email a recovery link; never reveals account state."""
    _require_configured()
    email_n = (email or "").strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email_n):
        raise AuthError("Enter a valid email address", 400)
    options: dict[str, Any] = {}
    if redirect_to:
        options["redirect_to"] = redirect_to
    try:
        # Implicit flow: the recovery link must work without a code verifier
        # that only a browser session could hold.
        _client(flow_type="implicit").auth.reset_password_for_email(email_n, options)
    except Exception:  # noqa: BLE001
        # Same response for unknown addresses, throttling, or provider errors.
        return


def _auth_user_update(access_token: str, body: dict[str, Any]) -> None:
    """Update the token owner's Supabase Auth user via the Auth REST API."""
    import json as _json
    import urllib.error
    import urllib.request

    url, key = _require_configured()
    req = urllib.request.Request(
        f"{url.rstrip('/')}/auth/v1/user",
        data=_json.dumps(body).encode("utf-8"),
        method="PUT",
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": key,
            "Content-Type": "application/json",
        },
    )
    try:
        urllib.request.urlopen(req, timeout=10).read()  # noqa: S310 - Auth host from env
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = _json.loads(exc.read().decode("utf-8") or "{}")
            detail = str(
                payload.get("msg") or payload.get("message") or payload.get("error_description") or ""
            )
        except Exception:  # noqa: BLE001
            detail = ""
        status = 400 if exc.code in {400, 401, 403, 422} else 503
        raise AuthError(
            detail or "Supabase could not update the password. Try again.", status
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Supabase could not update the password. Try again.", 503) from exc


def _validate_new_password(password: str) -> None:
    if len(password or "") < 12:
        raise AuthError("Use a password with at least 12 characters", 400)
    if len(password) > 256:
        raise AuthError("Password is too long", 400)
    from apps.api.password_security import PasswordCheckUnavailable, is_pwned_password

    try:
        compromised = is_pwned_password(password)
    except PasswordCheckUnavailable as exc:
        raise AuthError("Password screening is temporarily unavailable. Please try again.", 503) from exc
    if compromised:
        raise AuthError("This password appears in a known breach. Choose a different password.", 400)


def complete_password_reset(recovery_access_token: str, new_password: str) -> None:
    """Finish a recovery flow using the short-lived token from the reset email."""
    _require_configured()
    _validate_new_password(new_password)
    if not recovery_access_token:
        raise AuthError("This reset link is invalid or has expired.", 400)
    try:
        response = _client().auth.get_user(recovery_access_token)
    except Exception as exc:  # noqa: BLE001
        raise AuthError("This reset link is invalid or has expired.", 400) from exc
    user = getattr(response, "user", None) or (
        response.get("user") if isinstance(response, dict) else None
    )
    if user is None:
        raise AuthError("This reset link is invalid or has expired.", 400)
    _auth_user_update(recovery_access_token, {"password": new_password})


def change_password(
    access_token: str, email: str, current_password: str, new_password: str
) -> None:
    """Change the signed-in user's password after re-verifying the current one."""
    _require_configured()
    _validate_new_password(new_password)
    if not current_password:
        raise AuthError("Enter your current password", 400)
    if new_password == current_password:
        raise AuthError("Choose a password that is different from the current one", 400)
    try:
        verified = _client().auth.sign_in_with_password(
            {"email": (email or "").strip().lower(), "password": current_password}
        )
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Your current password is incorrect", 400) from exc
    verified_user = getattr(verified, "user", None) or (
        verified.get("user") if isinstance(verified, dict) else None
    )
    if verified_user is None:
        raise AuthError("Your current password is incorrect", 400)
    _auth_user_update(access_token, {"password": new_password})


def revoke_other_sessions(access_token: str) -> None:
    """Sign the user out of every other device (keeps the current session)."""
    import urllib.request

    url, key = _require_configured()
    req = urllib.request.Request(
        f"{url.rstrip('/')}/auth/v1/logout?scope=others",
        data=b"{}",
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": key,
            "Content-Type": "application/json",
        },
    )
    try:
        urllib.request.urlopen(req, timeout=10).read()  # noqa: S310 - Auth host from env
    except Exception as exc:  # noqa: BLE001
        raise AuthError("Other sessions could not be signed out. Try again.", 503) from exc
