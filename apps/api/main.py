"""Cadivor API for the Next.js application.

Production uses Supabase Auth, the established BOM/supplier analysis modules,
and a dedicated Railway Postgres workspace store. One-time report and monthly
subscription billing use Supabase Edge Functions with the existing Stripe setup.
"""
from __future__ import annotations

import json
import hashlib
import logging
import math
import os
import re
import secrets
import sys
import threading
import time
import uuid
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial, wraps
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit

from io import BytesIO

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.api import migration_tools, report_directory  # noqa: E402
from src.risk_engine import calculate_risk  # noqa: E402
from apps.api.report_visibility import (
    customer_visible_analyses,
    customer_visible_projects,
    is_internal_test_fixture_analysis,
)  # noqa: E402
from apps.api.synthetic_analyze import (  # noqa: E402
    PersistenceVerifyError,
    analyze_upload,
    assess_saved_report,
    current_priority_items,
    delete_project as delete_project_record,
    delete_report,
    get_report,
    list_reports,
    list_reports_with_parts,
    parse_bom_bytes,
    recalculate_report_health,
)
from apps.api.sandbox_auth import (  # noqa: E402
    AuthError,
    AuthNotConfiguredError,
    auth_configured as sandbox_auth_configured,
    describe_auth as describe_sandbox_auth,
    get_auth_store,
    is_production_runtime,
    login as sandbox_login,
    logout as sandbox_logout,
    resolve_bearer as sandbox_resolve_bearer,
    sandbox_jwt_permitted,
)
from apps.api import supabase_auth, security_limits  # noqa: E402
from apps.api import admin_intelligence  # noqa: E402
from apps.api.request_timing import RequestTimingMiddleware, add as add_request_timing  # noqa: E402
from apps.api.json_safe import json_safe  # noqa: E402
from apps.api.supplier_admin import supplier_admin_routes  # noqa: E402
from apps.api import revision_preflight  # noqa: E402
from apps.api.workspace_store import (  # noqa: E402
    PersistenceNotConfiguredError,
    WorkspaceAccessError,
    describe_persistence,
    get_store,
)
from src.saved_bom_project import split_project_and_bom  # noqa: E402
from apps.api import billing_prep  # noqa: E402
from apps.api import compliance_packs  # noqa: E402
from apps.api import decision_record_exports  # noqa: E402
from apps.api import cost_optimization_exports  # noqa: E402
from apps.api import supply_risk_exports  # noqa: E402
from apps.api import developer_webhooks  # noqa: E402
from apps.api import connectors  # noqa: E402
from apps.api import bom_validation  # noqa: E402
from apps.api import legal_acceptance  # noqa: E402
from apps.api import monitoring_store  # noqa: E402
from apps.api.monitoring_watchlist import grouped_watch_analyses  # noqa: E402
from apps.api import monitoring_scheduler  # noqa: E402
from apps.api import slack_notifications  # noqa: E402
from apps.api import marketing_leads  # noqa: E402
from apps.api import marketing_analytics  # noqa: E402
from apps.api import account_admin_service  # noqa: E402
from apps.api.marketing_attribution import sanitize_marketing_attribution  # noqa: E402
from apps.api import plan_limits  # noqa: E402
from apps.api import bom_analysis_jobs  # noqa: E402
from apps.api import invitation_email  # noqa: E402
from apps.api import supplier_lookup  # noqa: E402
from apps.api import one_time_report_service  # noqa: E402
from apps.api import subscription_billing_service  # noqa: E402
from apps.api import team_service  # noqa: E402
from apps.api.team_service import TeamError  # noqa: E402
from apps.api.evidence_contract import annotate_report_parts  # noqa: E402
from apps.api.decision_risk import annotate_with_decisions  # noqa: E402
from apps.api.comparison_snapshot_trust import (  # noqa: E402
    attach_snapshot_token,
    materialize_snapshot_for_reuse,
    server_verified_primary_evidence,
)
from apps.api.report_exports import (  # noqa: E402
    build_report_export,
    safe_download_stem,
)
from apps.api.guided_report_exports import (  # noqa: E402
    build_guided_report,
    guided_report_filename,
    normalize_guided_report_options,
)
from src.datasheet_comparison import MAX_DATASHEET_BYTES  # noqa: E402


P = ParamSpec("P")
R = TypeVar("R")


def offload_sync_handler(
    handler: Callable[P, R],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """Run a synchronous route body in Starlette's bounded worker pool."""

    @wraps(handler)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        queued = time.perf_counter()
        def execute():
            started = time.perf_counter()
            add_request_timing("worker_wait", started - queued)
            try:
                return handler(*args, **kwargs)
            finally:
                add_request_timing("handler", time.perf_counter() - started)
        return await run_in_threadpool(execute)

    return wrapped


def _get_visible_report(analysis_id: str, *, workspace_id: str) -> dict[str, Any] | None:
    report = get_report(analysis_id, workspace_id=workspace_id)
    if report and is_production_runtime() and is_internal_test_fixture_analysis(report):
        return None
    return report


def _get_visible_report_reference(analysis_id: str, *, workspace_id: str) -> dict | None:
    store = get_store()
    if getattr(store, "backend", "") != "postgres":
        return _get_visible_report(analysis_id, workspace_id=workspace_id)
    reference = store.get_report_reference(analysis_id, workspace_id=workspace_id)
    if reference and is_production_runtime() and is_internal_test_fixture_analysis(reference):
        return None
    return reference


def _refresh_project_report_summaries(
    projects: list[dict[str, Any]], reports: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Overlay evidence-recalculated report summaries on saved project views."""
    report_by_id = {
        str(row.get("id") or row.get("analysis_id") or ""): row
        for row in reports
        if isinstance(row, dict)
    }
    refreshed: list[dict[str, Any]] = []
    for project in projects:
        project_copy = dict(project)
        boms = []
        for bom in project.get("boms") or []:
            if not isinstance(bom, dict):
                continue
            bom_copy = dict(bom)
            analysis_id = str(
                bom.get("latest_analysis_id")
                or (bom.get("latest_analysis") or {}).get("id")
                or ""
            )
            report = report_by_id.get(analysis_id)
            if report:
                bom_copy.update({
                    "latest_analysis": report,
                    "health_score": report.get("health_score"),
                    "health_status": report.get("health_status"),
                    "summary_message": report.get("summary_message"),
                    "needs_verification_count": report.get("needs_verification_count"),
                    "high_risk_count": report.get("high_risk_count"),
                    "medium_risk_count": report.get("medium_risk_count"),
                    "low_risk_count": report.get("low_risk_count"),
                    "has_hierarchy": report.get("has_hierarchy"),
                })
            boms.append(bom_copy)
        project_copy["boms"] = boms
        refreshed.append(project_copy)
    return refreshed

# Demo passwords are not shipped in the API. Tests import
# tests.fixtures.sandbox_auth_accounts; operators seed via
# python -m apps.api.seed_sandbox_demo (sandbox-only).

_origins = [
    origin.strip()
    for origin in os.environ.get(
        "CADIVOR_WEB_ORIGINS",
        "http://127.0.0.1:3000,http://localhost:3000,"
        "https://app.cadivor.com,"
        "https://cadivor-next-web-sandbox.up.railway.app",
    ).split(",")
    if origin.strip()
]


def _json(data: Any, status_code: int = 200) -> JSONResponse:
    started = time.perf_counter()
    try:
        return JSONResponse(data, status_code=status_code)
    finally:
        add_request_timing("compute", time.perf_counter() - started)


def _use_supabase_auth() -> bool:
    """Production runtimes always use Supabase Auth; HS256 stays sandbox-only."""
    if is_production_runtime():
        return True
    if (os.environ.get("CADIVOR_USE_SUPABASE_AUTH") or "").strip() == "1":
        return True
    return False


def auth_configured() -> bool:
    if _use_supabase_auth():
        return supabase_auth.supabase_auth_configured()
    return sandbox_auth_configured()


def describe_auth() -> dict[str, Any]:
    if _use_supabase_auth():
        return supabase_auth.describe_supabase_auth()
    return describe_sandbox_auth()


def _auth_context_impl(
    request: Request, *, enforce_maintenance: bool = True, timings: dict[str, float] | None = None,
    home_read_only: bool = False, skip_entitlements: bool = False, workspace_read_only: bool = False,
    on_home_workspace_verified: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Verify bearer JWT and derive workspace from membership (never from client)."""
    authorization = request.headers.get("authorization") or ""
    if not authorization.startswith("Bearer "):
        return None, _json({"detail": "Missing bearer token"}, 401)
    token = authorization.removeprefix("Bearer ").strip()
    # Ignore any client-supplied workspace claim on the request.
    _ = request.query_params.get("workspace_id")
    try:
        if _use_supabase_auth():
            if home_read_only or workspace_read_only:
                ctx = supabase_auth.resolve_bearer(
                    token, timings=timings, home_read_only=True,
                    # Read-only workspace and Home routes share the same verified
                    # transport. Keep TLS connections alive without caching users.
                    pooled_http=True,
                    on_home_workspace_verified=on_home_workspace_verified,
                )
            else:
                ctx = (supabase_auth.resolve_bearer(token, timings=timings) if timings is not None
                       else supabase_auth.resolve_bearer(token))
        else:
            ctx = sandbox_resolve_bearer(token)
    except AuthNotConfiguredError as exc:
        payload: dict[str, Any] = {"detail": str(exc)}
        if _use_supabase_auth():
            payload["missing_config_vars"] = supabase_auth.missing_config_vars()
            payload["setup_required"] = describe_auth().get("setup_required")
        return None, _json(payload, 503)
    except AuthError as exc:
        return None, _json({"detail": exc.detail}, exc.status_code)
    payload = ctx.as_dict()
    if (
        _use_supabase_auth()
        and request.url.path.startswith("/admin/")
        and payload.get("platform_role") == "admin"
    ):
        try:
            supabase_auth.require_admin_assurance(token)
        except AuthError as exc:
            return None, _json({"detail": exc.detail, "code": "admin_mfa_required"}, exc.status_code)
    if (
        enforce_maintenance
        and _use_supabase_auth()
        and payload.get("maintenance_mode") is True
        and payload.get("platform_role") != "admin"
    ):
        message = str(payload.get("maintenance_message") or "").strip()
        return None, _json(
            {
                "detail": message
                or "Cadivor is undergoing scheduled maintenance. Please try again shortly.",
                "code": "maintenance_mode",
            },
            503,
        )
    if not home_read_only and not skip_entitlements:
        payload["entitlement_overrides"] = plan_limits.account_feature_overrides(
            str(payload.get("user_id") or "")
        )
    return payload, None


def _auth_context(*args, **kwargs):
    started = time.perf_counter()
    detail = kwargs.get("timings")
    if detail is None:
        detail = {}
        kwargs["timings"] = detail
    try:
        return _auth_context_impl(*args, **kwargs)
    finally:
        add_request_timing("auth", time.perf_counter() - started)
        # These phases can overlap with one another and with auth.
        for name in ("supabase_user", "runtime_check", "identity", "account_wait", "membership", "billing_wait"):
            if name in detail:
                add_request_timing("auth_" + name, detail[name] / 1000)
        for name in ("auth_shared_wait", "auth_total"):
            if name in detail:
                add_request_timing(name, detail[name] / 1000)



_HOME_SNAPSHOT_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="home-snapshot")
_HOME_SNAPSHOT_SLOTS = threading.BoundedSemaphore(8)


def _start_home_snapshot(workspace_id: str) -> Future | None:
    """Start a bounded, read-only snapshot after verified membership lookup."""
    if not _HOME_SNAPSHOT_SLOTS.acquire(blocking=False):
        return None
    def read():
        store = get_store()
        if getattr(store, "backend", "") == "postgres":
            return store.home_dashboard_snapshot(workspace_id=workspace_id)
        return None
    try:
        future = _HOME_SNAPSHOT_EXECUTOR.submit(read)
    except RuntimeError:
        _HOME_SNAPSHOT_SLOTS.release()
        return None
    future.add_done_callback(lambda _: _HOME_SNAPSHOT_SLOTS.release())
    return future


_HOME_AUTH_LOCK = threading.Lock()
_HOME_AUTH_IN_FLIGHT: dict[str, Future] = {}


def _home_auth_context(
    request: Request, timings: dict[str, float], on_home_workspace_verified: Callable[[str], None] | None = None,
):
    """Share verification only between simultaneous Home requests for the same bearer."""
    authorization = request.headers.get("authorization") or ""
    if not authorization.startswith("Bearer "):
        return _auth_context(request, timings=timings)
    key = hashlib.sha256(authorization.encode()).hexdigest()
    with _HOME_AUTH_LOCK:
        future = _HOME_AUTH_IN_FLIGHT.get(key)
        leader = future is None
        if leader:
            future = Future()
            _HOME_AUTH_IN_FLIGHT[key] = future
    if leader:
        shared_timings: dict[str, float] = {}
        try:
            options = {"on_home_workspace_verified": on_home_workspace_verified} if on_home_workspace_verified else {}
            result = _auth_context(request, timings=shared_timings, home_read_only=True, **options)
            future.set_result((result, shared_timings))
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with _HOME_AUTH_LOCK:
                _HOME_AUTH_IN_FLIGHT.pop(key, None)
    else:
        started = time.perf_counter()
        result, shared_timings = future.result()
        timings["auth_shared_wait"] = round((time.perf_counter() - started) * 1000, 1)
    timings.update(shared_timings)
    return result


async def _auth_context_async(
    request: Request, *, enforce_maintenance: bool = True, skip_entitlements: bool = False
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Resolve user/workspace auth without blocking concurrent API requests."""
    return await run_in_threadpool(
        _auth_context, request, enforce_maintenance=enforce_maintenance, skip_entitlements=skip_entitlements
    )

def _require_smoke_token(request: Request) -> JSONResponse | None:
    """Back-compat wrapper — prefer _auth_context for workspace scoping."""
    _ctx, err = _auth_context(request)
    return err


def _release_one_time_credit_if_report_was_not_saved(
    *, access_token: str, order_id: str, analysis_id: str, workspace_id: str
) -> None:
    """Release only when the durable workspace store confirms no report exists."""
    try:
        if get_report(analysis_id, workspace_id=workspace_id):
            return
    except Exception:  # noqa: BLE001
        # An uncertain store state must not recycle a paid credit.
        return
    try:
        one_time_report_service.request_action(
            access_token=access_token,
            action="release",
            payload={"order_id": order_id},
        )
    except one_time_report_service.OneTimeReportServiceError:
        pass


@offload_sync_handler
def health(_: Request) -> JSONResponse:
    persistence = describe_persistence()
    store_path_basename = None
    try:
        store = get_store()
        store_path_basename = getattr(getattr(store, "path", None), "name", None)
    except PersistenceNotConfiguredError:
        store_path_basename = None
    auth = describe_auth()
    using_supabase = _use_supabase_auth()
    from apps.api.legacy_supplier_workflow import (
        configured_supplier_count,
        production_analysis_enabled,
    )
    supplier_count = configured_supplier_count()
    legacy_engine = production_analysis_enabled()
    return _json(
        {
            "ok": True,
            "service": "cadivor-migration-api",
            "mode": "legacy-supplier-engine" if legacy_engine else "synthetic-preview",
            "suppliers": (
                "configured"
                if supplier_count
                else "credentials-not-present" if legacy_engine else "disabled"
            ),
            "stripe": "one-time-report-managed-by-supabase-edge-function",
            "email": (
                "signup-verification-only"
                if _use_supabase_auth() and supabase_auth.signup_enabled()
                else "disabled"
            ),
            "alert_email": "disabled",
            "auth": auth,
            "auth_configured": auth_configured(),
            "self_serve_signup_enabled": bool(
                _use_supabase_auth() and supabase_auth.signup_enabled()
            ),
            "trial_length_days": supabase_auth.TRIAL_DAYS,
            "auth_path": "supabase" if using_supabase else "sandbox-jwt",
            "sandbox_jwt_permitted": sandbox_jwt_permitted(),
            "production_runtime": is_production_runtime(),
            "tools": [
                "monitoring",
                "compare-parts",
                "decision-records",
                "datasheet-qa",
                "procurement",
                "procurement-quotes",
                "design-impact",
                "cost-optimization",
                "supply-risk",
                "portfolio",
                "detailed-risk",
                "supplier-lookup",
                "compliance",
                "connectors",
                "billing-status",
                "one-time-report",
                "plan-usage",
            ],
            "foundation": [
                "workspace-store",
                "projects",
                "bom-hierarchy-rollup",
                "home-dashboard",
                "workspace-isolation",
                "sandbox-jwt-auth",
                "supabase-jwt-auth",
                "plan-limits",
                "monitoring-store",
                "evidence-contract",
            ],
            "suppliers_live": bool(legacy_engine and supplier_count),
            "supplier_provider_count": supplier_count,
            "stripe_checkout_enabled": billing_prep.checkout_enabled(),
            "one_time_report_bridge": "supabase-edge-function",
            "monitoring_email_enabled": monitoring_store.email_delivery_enabled(),
            "monitoring_scheduler_enabled": monitoring_scheduler.scheduler_enabled(),
            "persistence": {
                **persistence,
                "store_path_basename": store_path_basename,
                # Auth may use Cadivor Supabase; migration *records* never use
                # the Streamlit Supabase data store.
                "streamlit_supabase_data_store_unused": True,
                "migration_database_required": True,
            },
        }
    )


def _security_limit_response(bucket: str, identity: str, limit: int, window: int):
    try:
        if security_limits.allowed(bucket, identity, limit, window):
            return None
    except security_limits.RateLimitUnavailable:
        logging.warning("security_rate_limit_unavailable bucket=%s", bucket)
        return _json({"detail": "Security checks are temporarily unavailable. Please try again."}, 503)
    return _json({"detail": "Too many requests. Please try again later."}, 429)


async def _security_ip_limit(request: Request, bucket: str, limit: int, window: int):
    if not _use_supabase_auth():
        return None
    return await run_in_threadpool(
        _security_limit_response, bucket, "ip:" + security_limits.client_address(request), limit, window
    )


async def auth_login(request: Request) -> JSONResponse:
    denied = await _security_ip_limit(request, "login-ip", 30, 300)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    if _use_supabase_auth() and email:
        denied = await run_in_threadpool(_security_limit_response, "login-account", "email:" + email[:320], 10, 600)
        if denied is not None:
            return denied
    # Client may send workspace_id; it is ignored — membership decides.
    requested_ws = body.get("workspace_id")
    try:
        if _use_supabase_auth():
            session = supabase_auth.login(
                email,
                password,
                requested_workspace_id=str(requested_ws or "") or None,
                invite_token=str(body.get("invite_token") or "") or None,
            )
        else:
            session = sandbox_login(
                email,
                password,
                requested_workspace_id=str(requested_ws or "") or None,
            )
    except AuthNotConfiguredError as exc:
        payload: dict[str, Any] = {
            "detail": str(exc),
            "setup_required": describe_auth().get("setup_required"),
        }
        if _use_supabase_auth():
            payload["missing_config_vars"] = supabase_auth.missing_config_vars()
        return _json(payload, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json(session)


async def auth_login_complete(request: Request) -> JSONResponse:
    """Finish Supabase sign-in after the user's MFA challenge has succeeded."""
    if not _use_supabase_auth():
        return _json({"detail": "Multi-factor sign-in requires Supabase Auth."}, 409)
    authorization = request.headers.get("authorization") or ""
    if not authorization.startswith("Bearer "):
        return _json({"detail": "Missing bearer token"}, 401)
    token = authorization.removeprefix("Bearer ").strip()
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        session = await run_in_threadpool(
            lambda: supabase_auth.complete_login_session(
                token,
                invite_token=str(body.get("invite_token") or "") or None,
            )
        )
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json(session)


def _web_origin(request: Request) -> str:
    """Prefer an allowlisted Origin / Referer; fall back to the first CADIVOR_WEB_ORIGINS entry."""
    candidates = [
        str(request.headers.get("origin") or "").strip().rstrip("/"),
        str(request.headers.get("referer") or "").strip().rstrip("/"),
    ]
    allowed = {origin.rstrip("/") for origin in _origins}
    for candidate in candidates:
        if not candidate:
            continue
        # Referer may include a path.
        origin = candidate.split("/login", 1)[0].split("/settings", 1)[0]
        if origin in allowed:
            return origin
        if any(origin.startswith(item) for item in allowed):
            return next(item for item in allowed if origin.startswith(item))
    https = [o for o in _origins if o.startswith("https://")]
    return (https[0] if https else (_origins[0] if _origins else "http://localhost:3000")).rstrip("/")



def _accepted_terms(body: dict) -> bool:
    value = body.get("accepted_terms")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _legal_acceptance_error(exc: legal_acceptance.LegalAcceptanceError) -> JSONResponse:
    return _json({"detail": exc.detail, "code": exc.code}, exc.status_code)


def _record_legal_acceptance(**kwargs):
    """Persist consent or raise LegalAcceptanceError (never creates accounts)."""
    return legal_acceptance.record_acceptance(**kwargs)


@offload_sync_handler
def auth_signup_config(_: Request) -> JSONResponse:
    """Expose public onboarding availability without exposing auth configuration."""
    enabled = bool(_use_supabase_auth() and supabase_auth.signup_enabled())
    return _json(
        {
            "signup_enabled": enabled,
            "trial_length_days": supabase_auth.TRIAL_DAYS,
            "invitations_enabled": True,
            **legal_acceptance.published_versions(),
        }
    )


async def auth_work_email_validate(request: Request) -> JSONResponse:
    if _throttled(request, "work-email-validation", limit=30, window=600):
        return _json({"detail": "Too many attempts. Please try again later."}, 429)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return _json({"detail": "Invalid JSON"}, 400)
        await run_in_threadpool(supabase_auth.require_work_email, str(body.get("email") or ""))
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError:
        return _json({"detail": "Work email validation is temporarily unavailable."}, 503)
    except (ValueError, TypeError):
        return _json({"detail": "Invalid JSON"}, 400)
    return _json({"ok": True})


async def auth_google_signup_complete(request: Request) -> JSONResponse:
    if not _use_supabase_auth() or not supabase_auth.signup_enabled():
        return _json({"detail": "Self-serve signup is not enabled"}, 503)
    token = _bearer_token(request)
    if not token:
        return _json({"detail": "Missing bearer token"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict) or not _accepted_terms(body):
        return _json({"detail": "Accept the Terms of Service and Privacy Policy to continue."}, 400)
    name = " ".join(str(body.get("workspace_name") or "").split())
    if not name or len(name) > 80:
        return _json({"detail": "Enter a workspace name of 1 to 80 characters."}, 400)
    try:
        user_id, email = await run_in_threadpool(supabase_auth.verified_google_user, token)
        acceptance = await run_in_threadpool(partial(legal_acceptance.record_acceptance_for_signup,
            email=email, user_id=user_id, source="signup", workspace_name=name,
            terms_version=str(body.get("terms_version") or "") or None,
            privacy_version=str(body.get("privacy_version") or "") or None))
        def finish():
            if not supabase_auth.get_auth_store().membership_for_user(user_id):
                supabase_auth._service_role_client().table("cadivor_signup_attribution").upsert({
                    "user_id": user_id, "source": "Google",
                    "utm": sanitize_marketing_attribution(body.get("marketing_attribution")),
                }, on_conflict="user_id", ignore_duplicates=True).execute()
            supabase_auth.ensure_owner_membership(user_id=user_id, email=email,
                workspace_name=name, allow_create=True)
            return supabase_auth.complete_login_session(token)
        session = await run_in_threadpool(finish)
    except legal_acceptance.LegalAcceptanceError as exc:
        return _legal_acceptance_error(exc)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except Exception:  # noqa: BLE001
        logging.exception("google_signup_completion_failed")
        return _json({"detail": "Workspace signup could not be completed. Please retry."}, 503)
    return _json(session)


async def auth_signup(request: Request) -> JSONResponse:
    if not _use_supabase_auth() or not supabase_auth.signup_enabled():
        return _json({"detail": "Self-serve signup is not enabled"}, 503)
    denied = await _security_ip_limit(request, "signup-ip", 5, 600)
    if denied is not None:
        return denied
    # Rate-limit before any consent write so retries cannot flood the audit log.
    if _throttled(request, "signup", limit=5, window=600):
        return _json(
            {"detail": "Too many signup attempts. Wait a few minutes and try again.", "code": "signup_rate_limited"},
            429,
        )
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    if not _accepted_terms(body):
        return _json(
            {"detail": "Agree to the Terms of Service and Privacy Policy to continue."},
            400,
        )
    # Validate payload + CAPTCHA before inserting consent.
    try:
        email_n, workspace_n, captcha_token = await run_in_threadpool(
            partial(supabase_auth.validate_signup_fields,
                str(body.get("email") or ""),
                str(body.get("password") or ""),
                str(body.get("workspace_name") or ""),
                captcha_token=str(body.get("captcha_token") or "") or None),
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    try:
        acceptance = legal_acceptance.record_acceptance_for_signup(
            email=email_n,
            source="signup",
            workspace_name=workspace_n or None,
            terms_version=str(body.get("terms_version") or "") or None,
            privacy_version=str(body.get("privacy_version") or "") or None,
        )
    except legal_acceptance.LegalAcceptanceError as exc:
        return _legal_acceptance_error(exc)
    try:
        result = supabase_auth.signup(
            email_n,
            str(body.get("password") or ""),
            workspace_n,
            captcha_token=captcha_token,
            marketing_attribution=sanitize_marketing_attribution(
                body.get("marketing_attribution")
            ),
        )
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    user_id = str((result or {}).get("user_id") or "") or None
    if user_id and acceptance and not acceptance.get("user_id"):
        linked = legal_acceptance.attach_user_id(
            acceptance_id=str(acceptance["id"]), user_id=user_id
        )
        if linked:
            acceptance = linked
    return _json(
        {
            "accepted": True,
            "message": "If this address can be registered, a verification link will arrive by email.",
            "acceptance_id": acceptance.get("id") if acceptance else None,
            "acceptance_user_linked": bool(acceptance and acceptance.get("user_id")),
            "acceptance_identity": (
                "user_id" if acceptance and acceptance.get("user_id") else "email"
            ),
            **legal_acceptance.published_versions(),
        },
        202,
    )


@offload_sync_handler
def auth_logout(request: Request) -> JSONResponse:
    authorization = request.headers.get("authorization") or ""
    if not authorization.startswith("Bearer "):
        return _json({"detail": "Missing bearer token"}, 401)
    token = authorization.removeprefix("Bearer ").strip()
    try:
        if _use_supabase_auth():
            supabase_auth.logout(token)
        else:
            sandbox_logout(token)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json({"ok": True, "logged_out": True})


@offload_sync_handler
def auth_me(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json(
        {
            "ok": True,
            "email": ctx["email"],
            "user_id": ctx["user_id"],
            "workspace": ctx["workspace"],
            "workspace_id": ctx["workspace_id"],
            "plan": ctx["plan"],
            "mode": ctx.get("mode") or "sandbox-jwt",
            "platform_role": ctx.get("platform_role"),
            "client_workspace_id_trusted": False,
            "trial_started_at": ctx.get("trial_started_at"),
            "trial_ends_at": ctx.get("trial_ends_at"),
            "trial_status": ctx.get("trial_status"),
            "trial_days_remaining": ctx.get("trial_days_remaining"),
        }
    )


@offload_sync_handler
def smoke_login(request: Request) -> JSONResponse:
    """Removed as the auth path — returns 410. Use POST /auth/login."""
    return _json(
        {
            "detail": "Smoke login removed. Use POST /auth/login with sandbox JWT auth.",
            "setup_required": describe_auth().get("setup_required"),
        },
        410,
    )



_INTAKE_TRUE = {"1", "true", "yes", "on"}


def _intake_options_from_form(form: Any) -> tuple[dict[str, Any], JSONResponse | None]:
    """Read the optional BOM intake choices (mapping, supplier mode, exclusions).

    Returns ``(options, error_response)``. The mapping is keyed by zero-based
    column index and is only ever the user's explicit choice.
    """
    mapping: dict[str, str] | None = None
    raw_mapping = str(form.get("column_mapping") or "").strip()
    if raw_mapping:
        try:
            parsed = json.loads(raw_mapping)
        except (TypeError, ValueError):
            parsed = None
        if (
            not isinstance(parsed, dict)
            or len(parsed) > 200
            or any(not isinstance(value, (str, type(None))) for value in parsed.values())
        ):
            return {}, _json(
                {"detail": "The column mapping is invalid.", "code": "invalid_column_mapping"},
                400,
            )
        mapping = {str(key): str(value or "ignore") for key, value in parsed.items()}
    corrections: dict[str, dict[str, str]] | None = None
    raw_corrections = str(form.get("row_corrections") or "").strip()
    if raw_corrections:
        try:
            parsed_corrections = json.loads(raw_corrections)
        except (TypeError, ValueError):
            parsed_corrections = None
        if not isinstance(parsed_corrections, dict) or any(
            not isinstance(fields, dict) for fields in parsed_corrections.values()
        ):
            return {}, _json(
                {"detail": "The row corrections are invalid.", "code": "invalid_row_corrections"},
                400,
            )
        corrections = {
            str(row): {str(k): "" if v is None else str(v) for k, v in fields.items()}
            for row, fields in parsed_corrections.items()
        }
    return (
        {
            "column_mapping": mapping,
            "row_corrections": corrections,
            "supplier_specific": str(form.get("supplier_specific") or "").strip().lower() in _INTAKE_TRUE,
            "default_supplier": str(form.get("default_supplier") or "").strip()[:120],
            "exclude_invalid_rows": str(form.get("exclude_invalid_rows") or "").strip().lower()
            in _INTAKE_TRUE,
        },
        None,
    )


async def boms_validate(request: Request) -> JSONResponse:
    """Validate a BOM upload without running the analysis engine."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        return _json({"detail": "Missing file"}, 400)
    filename = getattr(upload, "filename", None) or "bom.csv"
    limit = bom_validation.MAX_BOM_UPLOAD_BYTES
    payload = await upload.read(limit + 1)
    if len(payload) > limit:
        return _json(
            {
                "detail": "BOM file must be 10 MB or smaller.",
                "code": "payload_too_large",
                "ok": False,
                "can_analyze": False,
            },
            413,
        )
    intake_options, option_error = _intake_options_from_form(form)
    if option_error:
        return option_error
    preview = bom_validation.validation_preview(filename, payload, **intake_options)
    # Always return the preview payload so the UI can show column detection and
    # actionable errors without treating soft validation failure as a transport error.
    return _json({**preview, "workspace_id": ctx["workspace_id"]})


async def _run_boms_analyze_job(
    request: Request,
    ctx: dict[str, Any],
    form: Any,
    job_id: str,
    workspace_id: str,
) -> None:
    def progress_callback(**event: Any) -> None:
        bom_analysis_jobs.update_job(
            job_id,
            workspace_id,
            stage=str(event.get("stage") or "normalizing"),
            processed=int(event.get("processed") or 0),
            total=int(event.get("total") or 0),
            status_message=str(event.get("status_message") or "BOM analysis is running."),
            active_count=int(event.get("active_count") or 0),
        )

    try:
        result = await _analyze_bom_form(
            request,
            ctx,
            form,
            allow_one_time_purchase=True,
            progress_callback=progress_callback,
        )
        try:
            payload = json.loads(result.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        analysis_id = str(payload.get("analysis_id") or "").strip()
        if analysis_id and result.status_code == 200:
            bom_analysis_jobs.complete_job(
                job_id,
                workspace_id,
                report_url="/reports/" + analysis_id,
                total=int(payload.get("total_parts") or payload.get("total") or 0),
                result=payload,
            )
        else:
            detail = str(payload.get("detail") or "BOM analysis could not be completed.")
            bom_analysis_jobs.fail_job(
                job_id,
                workspace_id,
                status_message=detail,
                error_payload=payload or {"detail": detail},
                error_status=result.status_code if result.status_code != 200 else 500,
            )
    except Exception:  # noqa: BLE001
        logging.exception("BOM analysis background job failed: %s", job_id)
        bom_analysis_jobs.fail_job(
            job_id,
            workspace_id,
            status_message="BOM analysis could not be completed. Please retry.",
            error_payload={"detail": "BOM analysis could not be completed. Please retry."},
            error_status=500,
        )
    finally:
        upload = form.get("file")
        if callable(getattr(upload, "close", None)):
            try:
                await upload.close()
            except Exception:  # noqa: BLE001
                pass


async def boms_revision_preflight(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except (ValueError, TypeError):
        return _json({"detail": "Invalid revision details."}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid revision details."}, 400)
    project = str(body.get("project_name") or "").strip()
    bom = str(body.get("bom_name") or "").strip()
    revision = str(body.get("revision") or "").strip()
    if not project or not bom or not revision or len(revision) > 80:
        return _json({"detail": "Enter a project, BOM and revision label of up to 80 characters."}, 400)
    try:
        result = await run_in_threadpool(
            lambda: revision_preflight.revision_check(get_store(), ctx["workspace_id"], project, bom, revision)
        )
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not result["available"]:
        result["detail"] = revision_preflight.conflict_detail(revision, result["suggested_revision"])
        result["code"] = "revision_already_exists"
    return _json(result)


async def boms_analyze(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)

    raw_job_id = str(request.headers.get("x-cadivor-analysis-job-id") or "").strip()
    job_id = raw_job_id if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", raw_job_id) else ""
    workspace_id = str(ctx["workspace_id"])
    try:
        form = await request.form()
    except Exception:
        return _json({"detail": "Expected a multipart/form-data upload."}, 400)

    if not job_id:
        return await _analyze_bom_form(
            request,
            ctx,
            form,
            allow_one_time_purchase=True,
        )

    upload = form.get("file")
    if upload is None:
        return _json({"detail": "Missing file"}, 400)
    filename = getattr(upload, "filename", None) or "bom.csv"
    try:
        payload = await upload.read(bom_validation.MAX_BOM_UPLOAD_BYTES + 1)
    except Exception:
        return _json({"detail": "The uploaded file could not be read."}, 400)
    if len(payload) > bom_validation.MAX_BOM_UPLOAD_BYTES:
        return _json(
            {
                "detail": "BOM file must be 10 MB or smaller.",
                "code": "payload_too_large",
                "ok": False,
                "can_analyze": False,
            },
            413,
        )
    if not payload:
        return _json(
            {
                "detail": "Empty file",
                "code": "bom_validation_failed",
                "ok": False,
                "can_analyze": False,
            },
            400,
        )

    upload_headers = getattr(upload, "headers", None)
    try:
        await upload.close()
    except Exception:  # noqa: BLE001
        pass
    background_form = {
        key: value for key, value in form.items() if key != "file"
    }
    background_form["file"] = StarletteUploadFile(
        file=BytesIO(payload),
        filename=filename,
        headers=upload_headers,
    )
    bom_analysis_jobs.create_job(job_id, workspace_id)
    task = BackgroundTask(
        _run_boms_analyze_job,
        request,
        ctx,
        background_form,
        job_id,
        workspace_id,
    )
    return JSONResponse(
        {"job_id": job_id, "status": "running"},
        status_code=202,
        headers={"Cache-Control": "no-store"},
        background=task,
    )


async def boms_analyze_job(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    job_id = str(request.path_params.get("job_id") or "").strip()
    if not job_id or len(job_id) > 128:
        return _json({"detail": "Analysis job not found."}, 404)
    job = bom_analysis_jobs.get_job(job_id, str(ctx["workspace_id"]))
    if not job:
        return _json({"detail": "Analysis job not found."}, 404)
    return JSONResponse(job, headers={"Cache-Control": "no-store"})


async def developer_api_analyze_post(request: Request) -> JSONResponse:
    ctx, denied = await _developer_api_key_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _developer_api_entitled(ctx):
        return _json({"detail": "Developer API access is not active for this account."}, 403)
    if _throttled(request, "developer-api-analysis", limit=5, window=60, identity=ctx["key_id"]):
        return _json({"detail": "Analysis submission rate limit reached. Retry shortly."}, 429)
    try:
        form = await request.form()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Expected a multipart/form-data upload."}, 400)
    result = await _analyze_bom_form(request, ctx, form, allow_one_time_purchase=False)
    if result.status_code == 200:
        try:
            payload = json.loads(result.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return result
        analysis_id = str(payload.get("analysis_id") or "").strip()
        if analysis_id:
            origin = _web_origin(request)
            payload["report_url"] = f"{origin}/reports/{analysis_id}"
            payload["report_endpoint"] = f"/v1/reports/{analysis_id}"
            response = JSONResponse(payload, headers={"Cache-Control": "no-store"})
            try:
                await run_in_threadpool(
                    developer_webhooks.queue_event,
                    get_store(),
                    workspace_id=ctx["workspace_id"],
                        event_type="analysis.completed",
                        event_id=(
                            "evt_analysis_"
                            + hashlib.sha256(str(analysis_id).encode("utf-8")).hexdigest()[:32]
                        ),
                    data={
                        "analysis_id": analysis_id,
                        "report_url": payload["report_url"],
                        "total_parts": payload.get("total_parts"),
                        "high_risk_count": payload.get("high_risk_count"),
                        "medium_risk_count": payload.get("medium_risk_count"),
                        "low_risk_count": payload.get("low_risk_count"),
                    },
                )
                response.background = BackgroundTask(
                    developer_webhooks.dispatch_due,
                    get_store(),
                    workspace_id=ctx["workspace_id"],
                    limit=100,
                )
            except Exception:  # noqa: BLE001
                logging.error("developer_webhook_analysis_event_queue_failed")
            return response
    return result


async def _analyze_bom_form(
    request: Request,
    ctx: dict[str, Any],
    form: Any,
    *,
    allow_one_time_purchase: bool,
    progress_callback: Callable[..., None] | None = None,
) -> JSONResponse:
    upload = form.get("file")
    if upload is None:
        return _json({"detail": "Missing file"}, 400)
    filename = getattr(upload, "filename", None) or "bom.csv"
    # Keep the analyze endpoint under the same upload limit as the validation
    # preview. The browser disables oversized files, but the API must enforce
    # the contract independently for direct callers as well.
    payload = await upload.read(bom_validation.MAX_BOM_UPLOAD_BYTES + 1)
    if len(payload) > bom_validation.MAX_BOM_UPLOAD_BYTES:
        return _json(
            {
                "detail": "BOM file must be 10 MB or smaller.",
                "code": "payload_too_large",
                "ok": False,
                "can_analyze": False,
            },
            413,
        )
    if not payload:
        return _json(
            {
                "detail": "Empty file",
                "code": "bom_validation_failed",
                "ok": False,
                "can_analyze": False,
            },
            400,
        )

    # Validation is authoritative on the server. Do not depend on the UI's
    # preview gate: malformed or empty-part files must not consume plan/report
    # credits or create projects, BOMs, revisions, and empty analyses.
    intake_options, option_error = _intake_options_from_form(form)
    if option_error:
        return option_error
    preview = bom_validation.validation_preview(filename, payload, **intake_options)
    if not preview.get("can_analyze"):
        return _json(
            {
                "detail": "BOM validation failed. Analysis was not saved.",
                "code": "bom_validation_failed",
                "ok": False,
                "can_analyze": False,
                "validation": preview,
            },
            400,
        )
    project_name = str(form.get("project_name") or "").strip() or None
    bom_name = str(form.get("bom_name") or "").strip() or None
    revision = str(form.get("revision") or "").strip() or None
    derived_from_analysis_id = str(form.get("source_analysis_id") or "").strip() or None
    force_supplier_refresh = str(form.get("force_supplier_refresh") or "").lower() == "true"
    if force_supplier_refresh and not derived_from_analysis_id:
        return _json({"detail": "Live re-verification requires a saved source report."}, 400)
    applied_decision_ids_raw = str(form.get("applied_decision_ids") or "").strip()
    applied_decision_ids: list[str] = []
    if applied_decision_ids_raw:
        try:
            parsed_decision_ids = json.loads(applied_decision_ids_raw)
        except (TypeError, ValueError):
            return _json({"detail": "Applied decision references are invalid."}, 400)
        if not isinstance(parsed_decision_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in parsed_decision_ids
        ):
            return _json({"detail": "Applied decision references are invalid."}, 400)
        applied_decision_ids = list(dict.fromkeys(item.strip() for item in parsed_decision_ids))
    used_decision_ids_raw = str(form.get("used_decision_ids") or "").strip()
    used_decision_ids: list[str] = []
    if used_decision_ids_raw:
        try:
            parsed_decision_ids = json.loads(used_decision_ids_raw)
        except (TypeError, ValueError):
            return _json({"detail": "Replacement decision references are invalid."}, 400)
        if not isinstance(parsed_decision_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in parsed_decision_ids
        ):
            return _json({"detail": "Replacement decision references are invalid."}, 400)
        used_decision_ids = list(dict.fromkeys(item.strip() for item in parsed_decision_ids))
    elif applied_decision_ids:
        # Keep parsing deterministic; the request is rejected below because
        # an earlier approval cannot approve a newly analyzed revision.
        used_decision_ids = list(applied_decision_ids)
    if set(applied_decision_ids) - set(used_decision_ids):
        return _json({"detail": "Approved decisions must also be listed as applied candidates."}, 400)
    if applied_decision_ids:
        return _json(
            {
                "detail": (
                    "Earlier approvals are historical context only. Create the new revision, "
                    "then record a fresh decision against that revision."
                )
            },
            400,
        )
    if (applied_decision_ids or used_decision_ids) and not derived_from_analysis_id:
        return _json({"detail": "Replacement decisions require a source BOM report."}, 400)
    approved_alternates = []
    if derived_from_analysis_id:
        source_report = _get_visible_report(
            derived_from_analysis_id, workspace_id=ctx["workspace_id"]
        )
        if not source_report:
            return _json({"detail": "Source BOM report not found"}, 404)
        # Check before reserving credits or starting any supplier requests.
        check = await run_in_threadpool(
            lambda: revision_preflight.revision_check(
                get_store(), ctx["workspace_id"],
                project_name or "General", bom_name or filename, revision or "A",
            )
        )
        if not check["available"]:
            return _json({
                "code": "revision_already_exists",
                "detail": revision_preflight.conflict_detail(revision or "A", check["suggested_revision"]),
                "suggested_revision": check["suggested_revision"],
            }, 409)
        if applied_decision_ids or used_decision_ids:
            decisions_by_id: dict[str, dict[str, Any]] = {}
            # Carry decision records as review context across same-BOM history.
            # Their prior approval never transfers to the new revision.
            cursor_report = source_report
            seen_report_ids = {derived_from_analysis_id}
            inherited_decision_ids = set(source_report.get("used_decision_ids") or [])
            inherited_decision_ids.update(source_report.get("applied_decision_ids") or [])
            for depth in range(12):
                cursor_id = str(cursor_report.get("id") or cursor_report.get("analysis_id") or "").strip()
                if not cursor_id:
                    break
                records = get_store().list_decision_records(
                    workspace_id=ctx["workspace_id"],
                    analysis_id=cursor_id,
                )
                for record in records:
                    record_id = str(record.get("id") or record.get("decision_id") or "")
                    if depth == 0 or record_id in inherited_decision_ids:
                        if record_id:
                            decisions_by_id[record_id] = record
                ancestor_id = str(cursor_report.get("derived_from_analysis_id") or "").strip()
                if not ancestor_id or ancestor_id in seen_report_ids:
                    break
                seen_report_ids.add(ancestor_id)
                ancestor = _get_visible_report(ancestor_id, workspace_id=ctx["workspace_id"])
                source_bom_id = str(source_report.get("bom_id") or "")
                if not ancestor or not source_bom_id or str(ancestor.get("bom_id") or "") != source_bom_id:
                    break
                cursor_report = ancestor
            if any(
                decision_id not in decisions_by_id
                or decisions_by_id[decision_id].get("decision") == "reject_alternate"
                for decision_id in used_decision_ids
            ):
                return _json(
                    {"detail": "Only non-rejected candidates linked to this BOM's revision history can be applied."},
                    400,
                )
            revised_parts = parse_bom_bytes(filename, payload, **intake_options)
            revised_mpns = {
                str(value or "").strip().casefold()
                for value in revised_parts.get("mpn", [])
                if str(value or "").strip()
            }
            for decision_id in used_decision_ids:
                decision = decisions_by_id[decision_id]
                current_mpn = str(decision.get("part_a") or "").strip().casefold()
                if decision.get("decision_candidate_scope") == "all_selected":
                    candidates = decision.get("decision_candidate_mpns")
                    if not isinstance(candidates, list):
                        candidates = []
                else:
                    candidates = [decision.get("part_b")]
                present_candidates = {
                    str(candidate or "").strip().casefold()
                    for candidate in candidates
                    if str(candidate or "").strip().casefold() in revised_mpns
                }
                if not present_candidates or len(present_candidates) != 1 or current_mpn in revised_mpns:
                    return _json(
                        {
                            "detail": (
                                "The new BOM must contain exactly one saved candidate for each linked decision and remove its source part."
                            )
                        },
                        400,
                    )
            from apps.api.carried_avl import approved_alternates_metadata
            revised_rows = [
                {"MPN": str(row.get("mpn") or ""), "Manufacturer": str(row.get("manufacturer") or "")}
                for row in revised_parts.to_dict("records")
            ]
            approved_alternates = approved_alternates_metadata(
                {"id": "pending", "used_decision_ids": used_decision_ids, "parts": revised_rows},
                seen_report_ids, list(decisions_by_id.values()),
            )
    unique_part_count = int(preview.get("unique_part_count") or 0)
    if progress_callback:
        progress_callback(
            stage="normalizing",
            processed=0,
            total=unique_part_count,
            status_message=f"Normalizing part numbers and manufacturer aliases for {unique_part_count} components.",
        )

    analysis_id = str(uuid.uuid4())
    reserved_order_id = ""
    reserved_usage_credit_id = ""
    try:
        usage_limits = plan_limits.assert_analysis_allowed(
            workspace_id=ctx["workspace_id"],
            ctx=ctx,
            part_count=unique_part_count,
            analysis_id=analysis_id,
        )
        reserved_usage_credit_id = str(
            (usage_limits.get("usage") or {}).get("overage_credit_reservation_id") or ""
        )

    except plan_limits.PlanLimitError as exc:
        if not allow_one_time_purchase:
            return _json(
                {
                    "code": exc.code,
                    "detail": exc.detail,
                    "limits": exc.limits,
                    "billing_action": "none",
                },
                402,
            )
        if unique_part_count > 1000:
            return _json({
                "code": "one_time_report_size_limit",
                "detail": f"This BOM has {unique_part_count} unique manufacturer/MPN pairs. One-time reports cover at most 1,000.",
                "limits": exc.limits,
                "one_time_report": {"href": "/single-bom-report", "max_components": 1000},
            }, 402)
        try:
            purchase, purchase_status = one_time_report_service.request_action(
                access_token=request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
                action="reserve",
                payload={"analysis_id": analysis_id, "unique_count": unique_part_count},
            )
        except one_time_report_service.OneTimeReportServiceError:
            purchase, purchase_status = {}, 503
        if purchase_status == 200 and purchase.get("ok") and purchase.get("order_id"):
            reserved_order_id = str(purchase["order_id"])
        else:
            if unique_part_count > 100:
                return _json({
                    "code": "one_time_report_size_limit",
                    "detail": (f"This BOM has {unique_part_count} unique manufacturer/MPN pairs. "
                               "The $49 report covers 100. Review large-report upgrade availability before retrying."),
                    "limits": exc.limits,
                    "one_time_report": {"href": "/single-bom-report", "max_components": 1000},
                }, 402)
            status_code = purchase_status if purchase_status in {401, 403} else 402
            detail = (
                str(purchase.get("detail") or "Verify your email before using a one-time report.")
                if status_code == 403
                else (
                    "Your plan limit has been reached. A paid one-time report credit can "
                    "unlock one complete BOM analysis for up to 100 unique components."
                )
            )
            return _json(
                {
                    "code": "one_time_report_required",
                    "detail": detail,
                    "plan_limit": {"code": exc.code, "detail": exc.detail},
                    "limits": exc.limits,
                    "one_time_report": {
                        "href": "/single-bom-report",
                        "max_components": 100,
                    },
                },
                status_code,
            )

    access_token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        report = await run_in_threadpool(
            analyze_upload,
            filename=filename,
            payload=payload,
            workspace_id=ctx["workspace_id"],
            project_name=project_name,
            bom_name=bom_name,
            revision=revision,
            analysis_id=analysis_id,
            derived_from_analysis_id=derived_from_analysis_id,
            applied_decision_ids=applied_decision_ids,
            used_decision_ids=used_decision_ids,
            approved_alternates=approved_alternates,
            progress_callback=progress_callback,
            **({"force_supplier_refresh": True} if force_supplier_refresh else {}),
            **intake_options,
        )
    except PersistenceNotConfiguredError as exc:
        if reserved_usage_credit_id:
            plan_limits._finish_overage_credit(ctx, reserved_usage_credit_id, commit=False)
        if reserved_order_id:
            _release_one_time_credit_if_report_was_not_saved(
                access_token=access_token,
                order_id=reserved_order_id,
                analysis_id=analysis_id,
                workspace_id=ctx["workspace_id"],
            )
        return _json({"detail": str(exc), "code": "persistence_not_configured"}, 503)
    except PersistenceVerifyError as exc:
        if reserved_usage_credit_id:
            plan_limits._finish_overage_credit(ctx, reserved_usage_credit_id, commit=False)
        if reserved_order_id:
            _release_one_time_credit_if_report_was_not_saved(
                access_token=access_token,
                order_id=reserved_order_id,
                analysis_id=analysis_id,
                workspace_id=ctx["workspace_id"],
            )
        return _json(
            {
                "detail": str(exc),
                "code": "persistence_verify_failed",
                "persisted": False,
            },
            503,
        )
    except Exception as exc:  # noqa: BLE001
        if reserved_usage_credit_id:
            plan_limits._finish_overage_credit(ctx, reserved_usage_credit_id, commit=False)
        if reserved_order_id:
            _release_one_time_credit_if_report_was_not_saved(
                access_token=access_token,
                order_id=reserved_order_id,
                analysis_id=analysis_id,
                workspace_id=ctx["workspace_id"],
            )
        from apps.api.synthetic_analyze import SupplierPreflightUnavailable
        if isinstance(exc, SupplierPreflightUnavailable):
            return _json({"detail": str(exc), "code": "supplier_preflight_unavailable"}, 503)
        if revision_preflight.is_revision_unique_violation(exc):
            try:
                check = await run_in_threadpool(
                    lambda: revision_preflight.revision_check(
                        get_store(), ctx["workspace_id"],
                        project_name or "General", bom_name or filename, revision or "A",
                    )
                )
                suggestion = check["suggested_revision"]
            except Exception:  # noqa: BLE001 - retain a safe message if storage is unavailable
                suggestion = revision_preflight.next_revision(revision or "A", [revision or "A"])
            return _json({
                "code": "revision_already_exists",
                "detail": revision_preflight.conflict_detail(revision or "A", suggestion),
                "suggested_revision": suggestion,
            }, 409)
        return _json({"detail": str(exc)}, 400)

    if not report.get("persisted"):
        if reserved_usage_credit_id:
            plan_limits._finish_overage_credit(ctx, reserved_usage_credit_id, commit=False)
        if reserved_order_id:
            _release_one_time_credit_if_report_was_not_saved(
                access_token=access_token,
                order_id=reserved_order_id,
                analysis_id=str(report.get("id") or analysis_id),
                workspace_id=ctx["workspace_id"],
            )
        return _json(
            {
                "detail": (
                    "BOM analysis completed but was not saved to workspace storage. "
                    "Retry the analysis."
                ),
                "code": "persistence_verify_failed",
                "analysis_id": report.get("id"),
                "persisted": False,
            },
            503,
        )

    if reserved_usage_credit_id and not plan_limits._finish_overage_credit(
        ctx, reserved_usage_credit_id, commit=True
    ):
        return _json(
            {
                "code": "overage_credit_reconciliation_pending",
                "detail": "Your BOM analysis was saved. Usage credit reconciliation is still processing; open it from Reports.",
                "analysis_id": report["id"],
                "persisted": True,
            },
            503,
        )

    await run_in_threadpool(partial(admin_intelligence.record, ctx, "bom_uploaded",
        metadata={"analysis_id": str(report["id"])}))
    payment_reconciled = True
    if reserved_order_id:
        try:
            consumed, consume_status = one_time_report_service.request_action(
                access_token=access_token,
                action="consume",
                payload={"order_id": reserved_order_id, "analysis_id": report["id"]},
            )
            payment_reconciled = consume_status == 200 and bool(consumed.get("ok"))
        except one_time_report_service.OneTimeReportServiceError:
            payment_reconciled = False

    if reserved_order_id and not payment_reconciled:
        return _json(
            {
                "code": "one_time_report_reconciliation_pending",
                "detail": "Your paid report was saved. Payment reconciliation is still processing; open it from Reports.",
                "analysis_id": report["id"],
                "persisted": bool(report.get("persisted")),
            },
            503,
        )
    hierarchy = report.get("hierarchy") or {}
    top = hierarchy.get("top_level") or {}
    return _json(
        {
            "analysis_id": report["id"],
            "total_parts": report["total_parts"],
            "health_score": report["health_score"],
            "health_status": report["health_status"],
            "high_risk_count": report["high_risk_count"],
            "medium_risk_count": report["medium_risk_count"],
            "low_risk_count": report["low_risk_count"],
            "mode": report["mode"],
            "workspace_id": report.get("workspace_id"),
            "project_id": report.get("project_id"),
            "project_name": report.get("project_name"),
            "bom_id": report.get("bom_id"),
            "bom_name": report.get("bom_name"),
            "revision": report.get("revision"),
            "persisted": True,
            "has_hierarchy": bool(hierarchy.get("has_hierarchy")),
            "top_rolled_risk": top.get("rolled_risk_level"),
        }
    )


@offload_sync_handler
def report_directory_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        rows = report_directory.directory(store=get_store(), workspace_id=ctx["workspace_id"],
                                          production=is_production_runtime())
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "runs": rows})


async def report_display_update(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("name"), str):
            return _json({"detail": "A report title is required."}, 400)
        result = await run_in_threadpool(
            lambda: report_directory.rename_snapshot(store=get_store(), workspace_id=ctx["workspace_id"],
                analysis_id=request.path_params["analysis_id"], name=body["name"])
        )
    except (ValueError, TypeError) as exc:
        return _json({"detail": str(exc)}, 400)
    except (WorkspaceAccessError, LookupError):
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not result:
        return _json({"detail": "Report not found"}, 404)
    return _json({"ok": True, "report": result})


@offload_sync_handler
def reports_list(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if request is not None and request.query_params.get("view") == "selector":
        try:
            store = get_store()
            if getattr(store, "backend", "") == "postgres":
                reports = store.list_procurement_analyses(
                    workspace_id=ctx["workspace_id"], production=is_production_runtime()
                )
            else:
                reports = [{key: row.get(key) for key in ("id", "project_name", "bom_name", "filename", "revision")}
                           for row in list_reports(workspace_id=ctx["workspace_id"])]
            return _json({"ok": True, "reports": reports})
        except PersistenceNotConfiguredError as exc:
            return _json({"detail": str(exc)}, 503)
    persistence = describe_persistence()
    try:
        store = get_store()
        if getattr(store, "backend", "") == "postgres":
            from apps.api.report_cards import list_report_cards
            reports = list_report_cards(store, ctx["workspace_id"])
        else:
            reports = list_reports(workspace_id=ctx["workspace_id"])
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    reports = customer_visible_analyses(
        reports, production=is_production_runtime()
    )
    # Do not surface deployment service gaps (billing/email/connectors) as a
    # Reports warning card — those belong in Settings / health diagnostics.
    return _json(
        {
            "ok": True,
            "mode": "workspace-reports",
            "workspace_id": ctx["workspace_id"],
            "persistence": persistence["backend"],
            "gap": None,
            "reports": reports,
        }
    )


@offload_sync_handler
def reports_delete(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    try:
        store = get_store()
        deleted = delete_report(analysis_id, workspace_id=ctx["workspace_id"])
        if not deleted:
            return _json({"detail": "Report not found"}, 404)
        if getattr(store, "backend", "file") != "postgres":
            monitoring_store.delete_analysis_scopes(ctx["workspace_id"], [analysis_id])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "deleted": analysis_id, "workspace_id": ctx["workspace_id"]})


@offload_sync_handler
def projects_list(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    persistence = describe_persistence()
    try:
        store = get_store()
        projects = store.list_projects(workspace_id=ctx["workspace_id"])
        reports = customer_visible_analyses(
            list_reports(workspace_id=ctx["workspace_id"]),
            production=is_production_runtime(),
        )
        projects = customer_visible_projects(
            projects, reports, production=is_production_runtime()
        )
        projects = _refresh_project_report_summaries(projects, reports)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json(
        {
            "ok": True,
            "mode": "workspace-projects",
            "workspace_id": ctx["workspace_id"],
            "persistence": persistence["backend"],
            "projects": projects,
        }
    )


async def boms_update(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    bom_id = request.path_params["bom_id"]
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "A project name or project id is required."}, 400)
    if "name" not in body and not str(body.get("project_id") or "").strip():
        return _json({"detail": "A project name or project id is required."}, 400)
    try:
        updated = get_store().update_bom(
            bom_id,
            workspace_id=ctx["workspace_id"],
            name=(str(body["name"]) if body.get("name") is not None else None),
            project_id=(str(body.get("project_id") or "").strip() or None),
        )
    except WorkspaceAccessError:
        return _json({"detail": "BOM not found"}, 404)
    except LookupError:
        return _json({"detail": "BOM not found"}, 404)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "bom": updated, "workspace_id": ctx["workspace_id"]})


@offload_sync_handler
def boms_delete(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    bom_id = request.path_params["bom_id"]
    try:
        store = get_store()
        analysis_ids = store.delete_bom(
            bom_id, workspace_id=ctx["workspace_id"]
        )
        if analysis_ids is None:
            return _json({"detail": "BOM not found"}, 404)
        if getattr(store, "backend", "file") != "postgres":
            monitoring_store.delete_analysis_scopes(ctx["workspace_id"], analysis_ids)
    except WorkspaceAccessError:
        return _json({"detail": "BOM not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json(
        {
            "ok": True,
            "deleted": bom_id,
            "deleted_analysis_count": len(analysis_ids),
            "workspace_id": ctx["workspace_id"],
        }
    )


async def projects_update(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    project_id = request.path_params["project_id"]
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        updated = get_store().update_project(
            project_id,
            workspace_id=ctx["workspace_id"],
            name=str(body.get("name") or ""),
        )
    except WorkspaceAccessError:
        return _json({"detail": "Project not found"}, 404)
    except LookupError:
        return _json({"detail": "Project not found"}, 404)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "project": updated, "workspace_id": ctx["workspace_id"]})


@offload_sync_handler
def projects_delete(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    project_id = request.path_params["project_id"]
    try:
        deleted = delete_project_record(project_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Project not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not deleted:
        return _json({"detail": "Project not found"}, 404)
    return _json({"ok": True, "deleted": project_id, "workspace_id": ctx["workspace_id"]})


@offload_sync_handler
def workspace_home(request: Request) -> JSONResponse:
    dashboard = request is not None and request.query_params.get("view") in {"dashboard", "summary"}
    timings: dict[str, float] = {}
    pending_snapshot: tuple[str, Future] | None = None
    def start_snapshot(workspace_id: str) -> None:
        nonlocal pending_snapshot
        future = _start_home_snapshot(workspace_id)
        if future is not None:
            pending_snapshot = (workspace_id, future)
    is_full_dashboard = dashboard and request.query_params.get("view") == "dashboard"
    ctx, denied = (
        _home_auth_context(request, timings, start_snapshot if is_full_dashboard else None)
        if dashboard else _auth_context(request)
    )
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    data_started = time.perf_counter()
    try:
        workspace_id = ctx["workspace_id"]
        store = get_store()
        production = is_production_runtime()
        if (dashboard and request.query_params.get("view") == "summary"
                and getattr(store, "backend", "") == "postgres"):
            overview = store.home_dashboard_overview(workspace_id=workspace_id)
            latest = overview.get("latest")
            response = _json({
                "ok": True, "mode": "workspace-home-summary", "workspace_id": workspace_id,
                "metrics": {key: int(overview.get(key) or 0)
                            for key in ("saved_analyses", "saved_boms", "active_projects")},
                "recent_analyses": [latest] if latest else [],
            })
            timings["dashboard_data"] = round((time.perf_counter() - data_started) * 1000, 1)
            response.headers["Server-Timing"] = ", ".join(
                f"{name};dur={duration}" for name, duration in timings.items()
            )
            return response
        dashboard_assessments: dict[str, list[dict[str, Any]]] = {}
        if getattr(store, "backend", "") == "postgres" and request.query_params.get("view") == "dashboard":
            # Home displays recent reviews and reviews findings from the
            # latest 8. Avoid transferring and scoring every historical BOM.
            # Workspace counts still use the complete list of summaries.
            database_started = time.perf_counter()
            snapshot = None
            if pending_snapshot and pending_snapshot[0] == workspace_id:
                try:
                    snapshot = pending_snapshot[1].result()
                except Exception:
                    # A failed speculative read must not prevent the authorized fallback.
                    logging.getLogger(__name__).warning("Home snapshot prefetch failed")
            if snapshot is None:
                snapshot = store.home_dashboard_snapshot(workspace_id=workspace_id)
            report_rows, saved_parts, project_index = snapshot
            reports = customer_visible_analyses(report_rows, production=production)
            timings["dashboard_db"] = round((time.perf_counter() - database_started) * 1000, 1)
            by_id: dict[str, list[dict[str, Any]]] = {}
            for part in saved_parts:
                by_id.setdefault(str(part.get("analysis_id") or ""), []).append(part)
            from apps.api.home_assessments import home_report_assessments
            dashboard_assessments = {
                str(row["id"]): home_report_assessments(
                    workspace_id, str(row["id"]), by_id.get(str(row["id"]), [])
                )
                for row in reports[:8]
            }
            reports = [
                {**row, **assess_saved_report({"parts": by_id.get(str(row["id"]), [])},
                                            assessments=dashboard_assessments[str(row["id"])])}
                if index < 8 else row
                for index, row in enumerate(reports)
            ]
            projects = customer_visible_projects(
                project_index, reports, production=production
            )
            # This view is consumed only by Home. The full hierarchy and
            # action definitions remain available from the standard endpoint.
            payload = {
                "ok": True, "mode": "workspace-home-dashboard", "workspace_id": workspace_id,
                "metrics": {
                    "active_projects": len(projects),
                    "saved_boms": sum(int(project.get("bom_count") or 0) for project in projects),
                },
                "projects": [], "next_actions": [],
            }
        elif getattr(store, "backend", "") == "postgres":
            # Reuse the evidence-recalculated summaries and parts. The home
            # handler builds current priority items below, so skip the unused
            # hierarchy priority pass in the store.
            with store.read_session():
                report_rows, saved_parts = list_reports_with_parts(workspace_id=workspace_id)
                reports = customer_visible_analyses(report_rows, production=production)
                payload = store.home_dashboard(workspace_id=workspace_id, production=production,
                                               reports=reports, include_priority=False)
        else:
            payload = store.home_dashboard(workspace_id=workspace_id, production=production)
            report_rows, saved_parts = list_reports_with_parts(workspace_id=workspace_id)
            reports = customer_visible_analyses(report_rows, production=production)
        payload = dict(payload)
        payload["projects"] = _refresh_project_report_summaries(
            list(payload.get("projects") or []), reports
        )
        payload["recent_analyses"] = reports[:8] if getattr(store, "backend", "") == "postgres" and dashboard else reports[:12]
        parts_by_analysis: dict[str, list[dict[str, Any]]] = {}
        for part in saved_parts:
            if not isinstance(part, dict):
                continue
            part_analysis_id = str(part.get("analysis_id") or "").strip()
            if part_analysis_id:
                parts_by_analysis.setdefault(part_analysis_id, []).append(part)
        current_priorities = []
        for summary in reports[:8]:
            analysis_id = str(summary.get("id") or summary.get("analysis_id") or "")
            if analysis_id:
                parts = parts_by_analysis.get(analysis_id, [])
                current_priorities.extend(current_priority_items(
                    {"parts": parts}, summary, assessments=dashboard_assessments.get(analysis_id), limit=3
                ))
        payload["priority_risks"] = current_priorities
        counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "needs_verification": 0}
        for item in current_priorities:
            level = str(item.get("risk_level") or "").casefold()
            bucket = "high" if level == "critical" else next(
                (candidate for candidate in ("high", "medium", "low") if candidate in level),
                "needs_verification",
            )
            counts[bucket] += 1
        payload["priority_severity_counts"] = counts
        metrics = dict(payload.get("metrics") or {})
        metrics["saved_analyses"] = len(reports)
        metrics["priority_items"] = len(current_priorities)
        metrics["open_blockers"] = counts["critical"] + counts["high"]
        payload["metrics"] = metrics
        response = _json(payload)
        if dashboard:
            timings["dashboard_data"] = round((time.perf_counter() - data_started) * 1000, 1)
            # Aggregate durations only. No identity or workspace data is exposed.
            response.headers["Server-Timing"] = ", ".join(
                f"{name};dur={duration}" for name, duration in timings.items()
            )
        return response
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)


@offload_sync_handler
def workspace_priority_queue(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        workspace_id = ctx["workspace_id"]
        try:
            offset = max(0, int(request.query_params.get("offset") or 0))
        except (TypeError, ValueError):
            return _json({"detail": "Invalid priority queue offset"}, 400)
        report_page_size = 8
        reports = customer_visible_analyses(
            list_reports(workspace_id=workspace_id),
            production=is_production_runtime(),
        )
        report_page = reports[offset : offset + report_page_size]
        items: list[dict[str, Any]] = []
        for summary in report_page:
            analysis_id = str(summary.get("id") or summary.get("analysis_id") or "")
            report = get_report(analysis_id, workspace_id=workspace_id) if analysis_id else None
            if not report:
                continue
            for item in current_priority_items(report, summary):
                items.append({
                    **item,
                    "filename": summary.get("filename"),
                    "revision": summary.get("revision"),
                    "created_at": summary.get("created_at"),
                })
        next_offset = offset + len(report_page)
        return _json({
            "ok": True,
            "items": items,
            "reports_total": len(reports),
            "reports_loaded": next_offset,
            "reports_scanned": len(report_page),
            "next_offset": next_offset,
            "has_more": next_offset < len(reports),
        })
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)


@offload_sync_handler
def reports_csv_get(request: Request) -> Response:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not report:
        return _json({"detail": "Report not found"}, 404)
    export_report = annotate_with_decisions(report, get_store(), ctx["workspace_id"], analysis_id)
    payload, media_type, _ = build_report_export(export_report, "csv")
    admin_intelligence.record(ctx, "report_exported", metadata={"format": "csv", "analysis_id": analysis_id})
    return Response(
        payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_download_stem(report)}.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@offload_sync_handler
def report_discovery_status_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        status = get_store().get_alternate_discovery_status(
            str(request.path_params["analysis_id"]), workspace_id=str(ctx["workspace_id"]))
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if status is None:
        return _json({"detail": "Report not found"}, 404)
    return _json(status)


def _attach_supplier_runtime(report: dict) -> dict:
    if report.get("supplier_pipeline"):
        try:
            from integrations.supplier_request_manager import shared_state
            report["supplier_runtime"] = {"digikey": shared_state().quota_status("digikey")}
        except Exception:
            logging.warning("Supplier quota status unavailable for report")
    return report


@offload_sync_handler
def report_summary_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    store = get_store()
    try:
        if getattr(store, "backend", "") == "postgres":
            summary = store.get_bento_summary(analysis_id, workspace_id=ctx["workspace_id"])
        else:
            from apps.api.bento_summary import build_bento_summary
            report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
            summary = build_bento_summary(annotate_with_decisions(
                report, store, ctx["workspace_id"], analysis_id
            )) if report else None
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not summary or (is_production_runtime() and is_internal_test_fixture_analysis(summary)):
        return _json({"detail": "Report not found"}, 404)
    return _json(summary)


@offload_sync_handler
def supplier_runtime_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        from integrations.supplier_request_manager import shared_state
        return _json({"digikey": shared_state().quota_status("digikey")})
    except Exception:
        logging.warning("Supplier quota status unavailable for report")
        return _json({"detail": "Supplier status unavailable"}, 503)


@offload_sync_handler
def reports_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    dashboard = request.query_params.get("view") == "dashboard"
    store = get_store()
    if not dashboard:
        # Release the database connection before the CPU-heavy evidence projection.
        # Auth uses Supabase's separate service and has already completed.
        try:
            scope = store.read_session() if getattr(store, "backend", "") == "postgres" else nullcontext()
            with scope:
                report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
                if not report:
                    return _json({"detail": "Report not found"}, 404)
                records = store.list_decision_records(workspace_id=ctx["workspace_id"], analysis_id=analysis_id)
                scenarios = store.list_supply_scenarios(workspace_id=ctx["workspace_id"], analysis_id=analysis_id)
                costs = store.list_cost_decisions(workspace_id=ctx["workspace_id"], analysis_id=analysis_id)
            from apps.api.decision_risk import apply_decision_risk
            from apps.api.evidence_contract import annotate_report_parts
            enriched = apply_decision_risk(annotate_report_parts(report), records, analysis_id)
            enriched.update(supply_scenarios=scenarios, cost_decisions=costs)
            return _json(_attach_supplier_runtime(enriched))
        except WorkspaceAccessError:
            return _json({"detail": "Report not found"}, 404)
        except PersistenceNotConfiguredError as exc:
            return _json({"detail": str(exc)}, 503)
    generation = None
    if dashboard and getattr(store, "backend", "") == "postgres":
        generation = store.dashboard_preview_generation(workspace_id=ctx["workspace_id"])
        preview = store.get_dashboard_preview(analysis_id, workspace_id=ctx["workspace_id"], generation=generation)
        if preview is not None:
            # Cache entries are written only after the same workspace visibility checks below.
            if is_internal_test_fixture_analysis(preview) and is_production_runtime():
                return _json({"detail": "Report not found"}, 404)
            return _json(_attach_supplier_runtime(preview))
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not report:
        return _json({"detail": "Report not found"}, 404)
    try:
        workspace_store = get_store()
        enriched = annotate_with_decisions(report, workspace_store, ctx["workspace_id"], analysis_id)
        if dashboard:
            from apps.api.report_preview import dashboard_preview
            preview = dashboard_preview(enriched)
            if generation is not None:
                try:
                    store.save_dashboard_preview(analysis_id, workspace_id=ctx["workspace_id"],
                                                 generation=generation, preview=json_safe(preview))
                except Exception:
                    logging.warning("Report dashboard cache write failed", exc_info=True)
            return _json(_attach_supplier_runtime(preview))
        enriched["supply_scenarios"] = workspace_store.list_supply_scenarios(
            workspace_id=ctx["workspace_id"], analysis_id=analysis_id
        )
        enriched["cost_decisions"] = workspace_store.list_cost_decisions(
            workspace_id=ctx["workspace_id"], analysis_id=analysis_id
        )
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json(_attach_supplier_runtime(enriched))


@offload_sync_handler
def reports_export(request: Request) -> Response:
    """Export one saved report, scoped to the authenticated workspace."""
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    file_format = str(request.path_params["file_format"] or "").lower()
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not report:
        return _json({"detail": "Report not found"}, 404)
    if file_format not in {"pdf", "csv", "xlsx", "plm-csv"}:
        return _json({"detail": "Choose one of the supported export formats: PDF, Excel, or CSV; PLM/ERP CSV is also available."}, 400)

    export_report = annotate_with_decisions(report, get_store(), ctx["workspace_id"], analysis_id)
    try:
        payload, media_type, extension = build_report_export(export_report, file_format)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    filename = f"{safe_download_stem(report)}.{extension}"
    admin_intelligence.record(ctx, "report_exported", metadata={"format": file_format, "analysis_id": analysis_id})
    return Response(
        payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def reports_revisions_get(request: Request) -> JSONResponse:
    """Return lightweight revision summaries for one BOM, without rebuilding reports."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.path_params["analysis_id"]
    try:
        base = await run_in_threadpool(
            _get_visible_report, analysis_id, workspace_id=ctx["workspace_id"]
        )
        if not base:
            return _json({"detail": "Report not found"}, 404)
        rows = await run_in_threadpool(
            lambda: get_store().list_reports(workspace_id=ctx["workspace_id"])
        )
        rows = customer_visible_analyses(rows, production=is_production_runtime())
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    bom_id = str(base.get("bom_id") or "")
    if not bom_id:
        return _json({
            "ok": True,
            "revisions": [{
                "id": base.get("id") or base.get("analysis_id"),
                "revision": base.get("revision") or "",
                "created_at": base.get("created_at"),
                "project_name": base.get("project_label") or base.get("project_name") or "",
                "bom_name": base.get("bom_name") or base.get("filename") or "",
                "health_score": base.get("health_score"),
                "health_status": base.get("health_status"),
                "total_parts": base.get("total_parts"),
                "has_hierarchy": bool((base.get("hierarchy") or {}).get("has_hierarchy")),
            }],
        })
    revisions = [
        {
            "id": row.get("id") or row.get("analysis_id"),
            "revision": row.get("revision") or "",
            "created_at": row.get("created_at"),
            "project_name": row.get("project_label") or row.get("project_name") or "",
            "bom_name": row.get("bom_name") or row.get("filename") or "",
            "health_score": row.get("health_score"),
            "health_status": row.get("health_status"),
            "total_parts": row.get("total_parts"),
            "has_hierarchy": bool(row.get("has_hierarchy")),
        }
        for row in rows
        if str(row.get("bom_id") or "") == bom_id
        and (row.get("id") or row.get("analysis_id"))
    ]
    return _json({"ok": True, "revisions": revisions})


async def reports_build_post(request: Request) -> Response:
    """Build a filtered stakeholder report from workspace-owned saved revisions."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "The report settings are invalid."}, 400)
    try:
        options = normalize_guided_report_options(body)
        source_id = str(body.get("source_analysis_id") or request.path_params["analysis_id"])
        report = await run_in_threadpool(
            _get_visible_report, source_id, workspace_id=ctx["workspace_id"]
        )
        if not report:
            return _json({"detail": "Report not found"}, 404)
        comparison = None
        if options["scope"] == "compare":
            comparison_id = str(body.get("comparison_analysis_id") or "").strip()
            if not comparison_id or comparison_id == source_id:
                return _json({"detail": "Select a different saved revision to compare."}, 400)
            comparison = await run_in_threadpool(
                _get_visible_report, comparison_id, workspace_id=ctx["workspace_id"]
            )
            if not comparison:
                return _json({"detail": "Comparison revision not found"}, 404)
            if not report.get("bom_id") or str(report.get("bom_id")) != str(comparison.get("bom_id") or ""):
                return _json({"detail": "Only revisions from the same BOM can be compared."}, 400)
        if options["scope"] == "rollup" and not bool((report.get("hierarchy") or {}).get("has_hierarchy")):
            return _json({"detail": "This BOM does not contain a multi-level assembly to roll up."}, 400)
        export_report = await run_in_threadpool(annotate_with_decisions, report, get_store(), ctx["workspace_id"], source_id)
        if comparison is not None:
            comparison = await run_in_threadpool(annotate_with_decisions, comparison, get_store(), ctx["workspace_id"], comparison_id)
        payload, media_type, extension, options = await run_in_threadpool(
            build_guided_report, export_report, body, comparison=comparison
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    filename = guided_report_filename(report, options, extension)
    await run_in_threadpool(admin_intelligence.record, ctx, "report_exported",
        metadata={"format": extension, "analysis_id": source_id})
    return Response(
        payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def report_presets_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        presets = await run_in_threadpool(
            lambda: get_store().list_report_presets(workspace_id=ctx["workspace_id"])
        )
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "presets": presets})


async def report_presets_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Preset data is invalid."}, 400)
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 80:
        return _json({"detail": "Preset name must be between 1 and 80 characters."}, 400)
    try:
        config = normalize_guided_report_options(body.get("config"))
        saved = await run_in_threadpool(
            lambda: get_store().save_report_preset(
                {"name": name, "config": config},
                workspace_id=ctx["workspace_id"],
            )
        )
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "preset": saved}, 201)


async def report_preset_delete(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    preset_id = request.path_params["preset_id"]
    try:
        deleted = await run_in_threadpool(
            lambda: get_store().delete_report_preset(
                preset_id, workspace_id=ctx["workspace_id"]
            )
        )
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if not deleted:
        return _json({"detail": "Report preset not found"}, 404)
    return _json({"ok": True, "deleted": preset_id})


async def monitoring_command_center_get(request: Request) -> JSONResponse:
    return await run_in_threadpool(_monitoring_command_center_get, request)


def _monitoring_command_center_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    wid = ctx["workspace_id"]
    try:
        rows = list_reports(workspace_id=wid)
        rows = customer_visible_analyses(rows, production=is_production_runtime())
        excluded = monitoring_store.unwatched_analysis_ids(wid)
        checked_at = monitoring_store.last_analysis_refreshes(wid)
        watchlist = [{
            "analysis_id": str(row.get("id") or row.get("analysis_id") or ""),
            "project_name": row.get("project_label") or row.get("project_name") or "Project",
            "bom_id": str(row.get("bom_id") or row.get("id") or row.get("analysis_id")),
            "bom_name": row.get("bom_name") or row.get("filename") or "BOM",
            "revision": row.get("revision"), "total_parts": row.get("total_parts") or 0,
            "is_current": row["is_current"],
            "watched": row["is_current"] and str(row.get("id") or row.get("analysis_id") or "") not in excluded,
            "last_checked_at": checked_at.get(str(row.get("id") or row.get("analysis_id") or "")),
        } for row in grouped_watch_analyses(rows)]
        visible = {row["analysis_id"] for row in watchlist if row["watched"]}
        authorized = {str(row.get("id") or row.get("analysis_id") or "") for row in rows} - excluded
        changes = [event for event in monitoring_store.workspace_signal_changes(wid, visible)
                   if event.get("analysis_id") in visible]
        active_alerts = {}
        linked_alert = None
        requested_alert = str(request.query_params.get("alert_id") or "").strip()
        requested_analysis = str(request.query_params.get("analysis_id") or "").strip()
        requested_part = str(request.query_params.get("part_number") or "").strip().casefold()
        for alert in monitoring_store.list_alerts(wid):
            if (requested_alert and str(alert.get("id") or "") == requested_alert
                    and str(alert.get("analysis_id") or "") in authorized
                    and (not requested_analysis or str(alert.get("analysis_id")) == requested_analysis)
                    and (not requested_part or str(alert.get("part_number") or "").casefold() == requested_part)):
                linked_alert = {key: alert.get(key) for key in
                                ("id", "analysis_id", "part_number", "alert_type", "alert_message", "supplier", "created_at")}
                if alert.get("active") is False or str(alert.get("status") or "active").lower() == "inactive":
                    linked_alert["id"] = None
            if alert.get("id") and alert.get("active") is not False and str(alert.get("status") or "active").lower() != "inactive":
                key = (str(alert.get("analysis_id") or ""), str(alert.get("part_number") or "").casefold(),
                       str(alert.get("alert_type") or ""))
                active_alerts[key] = str(alert["id"])
        alert_types = {"Stock Change": "Stock Drop", "Price Change": "Price Increase", "Lifecycle Change": "Lifecycle Change"}
        for event in changes:
            key = (str(event.get("analysis_id") or ""), str(event.get("part_number") or "").casefold(),
                   alert_types.get(str(event.get("alert_type")), ""))
            event["alert_id"] = active_alerts.get(key)
        return _json({
            "ok": True, "watchlist": watchlist, "changes": changes, "linked_alert": linked_alert,
            "preferences": monitoring_store.get_user_preferences(wid, ctx["user_id"], ctx["email"]),
            "scheduler": monitoring_scheduler.scheduler_readiness(),
            "slack": monitoring_store.get_workspace_slack_integration(wid),
            "email_delivery": monitoring_store.monitoring_email_readiness(),
        })
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)


async def monitoring_watch_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict) or not isinstance(body.get("watched"), bool):
        return _json({"detail": "watched must be true or false."}, 400)
    aid = request.path_params["analysis_id"]
    if not await run_in_threadpool(_get_visible_report, aid, workspace_id=ctx["workspace_id"]):
        return _json({"detail": "Report not found"}, 404)
    await run_in_threadpool(monitoring_store.set_analysis_watched, ctx["workspace_id"], aid, body["watched"])
    return _json({"ok": True, "watched": body["watched"]})


async def monitoring_daily_parts(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    aid = request.path_params["analysis_id"]
    wid = ctx["workspace_id"]
    report = await run_in_threadpool(_get_visible_report, aid, workspace_id=wid)
    if not report:
        return _json({"detail": "Report not found"}, 404)
    candidates = monitoring_scheduler.daily_candidates(report)
    if request.method == "PUT":
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"detail": "Invalid JSON"}, 400)
        from src.normalizer import normalize_part_number
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return _json({"detail": "enabled must be true or false."}, 400)
        part = normalize_part_number(str(body.get("part_number") or ""))
        if part not in candidates:
            return _json({"detail": "Only high-risk or obsolete parts in this report can be flagged."}, 400)
        await run_in_threadpool(monitoring_store.set_daily_part, wid, aid, part, body["enabled"])
    flags = await run_in_threadpool(monitoring_store.daily_parts, wid, aid)
    return _json({"parts": [{"part_number": key, "label": label, "daily": key in flags}
                            for key, label in sorted(candidates.items())]})


async def monitoring_live_preview(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    from src.normalizer import normalize_part_number
    aid = str(body.get("analysis_id") or "").strip()
    mpn = normalize_part_number(str(body.get("part_number") or ""))
    report = await run_in_threadpool(_get_visible_report, aid, workspace_id=ctx["workspace_id"])
    if not report or not mpn:
        return _json({"detail": "Report or part not found"}, 404)
    matches = [p for p in report.get("parts") or [] if isinstance(p, dict)
               and normalize_part_number(str(p.get("MPN") or p.get("mpn") or "")) == mpn]
    makers = {str(p.get("Manufacturer") or p.get("manufacturer") or p.get("bom_manufacturer") or "").strip()
              for p in matches} - {""}
    if not matches or len(makers) > 1:
        return _json({"detail": "Part identity is missing or ambiguous"}, 409)
    maker = next(iter(makers), "")
    raw_numbers = {str(p.get("MPN") or p.get("mpn") or "").strip() for p in matches}
    if len({number.casefold() for number in raw_numbers}) > 1:
        return _json({"detail": "Part identity is ambiguous"}, 409)
    raw_mpn = next(iter(raw_numbers))
    def preview():
        from integrations.supplier_capacity import workspace_scope
        from integrations.supplier_request_manager import supplier_live_preview, supplier_primary_query_only
        from integrations.supplier_aggregator import refresh_best_part_data
        from apps.api.manufacturer_identity import manufacturers_match
        with workspace_scope(ctx["workspace_id"]), supplier_live_preview(), supplier_primary_query_only():
            data = refresh_best_part_data(raw_mpn, manufacturer=maker, supplier_retry_limit=0, force_digikey=True)
        offers = []
        for row in data.get("all_supplier_results") or []:
            if (not isinstance(row, dict) or row.get("provider_status") != "AVAILABLE"
                or normalize_part_number(str(row.get("manufacturer_part_number") or "")) != mpn
                or not row.get("manufacturer") or not row.get("retrieved_at")
                or (maker and not manufacturers_match(maker, row["manufacturer"], mpn=mpn))):
                continue
            offers.append({key: row.get(key) for key in (
                "source", "manufacturer", "lifecycle_status", "stock_total", "unit_price",
                "unit_price_currency", "lead_time_weeks", "retrieved_at",
            )})
        return offers
    offers = await run_in_threadpool(preview)
    return JSONResponse({"part_number": mpn, "offers": offers}, headers={"Cache-Control": "no-store, private"})


@offload_sync_handler
def monitoring_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.query_params.get("analysis_id") or None
    try:
        payload = migration_tools.monitoring_payload(
            workspace_id=ctx["workspace_id"], analysis_id=analysis_id
        )
        payload["preferences"] = monitoring_store.get_user_preferences(
            ctx["workspace_id"], ctx["user_id"], ctx["email"]
        )
        payload["live_refresh"] = monitoring_scheduler.supplier_refresh_readiness()
        payload["scheduler"] = monitoring_scheduler.scheduler_readiness()
        return _json(payload)
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)


async def bom_parts_compare_post(request: Request) -> JSONResponse:
    """Run a signed, family-aware comparison for one original and up to three alternates."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not plan_limits.effective_plan(ctx).get("datasheet_comparison"):
        return _json({
            "code": "feature_unavailable",
            "detail": "Component qualification comparison is not included in this account's entitlements.",
        }, 402)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Comparison payload must be an object."}, 400)

    part_a = str(body.get("part_a") or "").strip()
    analysis_id = str(body.get("analysis_id") or "").strip()
    manufacturer_a = str(body.get("manufacturer_a") or "").strip()
    raw_candidates = body.get("candidates")
    if not part_a or len(part_a) > 160 or not analysis_id:
        return _json({"detail": "Select a saved BOM component before comparing alternates."}, 400)
    if not isinstance(raw_candidates, list) or not 1 <= len(raw_candidates) <= 3:
        return _json({"detail": "Select between one and three candidate MPNs."}, 400)

    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        report = None
    if not report:
        return _json({"detail": "Report not found"}, 404)
    saved_part = next(
        (
            row for row in report.get("parts") or []
            if isinstance(row, dict)
            and str(row.get("MPN") or row.get("mpn") or "").strip().casefold() == part_a.casefold()
        ),
        None,
    )
    if not saved_part:
        return _json({"detail": "The original component is not present in this saved BOM report."}, 400)

    def normalized_category(value: object) -> str:
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()

    original_category = normalized_category(
        saved_part.get("family_id") or saved_part.get("component_family_id")
        or saved_part.get("category_id")
    )
    candidates: list[dict[str, str]] = []
    excluded: list[dict[str, str]] = []
    seen = {part_a.casefold()}
    for raw in raw_candidates:
        if not isinstance(raw, dict):
            continue
        mpn = str(raw.get("mpn") or "").strip()
        manufacturer = str(raw.get("manufacturer") or "").strip()
        description = str(raw.get("description") or "").strip()[:500]
        category = str(raw.get("category") or "").strip()[:120]
        if not mpn or len(mpn) > 160:
            continue
        key = mpn.casefold()
        if key in seen:
            excluded.append({"mpn": mpn, "reason": "Duplicate or original MPN."})
            continue
        seen.add(key)
        board_or_kit = bool(re.search(
            r"(?:^|[-_./\s])(?:EVKIT|EV(?:M|B|K)?|EVAL(?:UATION)?|KIT)(?=$|[-_./\s]|\d)",
            mpn,
            flags=re.IGNORECASE,
        ))
        non_component_description = bool(re.search(
            r"evaluation(?:[-\s]+)(?:board|kit|module)|development(?:[-\s]+)(?:board|kit|platform)|demo board|\bassembly\b|\bmodule\b",
            description,
            flags=re.IGNORECASE,
        ))
        candidate_category = normalized_category(category)
        if board_or_kit or non_component_description:
            excluded.append({
                "mpn": mpn,
                "reason": "Evaluation kits, boards, assemblies, and modules are not component alternates.",
            })
            continue
        if original_category and candidate_category and original_category != candidate_category:
            excluded.append({
                "mpn": mpn,
                "reason": "Candidate metadata identifies a different component category.",
            })
            continue
        candidates.append({
            "mpn": mpn,
            "manufacturer": manufacturer,
            "description": description,
            "category": category,
        })
    if not candidates:
        return _json({
            "ok": True,
            "analysis_id": analysis_id,
            "part_a": part_a,
            "candidates": [],
            "excluded_candidates": excluded,
            "engineering_synthesis": "",
            "synthesis_source": "",
            "synthesis_notice": "",
        })

    try:
        result = await run_in_threadpool(
            migration_tools.bom_component_compare_payload,
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            part_a=part_a,
            manufacturer_a=manufacturer_a,
            candidates=candidates,
            user_context=ctx,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if not isinstance(result, dict) or not result.get("ok"):
        return _json(result if isinstance(result, dict) else {"detail": "Comparison could not be completed."}, 400)

    signed_candidates = []
    for item in result.get("candidates") or []:
        if not isinstance(item, dict):
            continue
        comparison = item.get("comparison")
        if isinstance(comparison, dict) and comparison.get("ok"):
            candidate = item.get("candidate") if isinstance(item.get("candidate"), dict) else {}
            candidate_mpn = str(candidate.get("mpn") or "").strip()
            if (
                not candidate_mpn
                or str(comparison.get("part_a") or "").strip().casefold() != part_a.casefold()
                or str(comparison.get("part_b") or "").strip().casefold() != candidate_mpn.casefold()
            ):
                return _json(
                    {
                        "code": "comparison_scope_mismatch",
                        "detail": (
                            "A candidate comparison returned a different part identity. "
                            "No comparison was saved; run the comparison again."
                        ),
                    },
                    409,
                )
            item = dict(item)
            # This endpoint already validated the selected BOM report and every
            # candidate identity. Bind the signed evidence to that authoritative
            # request scope instead of relying on a downstream helper's report
            # alias when constructing the token.
            scoped_comparison = dict(comparison)
            scoped_comparison.update(
                {
                    "analysis_id": analysis_id,
                    "part_a": part_a,
                    "part_b": candidate_mpn,
                }
            )
            signed_comparison = attach_snapshot_token(
                scoped_comparison,
                workspace_id=str(ctx.get("workspace_id") or ""),
                user_id=str(ctx.get("user_id") or "") or None,
            )
            if not str(signed_comparison.get("snapshot_token") or "").strip():
                return _json(
                    {
                        "code": "comparison_signing_unavailable",
                        "detail": (
                            "Cadivor could not sign this comparison for engineering review. "
                            "No decision can be recorded until the comparison service is available."
                        ),
                    },
                    503,
                )
            item["comparison"] = signed_comparison
        signed_candidates.append(item)
    result["candidates"] = signed_candidates
    result["excluded_candidates"] = [*excluded, *(result.get("excluded_candidates") or [])]
    await run_in_threadpool(admin_intelligence.record, ctx, "alternates_compared",
        metadata={"analysis_id": analysis_id})
    return _json(result)


async def compare_parts_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not plan_limits.effective_plan(ctx).get("datasheet_comparison"):
        return _json({
            "code": "feature_unavailable",
            "detail": "Datasheet comparison is not included in this account's entitlements.",
        }, 402)
    datasheet_uploads: dict[str, Any] = {}
    if "multipart/form-data" in str(request.headers.get("content-type") or "").lower():
        try:
            # part_a/b, analysis_id, manufacturer_a/b (+ optional extras)
            form = await request.form(max_files=2, max_fields=16)
        except Exception:  # noqa: BLE001
            return _json({"detail": "Invalid multipart comparison request."}, 400)
        body = {
            "part_a": form.get("part_a"),
            "part_b": form.get("part_b"),
            "analysis_id": form.get("analysis_id"),
            "manufacturer_a": form.get("manufacturer_a"),
            "manufacturer_b": form.get("manufacturer_b"),
        }
        for side, field_name in (("a", "datasheet_a"), ("b", "datasheet_b")):
            upload = form.get(field_name)
            if upload is None or not callable(getattr(upload, "read", None)):
                continue
            filename = str(getattr(upload, "filename", "") or "datasheet.pdf").strip()
            if not filename.casefold().endswith(".pdf"):
                return _json({"detail": f"Part {side.upper()} datasheet must be a PDF."}, 400)
            payload = await upload.read(MAX_DATASHEET_BYTES + 1)
            if len(payload) > MAX_DATASHEET_BYTES:
                return _json({"detail": "Each datasheet must be 8 MB or smaller."}, 413)
            if not payload.startswith(b"%PDF"):
                return _json({"detail": f"Part {side.upper()} upload is not a readable PDF file."}, 400)
            datasheet_uploads[side] = {"bytes": payload, "filename": filename}
    else:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Comparison payload must be an object."}, 400)
    try:
        result = await run_in_threadpool(
            migration_tools.compare_parts_payload,
            workspace_id=ctx["workspace_id"],
            part_a=str(body.get("part_a") or ""),
            part_b=str(body.get("part_b") or ""),
            analysis_id=body.get("analysis_id") or None,
            manufacturer_a=str(body.get("manufacturer_a") or "") or None,
            manufacturer_b=str(body.get("manufacturer_b") or "") or None,
            use_latest_if_missing=False,
            datasheet_uploads=datasheet_uploads or None,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if isinstance(result, dict) and result.get("ok"):
        result = attach_snapshot_token(
            result,
            workspace_id=str(ctx.get("workspace_id") or ""),
            user_id=str(ctx.get("user_id") or "") or None,
        )
    status = 200 if result.get("ok") else 400
    if status == 200:
        await run_in_threadpool(admin_intelligence.record, ctx, "alternates_compared",
            metadata={"analysis_id": str(body.get("analysis_id") or "")})
    return _json(result, status)


_DECISION_LABELS = {
    "hold_for_review": "Hold for review",
    "approve_alternate": "Approve alternate",
    "conditional_approval": "Conditional approval",
    "reject_alternate": "Reject alternate",
    "retain_current_part": "Retain current part",
    "defer_for_validation": "Defer pending validation",
    "accept_residual_risk": "Accept residual risk",
    "override_safe": "Override safe",
}

_DECISION_VALIDATION_CHECKS = {
    "manufacturer_datasheet_reviewed",
    "package_pinout_verified",
    "electrical_limits_verified",
    "thermal_environmental_limits_verified",
    "lifecycle_and_supply_reviewed",
    "prototype_validation_completed",
    "system_firmware_assembly_verified",
}
_DECISION_RISK_LEVELS = {"unknown", "low", "medium", "high"}


def _carried_avl_for_report(report: dict, workspace_id: str) -> list[dict]:
    from apps.api.carried_avl import carried_avl_records
    bom_id = str(report.get("bom_id") or "")
    if not bom_id or not (report.get("used_decision_ids") or report.get("applied_decision_ids")):
        return []
    store = get_store()
    if getattr(store, "backend", "") == "postgres":
        ancestors = set(store.report_ancestor_ids(
            workspace_id=workspace_id, bom_id=bom_id,
            parent_id=str(report.get("derived_from_analysis_id") or ""),
            production=is_production_runtime(),
        ))
        records = store.list_decision_records_for_analyses(workspace_id=workspace_id, analysis_ids=ancestors)
        return carried_avl_records(report, ancestors, records)
    ancestors: set[str] = set()
    cursor = report
    for _ in range(12):
        parent_id = str(cursor.get("derived_from_analysis_id") or "")
        if not parent_id or parent_id in ancestors:
            break
        parent = _get_visible_report_reference(parent_id, workspace_id=workspace_id)
        if not parent or str(parent.get("bom_id") or "") != bom_id:
            break
        ancestors.add(parent_id)
        cursor = parent
    records = []
    for ancestor in ancestors:
        records.extend(get_store().list_decision_records(workspace_id=workspace_id, analysis_id=ancestor))
    return carried_avl_records(report, ancestors, records)


@offload_sync_handler
def decision_records_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = (request.query_params.get("analysis_id") or "").strip()
    try:
        report = _get_visible_report_reference(analysis_id, workspace_id=ctx["workspace_id"]) if analysis_id else None
        if analysis_id and not report:
            return _json({"detail": "Report not found"}, 404)
        records = get_store().list_decision_records(
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id or None,
        )
        if (report and request.query_params.get("include_avl_backups") == "true"
                and (report.get("used_decision_ids") or report.get("applied_decision_ids"))):
            # Carrying approvals needs the installed parts of this revision.
            full_report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
            if full_report:
                records.extend(_carried_avl_for_report(full_report, ctx["workspace_id"]))
        if not analysis_id and is_production_runtime():
            visible_ids = {
                str(row.get("id") or row.get("analysis_id") or "")
                for row in customer_visible_analyses(
                    list_reports(workspace_id=ctx["workspace_id"]), production=True
                )
            }
            records = [
                record
                for record in records
                if not record.get("analysis_id")
                or str(record.get("analysis_id")) in visible_ids
            ]
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "records": records})


async def decision_records_export_get(request: Request) -> Response:
    """Export workspace decisions using an explicitly review-required layout."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    template = str(request.path_params.get("template") or "").strip().lower()
    if template not in decision_record_exports.TEMPLATES:
        return _json({"detail": "Choose the medical-device or aerospace draft template."}, 400)
    analysis_id = (request.query_params.get("analysis_id") or "").strip()
    bom_id = (request.query_params.get("bom_id") or "").strip()
    if analysis_id and bom_id:
        return _json({"detail": "Choose either a BOM revision or a BOM history scope."}, 400)
    try:
        if analysis_id and not _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"]):
            return _json({"detail": "Report not found"}, 404)
        if bom_id:
            visible_reports = await run_in_threadpool(
                lambda: customer_visible_analyses(
                    list_reports(workspace_id=ctx["workspace_id"]),
                    production=is_production_runtime(),
                )
            )
            revision_ids = {
                str(row.get("id") or row.get("analysis_id") or "").strip()
                for row in visible_reports
                if str(row.get("bom_id") or "").strip() == bom_id
            }
            revision_ids.discard("")
            if not revision_ids:
                return _json({"detail": "BOM not found"}, 404)
            records = await run_in_threadpool(
                get_store().list_decision_records,
                workspace_id=ctx["workspace_id"],
            )
            records = [
                row for row in records
                if str(row.get("analysis_id") or "").strip() in revision_ids
            ]
        else:
            records = await run_in_threadpool(
                get_store().list_decision_records,
                workspace_id=ctx["workspace_id"],
                analysis_id=analysis_id or None,
            )
        if not analysis_id and not bom_id and is_production_runtime():
            visible_ids = {
                str(row.get("id") or row.get("analysis_id") or "")
                for row in customer_visible_analyses(
                    list_reports(workspace_id=ctx["workspace_id"]), production=True
                )
            }
            records = [
                row for row in records
                if not row.get("analysis_id") or str(row.get("analysis_id")) in visible_ids
            ]
        payload = decision_record_exports.build_decision_record_export(records, template)
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    await run_in_threadpool(admin_intelligence.record, ctx, "report_exported",
        metadata={"format": "csv", "template": template})
    return Response(
        payload,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="cadivor-{template}-decision-draft.csv"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def decision_record_share_post(request: Request) -> JSONResponse:
    """Create a short-lived, read-only link for one workspace decision record."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    decision_id = str(body.get("decision_record_id") or "").strip()
    if not decision_id or len(decision_id) > 100:
        return _json({"detail": "Decision record id is required."}, 400)
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(days=7)
    try:
        await run_in_threadpool(
            get_store().create_decision_record_share,
            workspace_id=ctx["workspace_id"],
            decision_record_id=decision_id,
            token_hash=token_hash,
            created_by=ctx["user_id"],
            expires_at=expires_at.isoformat(),
        )
    except WorkspaceAccessError:
        return _json({"detail": "Decision record not found."}, 404)
    except Exception:  # noqa: BLE001
        logging.exception("decision_record_share_create_failed")
        return _json({"detail": "Could not create a decision share link."}, 503)
    return JSONResponse(
        {"ok": True, "token": token, "expires_at": expires_at.isoformat()},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def decision_record_share_get(request: Request) -> JSONResponse:
    """Resolve a bearer link into a safe read-only projection of one decision."""
    token = str(request.path_params.get("token") or "").strip()
    if len(token) < 40 or len(token) > 128:
        return _json({"detail": "This decision share link is invalid or expired."}, 404)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        shared = await run_in_threadpool(
            get_store().get_decision_record_share, token_hash
        )
    except Exception:  # noqa: BLE001
        logging.exception("decision_record_share_resolve_failed")
        return _json({"detail": "Shared decision unavailable."}, 503)
    if not isinstance(shared, dict) or not isinstance(shared.get("record"), dict):
        return _json({"detail": "This decision share link is invalid or expired."}, 404)
    record = shared["record"]
    allowed = (
        "created_at", "project_name", "bom_name", "revision", "part_a",
        "part_b", "decision_candidate_scope", "decision_candidate_mpns",
        "manufacturer_a", "manufacturer_b", "decision",
        "decision_label", "reviewer", "rationale", "validation_checks",
        "follow_up_action", "follow_up_owner", "follow_up_due_date",
        "residual_risk", "verified_primary_evidence",
        "qualification_note",
    )
    projection = {key: record[key] for key in allowed if key in record}
    snapshot = record.get("comparison_snapshot")
    if isinstance(snapshot, dict):
        # Share only the small evidence summary that helps explain the decision.
        # The saved comparison payload can contain wider workspace context.
        safe_snapshot_keys = {
            "finding", "engineering_evidence_status", "source_a", "source_b",
            "comparison_status", "qualification_status",
        }
        safe_snapshot = {
            key: snapshot[key]
            for key in safe_snapshot_keys
            if isinstance(snapshot.get(key), (str, int, float, bool))
        }
        candidate_brands = snapshot.get("multi_candidate_manufacturers")
        if isinstance(candidate_brands, dict):
            safe_brands = {
                str(mpn): str(brand)
                for mpn, brand in candidate_brands.items()
                if str(mpn).strip() and str(brand).strip()
            }
            if safe_brands:
                safe_snapshot["multi_candidate_manufacturers"] = safe_brands
        if safe_snapshot:
            projection["comparison_snapshot"] = safe_snapshot
    return JSONResponse(
        {"ok": True, "record": projection, "expires_at": shared.get("expires_at")},
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
        },
    )


async def decision_record_approver_post(request: Request) -> JSONResponse:
    """Email a bearer link that can review exactly one decision record."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if _throttled(
        request,
        "decision-approver-invite",
        limit=10,
        window=3600,
        identity=str(ctx.get("user_id") or ""),
    ):
        return _json({"detail": "Too many approval invitations were sent. Try again later."}, 429)
    try:
        team_service.require_admin(ctx)
    except TeamError as exc:
        return _team_error(exc)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    decision_id = str(body.get("decision_record_id") or "").strip()
    try:
        recipient = team_service.normalize_email(str(body.get("email") or ""))
    except TeamError as exc:
        return _team_error(exc)
    if not decision_id or len(decision_id) > 100:
        return _json({"detail": "Decision record id is required."}, 400)
    if not invitation_email.delivery_ready():
        return _json({"detail": "Transactional email is not configured."}, 503)
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(days=7)
    store = get_store()
    try:
        await run_in_threadpool(
            store.create_decision_record_approver,
            workspace_id=ctx["workspace_id"],
            decision_record_id=decision_id,
            token_hash=token_hash,
            created_by=ctx["user_id"],
            email=recipient,
            expires_at=expires_at.isoformat(),
        )
        records = await run_in_threadpool(
            store.list_decision_records,
            workspace_id=ctx["workspace_id"],
        )
        record = next((row for row in records if str(row.get("id") or row.get("decision_id") or "") == decision_id), None)
        if not record:
            raise WorkspaceAccessError("Decision record was not found.")
        summary = " → ".join(
            value for value in (
                str(record.get("part_a") or "").strip(),
                str(record.get("part_b") or "").strip(),
            ) if value
        ) or "Engineering decision"
        if record.get("decision_label"):
            summary = f"{summary} · {str(record['decision_label'])[:80]}"
        approval_url = f"{_web_origin(request)}/decision-approval/{token}"
        await run_in_threadpool(
            invitation_email.send_decision_approver_invitation,
            to_email=recipient,
            inviter_name=str(ctx.get("email") or "A Cadivor teammate"),
            decision_summary=summary,
            approval_url=approval_url,
            expires_in_days=7,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Decision record was not found."}, 404)
    except Exception:  # noqa: BLE001
        try:
            await run_in_threadpool(store.revoke_decision_record_approver, token_hash)
        except Exception:  # noqa: BLE001
            pass
        logging.exception("decision_record_approver_invitation_failed")
        return _json({"detail": "Could not send the decision approval invitation."}, 503)
    return _json({"ok": True, "sent": True, "expires_at": expires_at.isoformat()}, 201)


async def decision_record_approver_get(request: Request) -> JSONResponse:
    token = str(request.path_params.get("token") or "").strip()
    if len(token) < 40 or len(token) > 128:
        return _json({"detail": "This approval link is invalid or expired."}, 404)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        invite = await run_in_threadpool(get_store().get_decision_record_approver, token_hash)
    except Exception:  # noqa: BLE001
        logging.exception("decision_record_approver_resolve_failed")
        return _json({"detail": "This approval link is temporarily unavailable."}, 503)
    if not isinstance(invite, dict) or not isinstance(invite.get("record"), dict):
        return _json({"detail": "This approval link is invalid or expired."}, 404)
    record = invite["record"]
    allowed = (
        "created_at", "project_name", "bom_name", "revision", "part_a",
        "part_b", "decision_candidate_scope", "decision_candidate_mpns",
        "manufacturer_a", "manufacturer_b", "decision",
        "decision_label", "reviewer", "rationale", "validation_checks",
        "follow_up_action", "follow_up_owner", "follow_up_due_date",
        "residual_risk", "verified_primary_evidence", "qualification_note",
    )
    projection = {key: record[key] for key in allowed if key in record}
    snapshot = record.get("comparison_snapshot")
    candidate_brands = (
        snapshot.get("multi_candidate_manufacturers")
        if isinstance(snapshot, dict) and isinstance(snapshot.get("multi_candidate_manufacturers"), dict)
        else {}
    )
    safe_brands = {
        str(mpn): str(brand)
        for mpn, brand in candidate_brands.items()
        if str(mpn).strip() and str(brand).strip()
    }
    if safe_brands:
        projection["comparison_snapshot"] = {
            "multi_candidate_manufacturers": safe_brands,
        }
    return JSONResponse(
        {
            "ok": True,
            "record": projection,
            "status": invite.get("status"),
            "response_rationale": invite.get("response_rationale"),
            "expires_at": invite.get("expires_at"),
        },
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow, noarchive"},
    )


async def decision_record_approver_respond(request: Request) -> JSONResponse:
    token = str(request.path_params.get("token") or "").strip()
    if len(token) < 40 or len(token) > 128:
        return _json({"detail": "This approval link is invalid or expired."}, 404)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    decision = str((body or {}).get("decision") or "").strip().lower()
    rationale = " ".join(str((body or {}).get("rationale") or "").split())
    if decision not in {"approved", "rejected"}:
        return _json({"detail": "Choose approve or reject."}, 400)
    if len(rationale) > 3000:
        return _json({"detail": "Rationale must be 3,000 characters or fewer."}, 400)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        saved = await run_in_threadpool(
            get_store().respond_to_decision_record_approver,
            token_hash,
            decision=decision,
            rationale=rationale,
        )
    except Exception:  # noqa: BLE001
        logging.exception("decision_record_approver_response_failed")
        return _json({"detail": "Could not save the approval response."}, 503)
    if not saved:
        return _json({"detail": "This link is expired, revoked, or already answered."}, 409)
    return _json({"ok": True, "status": decision})


async def decision_records_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    datasheet_uploads: dict[str, Any] = {}
    if "multipart/form-data" in str(request.headers.get("content-type") or "").lower():
        try:
            form = await request.form(max_files=2, max_fields=40)
            body = {key: form.get(key) for key in (
                "analysis_id", "part_a", "part_b", "manufacturer_a", "manufacturer_b",
                "decision", "reviewer", "rationale",
                "validation_checks", "follow_up_action", "follow_up_owner",
                "follow_up_due_date", "residual_risk", "comparison_snapshot",
                "decision_candidate_scope", "verification_evidence", "qualification_workflow",
            )}
            raw_checks = body.get("validation_checks")
            body["validation_checks"] = json.loads(raw_checks) if raw_checks else []
            raw_snapshot = body.get("comparison_snapshot")
            if isinstance(raw_snapshot, str) and raw_snapshot.strip():
                body["comparison_snapshot"] = json.loads(raw_snapshot)
            elif not raw_snapshot:
                body["comparison_snapshot"] = None
        except Exception:  # noqa: BLE001
            return _json({"detail": "Invalid multipart decision request."}, 400)
        for side, field_name in (("a", "datasheet_a"), ("b", "datasheet_b")):
            upload = form.get(field_name)
            if upload is None or not callable(getattr(upload, "read", None)):
                continue
            filename = str(getattr(upload, "filename", "") or "datasheet.pdf").strip()
            if not filename.casefold().endswith(".pdf"):
                return _json({"detail": f"Part {side.upper()} datasheet must be a PDF."}, 400)
            payload = await upload.read(MAX_DATASHEET_BYTES + 1)
            if len(payload) > MAX_DATASHEET_BYTES:
                return _json({"detail": "Each datasheet must be 8 MB or smaller."}, 413)
            if not payload.startswith(b"%PDF"):
                return _json({"detail": f"Part {side.upper()} upload is not a readable PDF file."}, 400)
            datasheet_uploads[side] = {"bytes": payload, "filename": filename}
    else:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Decision payload must be an object."}, 400)

    part_a = str(body.get("part_a") or "").strip()
    part_b = str(body.get("part_b") or "").strip()
    snapshot_in_early = body.get("comparison_snapshot")
    manufacturer_a = str(
        body.get("manufacturer_a")
        or (
            (snapshot_in_early or {}).get("manufacturer_a")
            if isinstance(snapshot_in_early, dict)
            else ""
        )
        or ""
    ).strip()
    manufacturer_b = str(
        body.get("manufacturer_b")
        or (
            (snapshot_in_early or {}).get("manufacturer_b")
            if isinstance(snapshot_in_early, dict)
            else ""
        )
        or ""
    ).strip()
    decision = str(body.get("decision") or "").strip()
    reviewer = str(body.get("reviewer") or "").strip()
    rationale = str(body.get("rationale") or "").strip()
    verification_evidence = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(body.get("verification_evidence") or "")).strip()
    validation_checks = body.get("validation_checks") or []
    if not isinstance(validation_checks, list) or any(
        not isinstance(item, str) or item not in _DECISION_VALIDATION_CHECKS
        for item in validation_checks
    ):
        return _json({"detail": "Choose valid engineering validation items."}, 400)
    validation_checks = list(dict.fromkeys(validation_checks))
    follow_up_action = str(body.get("follow_up_action") or "").strip()
    follow_up_owner = str(body.get("follow_up_owner") or "").strip()
    follow_up_due_date = str(body.get("follow_up_due_date") or "").strip()
    residual_risk = str(body.get("residual_risk") or "unknown").strip().lower()
    requested_analysis_id = str(body.get("analysis_id") or "").strip() or None
    single_part_decisions = {
        "hold_for_review",
        "retain_current_part",
        "accept_residual_risk",
        "override_safe",
    }
    is_single_part_decision = (
        decision in single_part_decisions
        and bool(part_a)
        and part_a.casefold() == part_b.casefold()
    )
    if not part_a or not part_b or (part_a.casefold() == part_b.casefold() and not is_single_part_decision):
        return _json({"detail": "Compare two different parts before recording a decision."}, 400)
    if len(part_a) > 160 or len(part_b) > 160:
        return _json({"detail": "Manufacturer part numbers must be 160 characters or fewer."}, 400)
    if decision not in _DECISION_LABELS:
        return _json({"detail": "Choose a supported engineering decision."}, 400)
    if not reviewer or len(reviewer) > 120:
        return _json({"detail": "Enter a reviewer name (up to 120 characters)."}, 400)
    if not rationale or len(rationale) > 3000:
        return _json({"detail": "Enter a rationale (up to 3,000 characters)."}, 400)
    if len(verification_evidence) > 2000:
        return _json({"detail": "Verification evidence must be 2,000 characters or fewer."}, 400)
    if residual_risk not in _DECISION_RISK_LEVELS:
        return _json({"detail": "Choose a valid residual-risk level."}, 400)
    if len(follow_up_action) > 1000 or len(follow_up_owner) > 120:
        return _json({"detail": "Follow-up details exceed the allowed length."}, 400)
    if follow_up_due_date:
        try:
            from datetime import date

            date.fromisoformat(follow_up_due_date)
        except ValueError:
            return _json({"detail": "Follow-up due date must use YYYY-MM-DD."}, 400)
    if decision in {"conditional_approval", "defer_for_validation"} and not follow_up_action:
        return _json({"detail": "Add the follow-up action for a conditional or deferred decision."}, 400)
    if decision == "accept_residual_risk" and residual_risk == "unknown":
        return _json({"detail": "Choose a residual-risk level before recording risk acceptance."}, 400)
    required_approval_checks = {
        "manufacturer_datasheet_reviewed",
        "package_pinout_verified",
        "electrical_limits_verified",
    }
    qualification_workflow = str(body.get("qualification_workflow") or "").strip()
    if qualification_workflow not in {"", "component-qualification-v1"}:
        return _json({"detail": "Unsupported engineering qualification workflow."}, 400)
    if decision == "approve_alternate" and qualification_workflow == "component-qualification-v1":
        required_approval_checks.add("system_firmware_assembly_verified")
        if not verification_evidence:
            return _json({"detail": "Add a verification evidence reference before approving an alternate."}, 400)
    if decision == "approve_alternate" and not required_approval_checks.issubset(set(validation_checks)):
        return _json(
            {
                "detail": (
                    "Before approving an alternate, record that its manufacturer datasheet, "
                    "electrical limits, package/pinout, and system/firmware/assembly compatibility were reviewed."
                )
            },
            400,
        )

    try:
        visible_report = _get_visible_report(
            requested_analysis_id, workspace_id=ctx["workspace_id"]
        ) if requested_analysis_id else None
        if requested_analysis_id and not visible_report:
            return _json({"detail": "Report not found"}, 404)
        if is_single_part_decision:
            if not requested_analysis_id or not visible_report:
                return _json({"detail": "A saved BOM report is required for a single-part decision."}, 400)
            saved_part = next(
                (
                    row for row in visible_report.get("parts") or []
                    if isinstance(row, dict)
                    and str(row.get("MPN") or row.get("mpn") or "").strip().casefold() == part_a.casefold()
                ),
                None,
            )
            if not saved_part:
                return _json({"detail": "The component is not present in this saved BOM report."}, 400)
            snapshot = {
                "mode": "single_part_decision",
                "analysis_id": requested_analysis_id,
                "part_a": part_a,
                "part_b": part_a,
                "decision_scope": "current_component_only",
                "risk_level": saved_part.get("Risk Level") or saved_part.get("risk_level"),
                "risk_score": saved_part.get("Risk Score") if saved_part.get("Risk Score") is not None else saved_part.get("risk_score"),
                "risk_reasons": saved_part.get("Risk Reasons") or saved_part.get("risk_reasons") or [],
                "lifecycle": saved_part.get("Lifecycle") or saved_part.get("lifecycle"),
                "evidence": saved_part.get("evidence") or {},
                "saved_component": {
                    key: saved_part.get(key)
                    for key in (
                        "MPN", "mpn", "Manufacturer", "BOM Manufacturer", "Risk Level",
                        "Risk Score", "Risk Reasons", "Lifecycle", "Total Market Stock",
                        "Unit Price", "Lead Time Weeks", "Supplier Coverage",
                        "Stock Evidence", "Supplier Offers", "Lifecycle Evidence",
                    )
                    if saved_part.get(key) is not None
                },
                "note": "This is a human disposition of the saved evidence snapshot. It does not qualify an alternate, update the BOM, or recalculate the report score.",
            }
            record = get_store().create_decision_record(
                {
                    "analysis_id": requested_analysis_id,
                    "project_name": split_project_and_bom(visible_report)[0] or None,
                    "bom_name": visible_report.get("bom_name") or visible_report.get("filename"),
                    "revision": visible_report.get("revision"),
                    "part_a": part_a,
                    "part_b": part_a,
                    "decision_candidate_scope": "primary",
                    "decision_candidate_mpns": [],
                    "manufacturer_a": manufacturer_a or saved_part.get("Manufacturer") or saved_part.get("manufacturer") or None,
                    "manufacturer_b": manufacturer_a or saved_part.get("Manufacturer") or saved_part.get("manufacturer") or None,
                    "decision": decision,
                    "decision_label": _DECISION_LABELS[decision],
                    "reviewer": reviewer,
                    "rationale": rationale,
                        "validation_checks": validation_checks,
                    "verification_evidence": verification_evidence,
                    "engineering_verification": {
                        "checks": validation_checks,
                        "evidence": verification_evidence,
                        "recorded_at": datetime.now(timezone.utc).isoformat(),
                    },
                    "follow_up_action": follow_up_action,
                    "follow_up_owner": follow_up_owner,
                    "follow_up_due_date": follow_up_due_date or None,
                    "residual_risk": residual_risk,
                    "verified_primary_evidence": False,
                    "qualification_status": "not-qualified-by-cadivor",
                    "qualification_note": "This record captures a disposition of the saved component evidence. It does not qualify a replacement, update the BOM, or recalculate the report score.",
                    "comparison_snapshot": snapshot,
                    "created_by": ctx.get("user_id"),
                    "created_by_email": ctx.get("email"),
                },
                workspace_id=ctx["workspace_id"],
            )
            return _json({"ok": True, "record": record}, 201)
        # Reuse an on-screen comparison only when its server-issued snapshot
        # token still binds this workspace/user, analysis, part pair, and
        # evidence contents. Invalid/mismatched tokens force a recompute.
        snapshot_in = body.get("comparison_snapshot")
        if isinstance(snapshot_in, str) and snapshot_in.strip():
            try:
                snapshot_in = json.loads(snapshot_in)
            except Exception:  # noqa: BLE001
                snapshot_in = None
        # Multi-candidate assemblies must verify every candidate token, then the
        # server rebuilds aggregate matrix/source/identity fields from those
        # verified pairwise payloads only (never trust client aggregates).
        # Stale/invalid multi tokens fail closed with a refresh-required error —
        # never silently recompute and persist only the primary candidate.
        multi_candidate_snapshots = (
            snapshot_in.get("candidate_snapshots")
            if isinstance(snapshot_in, dict)
            else None
        )
        is_multi_candidate_submission = (
            isinstance(multi_candidate_snapshots, list)
            and len(multi_candidate_snapshots) >= 2
        )
        trusted_snapshot = None
        if (
            isinstance(snapshot_in, dict)
            and snapshot_in.get("ok") is not False
            and not datasheet_uploads
        ):
            trusted_snapshot = materialize_snapshot_for_reuse(
                snapshot_in,
                workspace_id=str(ctx.get("workspace_id") or ""),
                user_id=str(ctx.get("user_id") or "") or None,
                analysis_id=requested_analysis_id,
                part_a=part_a,
                part_b=part_b,
            )
        if trusted_snapshot is not None:
            comparison = trusted_snapshot
            comparison.setdefault("ok", True)
            comparison["part_a"] = part_a
            comparison["part_b"] = part_b
            comparison["analysis_id"] = requested_analysis_id
            comparison["snapshot_reused"] = True
        elif is_multi_candidate_submission:
            return _json(
                {
                    "ok": False,
                    "code": "comparison_refresh_required",
                    "detail": (
                        "Multi-candidate comparison evidence does not match this BOM scope or its signed snapshot. "
                        "Re-compare every candidate under the selected Project / BOM, "
                        "then record the decision again. Cadivor will not silently save "
                        "only the primary candidate."
                    ),
                },
                409,
            )
        else:
            comparison = await run_in_threadpool(
                migration_tools.compare_parts_payload,
                workspace_id=ctx["workspace_id"],
                part_a=part_a,
                part_b=part_b,
                analysis_id=requested_analysis_id,
                manufacturer_a=manufacturer_a or None,
                manufacturer_b=manufacturer_b or None,
                use_latest_if_missing=False,
                datasheet_uploads=datasheet_uploads or None,
            )
            if isinstance(comparison, dict):
                comparison["snapshot_reused"] = False
        if not comparison.get("ok"):
            return _json({"detail": comparison.get("detail") or "Comparison unavailable."}, 400)
        decision_candidate_scope = "primary"
        decision_candidate_mpns = [part_b]
        if str(body.get("decision_candidate_scope") or "").strip().lower() == "all_selected":
            verified_candidates = comparison.get("candidate_snapshots")
            if isinstance(verified_candidates, list) and len(verified_candidates) > 1:
                seen_candidate_mpns: set[str] = set()
                selected_mpns: list[str] = []
                for candidate in verified_candidates:
                    if not isinstance(candidate, dict):
                        continue
                    candidate_mpn = str(candidate.get("part_b") or candidate.get("mpn") or "").strip()
                    key = candidate_mpn.casefold()
                    if candidate_mpn and key not in seen_candidate_mpns:
                        seen_candidate_mpns.add(key)
                        selected_mpns.append(candidate_mpn)
                if len(selected_mpns) > 1 and selected_mpns[0].casefold() == part_b.casefold():
                    decision_candidate_scope = "all_selected"
                    decision_candidate_mpns = selected_mpns
        analysis_id = str(comparison.get("analysis_id") or "").strip() or None
        report = (
            _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
            if analysis_id
            else None
        )
        # Preserve requested identities even when snapshot reuse omitted them.
        if isinstance(comparison, dict):
            if manufacturer_a and not comparison.get("manufacturer_a"):
                comparison["manufacturer_a"] = manufacturer_a
            if manufacturer_b and not comparison.get("manufacturer_b"):
                comparison["manufacturer_b"] = manufacturer_b
        snapshot = {
            key: comparison.get(key)
            for key in (
                "mode",
                "finding",
                "engineering_evidence_summary",
                "engineering_evidence_status",
                "counts",
                "family",
                "family_mismatch",
                "rows",
                "part_cards",
                "source_a",
                "source_b",
                "evidence_sources",
                "datasheet_identity",
                "supplier_evidence",
                "engineering_synthesis",
                "synthesis_source",
                "package_dimension_evidence",
                "review_warnings",
                "gap",
                "manufacturer_a",
                "manufacturer_b",
                "multi_candidate_mpns",
                "multi_candidate_manufacturers",
                "multi_matrix",
                "multi_source_records",
                "candidate_snapshots",
                "snapshot_aggregate_rebuilt",
            )
        }
        # Never trust client-supplied verified_primary_evidence — derive it
        # only from the server-verified comparison payload above.
        verified_primary = server_verified_primary_evidence(
            comparison,
            validation_checks=validation_checks,
            required_approval_checks=required_approval_checks,
        )
        record = get_store().create_decision_record(
            {
                "analysis_id": analysis_id,
                "project_name": split_project_and_bom(report or {})[0] or None,
                "bom_name": (report or {}).get("bom_name") or (report or {}).get("filename"),
                "revision": (report or {}).get("revision"),
                "part_a": part_a,
                "part_b": part_b,
                "decision_candidate_scope": decision_candidate_scope,
                "decision_candidate_mpns": decision_candidate_mpns,
                "manufacturer_a": manufacturer_a or comparison.get("manufacturer_a") or None,
                "manufacturer_b": manufacturer_b or comparison.get("manufacturer_b") or None,
                "decision": decision,
                "decision_label": _DECISION_LABELS[decision],
                "reviewer": reviewer,
                "rationale": rationale,
                "validation_checks": validation_checks,
                "verification_evidence": verification_evidence,
                "engineering_verification": {
                    "checks": validation_checks,
                    "evidence": verification_evidence,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                },
                "follow_up_action": follow_up_action,
                "follow_up_owner": follow_up_owner,
                "follow_up_due_date": follow_up_due_date or None,
                "residual_risk": residual_risk,
                "verified_primary_evidence": verified_primary,
                "qualification_status": "not-qualified-by-cadivor",
                "qualification_note": (
                    "This record captures your decision, engineer-submitted verification, and the signed comparison. "
                    "The source revision remains unchanged; create a new BOM revision to apply the selected alternate."
                ),
                "comparison_snapshot": snapshot,
                "created_by": ctx.get("user_id"),
                "created_by_email": ctx.get("email"),
            },
            workspace_id=ctx["workspace_id"],
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "record": record}, 201)


async def datasheet_qa_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not plan_limits.effective_plan(ctx).get("datasheet_comparison"):
        return _json({
            "code": "feature_unavailable",
            "detail": "Datasheet tools are not included in this account's entitlements.",
        }, 402)
    form = await request.form()
    upload = form.get("file")
    question = str(form.get("question") or "").strip()
    if upload is None:
        return _json({"detail": "Missing datasheet file"}, 400)
    if not question:
        return _json({"detail": "Missing question"}, 400)
    filename = getattr(upload, "filename", None) or "datasheet.pdf"
    payload = await upload.read()
    if not payload:
        return _json({"detail": "Empty file"}, 400)
    try:
        result = migration_tools.datasheet_qa_payload(
            filename=filename,
            payload=payload,
            question=question,
            requested_mpn=str(form.get("mpn") or form.get("requested_mpn") or "").strip(),
            manufacturer=str(form.get("manufacturer") or "").strip(),
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"detail": str(exc)}, 400)
    status = 200 if result.get("ok") else 400
    return _json(result, status)


@offload_sync_handler
def procurement_workspace_get(request: Request) -> JSONResponse:
    """Return the selector and one visible projection after a single authorization."""
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    requested = (request.query_params.get("analysis_id") or "").strip()
    if len(requested) > 256:
        return _json({"detail": "Invalid analysis identifier"}, 400)
    wid = ctx["workspace_id"]
    summary_view = request.query_params.get("view") == "summary"
    summary = None
    try:
        store = get_store()
        postgres = getattr(store, "backend", "") == "postgres"
        # Reuse the connection for the selector and projection. A cold projection
        # can also write its version-checked cache entry in autocommit mode.
        with (store.read_session() if postgres else nullcontext()):
            if summary_view and postgres:
                from apps.api.procurement_projection import procurement_summary_context
                context = procurement_summary_context(store, wid, requested, production=is_production_runtime())
                response = _json({"ok": True, **context})
                response.headers["Cache-Control"] = "private, no-store"
                return response
            if postgres:
                reports = store.list_procurement_analyses(workspace_id=wid, production=is_production_runtime())
            else:
                reports = [{key: row.get(key) for key in ("id", "project_name", "bom_name", "filename", "revision")}
                           for row in list_reports(workspace_id=wid)]
            visible_ids = [str(row.get("id") or "").strip() for row in reports if row.get("id")]
            requested_available = not requested or requested in visible_ids
            selected = requested if requested and requested_available else next(iter(visible_ids), "")
            procurement = None
            quotes = store.list_procurement_quotes(workspace_id=wid, analysis_id=selected) if selected else []
            records = store.list_decision_records(workspace_id=wid, analysis_id=selected) if selected else []
            if selected:
                reference = _get_visible_report_reference(selected, workspace_id=wid)
                if reference and (reference.get("used_decision_ids") or reference.get("applied_decision_ids")):
                    report = _get_visible_report(selected, workspace_id=wid)
                    if report:
                        records.extend(_carried_avl_for_report(report, wid))
            if summary_view and selected:
                if quotes or records or not postgres:
                    summary = {"requires_full": True}
                else:
                    from apps.api.procurement_projection import get_procurement_summary
                    summary = get_procurement_summary(store, wid, selected)
            elif selected:
                procurement = migration_tools.procurement_payload(
                    workspace_id=wid, analysis_id=selected, workspace_view=True
                )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if summary_view:
        response = _json({"ok": True, "reports": reports, "analysis_id": selected,
                          "requested_analysis_available": requested_available, "summary": summary})
        response.headers["Cache-Control"] = "private, no-store"
        return response
    response = _json({"ok": True, "reports": reports, "analysis_id": selected,
                      "requested_analysis_available": requested_available, "procurement": procurement,
                      "quotes": quotes, "records": records})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@offload_sync_handler
def procurement_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.query_params.get("analysis_id") or None
    try:
        return _json(
            migration_tools.procurement_payload(
                workspace_id=ctx["workspace_id"], analysis_id=analysis_id
            )
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)


def _quote_report_part(report: dict[str, Any], mpn: str, manufacturer: str) -> dict[str, Any] | None:
    """Resolve a requested BOM part without allowing client identity substitution."""
    candidates = []
    for raw in report.get("parts") or []:
        if not isinstance(raw, dict):
            continue
        row_mpn = str(
            raw.get("MPN") or raw.get("mpn") or raw.get("Part Number") or raw.get("part_number") or ""
        ).strip()
        if row_mpn.casefold() == mpn.casefold():
            candidates.append(raw)
    if not candidates:
        return None
    makers = {
        str(row.get("Manufacturer") or row.get("manufacturer") or "").strip().casefold()
        for row in candidates
    }
    makers.discard("")
    if manufacturer:
        return next(
            (
                row
                for row in candidates
                if str(row.get("Manufacturer") or row.get("manufacturer") or "").strip().casefold()
                == manufacturer.casefold()
            ),
            None,
        )
    if len(makers) > 1:
        raise ValueError("This MPN belongs to multiple manufacturers in the saved BOM; select the manufacturer.")
    return candidates[0]


def _quote_number(value: Any, label: str, *, positive: bool = True, integer: bool = False) -> float | int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number.") from exc
    if not math.isfinite(number) or (number <= 0 if positive else number < 0):
        raise ValueError(f"{label} must be greater than zero." if positive else f"{label} must be zero or greater.")
    if integer and not number.is_integer():
        raise ValueError(f"{label} must be a whole number.")
    return int(number) if integer else number


def _normalized_price_breaks(
    body: dict[str, Any], *, allow_zero_price: bool = False
) -> list[dict[str, Any]]:
    raw_breaks = body.get("price_breaks")
    if raw_breaks is None:
        unit_price = body.get("unit_price")
        break_quantity = body.get("price_break_quantity")
        if unit_price in (None, "") and break_quantity in (None, ""):
            return []
        raw_breaks = [{"quantity": break_quantity or 1, "unit_price": unit_price}]
    if not isinstance(raw_breaks, list) or len(raw_breaks) > 20:
        raise ValueError("Enter no more than 20 price breaks.")
    result: list[dict[str, Any]] = []
    seen_quantities: set[int] = set()
    for index, raw in enumerate(raw_breaks, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Price break {index} is invalid.")
        quantity = _quote_number(raw.get("quantity"), f"Price break {index} quantity", integer=True)
        price = _quote_number(
            raw.get("unit_price"),
            f"Price break {index} unit price",
            positive=not allow_zero_price,
        )
        if quantity is None or price is None:
            raise ValueError(f"Enter both quantity and unit price for price break {index}.")
        if quantity in seen_quantities:
            raise ValueError("Price break quantities must be unique.")
        seen_quantities.add(quantity)
        result.append({"quantity": quantity, "unit_price": price})
    return sorted(result, key=lambda row: row["quantity"])


def _valid_quote_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    if len(url) > 2048:
        raise ValueError("Source URL must be 2,048 characters or fewer.")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Source URL must start with http:// or https://.")
    return url


@offload_sync_handler
def procurement_quotes_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request, skip_entitlements=True, workspace_read_only=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = (request.query_params.get("analysis_id") or "").strip()
    requested_mpn = (request.query_params.get("mpn") or "").strip()
    requested_manufacturer = (request.query_params.get("manufacturer") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved BOM analysis before loading quotes."}, 400)
    try:
        # Listing quotes needs only report visibility. Load component evidence
        # only when validating an explicitly requested part identity.
        report = (_get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
                  if requested_mpn else _get_visible_report_reference(analysis_id, workspace_id=ctx["workspace_id"]))
        if not report:
            return _json({"detail": "Report not found"}, 404)
        if requested_mpn:
            try:
                part = _quote_report_part(report, requested_mpn, requested_manufacturer)
            except ValueError as exc:
                return _json({"detail": str(exc)}, 409)
            if not part:
                return _json({"detail": "Part not found in the selected saved BOM revision."}, 404)
        quotes = get_store().list_procurement_quotes(
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            requested_mpn=requested_mpn or None,
            requested_manufacturer=requested_manufacturer or None,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "analysis_id": analysis_id, "quotes": quotes})


class ProcurementQuoteIdentityError(ValueError):
    """A quote's requested MPN cannot be safely resolved against the saved BOM."""


def _prepare_procurement_quote_record(
    body: dict[str, Any],
    *,
    report: dict[str, Any],
    ctx: dict[str, Any],
    analysis_id: str,
) -> dict[str, Any]:
    """Validate and canonicalize one user-entered quote for a saved BOM."""
    body_analysis_id = str(body.get("analysis_id") or analysis_id).strip()
    requested_mpn = str(body.get("requested_mpn") or "").strip()
    requested_manufacturer = str(body.get("requested_manufacturer") or "").strip()
    supplier = str(body.get("supplier") or "").strip()
    offered_mpn = str(body.get("offered_mpn") or "").strip()
    offered_manufacturer = str(body.get("offered_manufacturer") or "").strip()
    currency = str(body.get("currency") or "").strip().upper()
    quote_reference = str(body.get("quote_reference") or "").strip()
    notes = str(body.get("notes") or "").strip()
    if body_analysis_id != analysis_id:
        raise ValueError("All quote rows must belong to the selected saved BOM revision.")
    if not analysis_id or not requested_mpn:
        raise ValueError("Select a saved BOM analysis and part.")
    if len(requested_mpn) > 160 or len(requested_manufacturer) > 160:
        raise ValueError("Requested part identity is too long.")
    if not supplier or len(supplier) > 120:
        raise ValueError("Enter a supplier name (up to 120 characters).")
    if not offered_mpn or len(offered_mpn) > 160 or len(offered_manufacturer) > 160:
        raise ValueError("Enter the quoted MPN and a manufacturer of 160 characters or fewer.")
    if len(quote_reference) > 160 or len(notes) > 3000:
        raise ValueError("Quote reference or notes exceed the allowed length.")
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Currency must be a three-letter code such as USD.")

    stock_override = body.get("stock_override") is True
    price_breaks = _normalized_price_breaks(body, allow_zero_price=stock_override)
    if price_breaks and not currency:
        raise ValueError("Choose a currency for the quoted prices.")
    minimum_order_quantity = _quote_number(
        body.get("minimum_order_quantity"), "Minimum order quantity", integer=True
    )
    pack_quantity = _quote_number(body.get("pack_quantity"), "Pack quantity", integer=True)
    stock = _quote_number(body.get("stock"), "Available stock", positive=False, integer=True)
    lead_time_weeks = _quote_number(body.get("lead_time_weeks"), "Lead time", positive=False)
    valid_until = str(body.get("valid_until") or "").strip()
    price_date = str(body.get("price_date") or "").strip()
    if valid_until:
        from datetime import date

        date.fromisoformat(valid_until)
    if price_date:
        from datetime import date

        date.fromisoformat(price_date)
    source_url = _valid_quote_url(body.get("source_url"))
    try:
        requested_part = _quote_report_part(report, requested_mpn, requested_manufacturer)
    except ValueError as exc:
        raise ProcurementQuoteIdentityError(str(exc)) from exc
    if not requested_part:
        raise ValueError("Requested part does not match a part in this saved BOM revision.")
    canonical_mpn = str(
        requested_part.get("MPN") or requested_part.get("mpn") or requested_part.get("Part Number") or requested_mpn
    ).strip()
    canonical_manufacturer = str(
        requested_part.get("Manufacturer") or requested_part.get("manufacturer") or ""
    ).strip()
    exact_mpn = offered_mpn.casefold() == canonical_mpn.casefold()
    if stock_override and (not exact_mpn or stock is None or stock <= 0):
        raise ValueError("On-hand or broker inventory must be recorded against the exact BOM MPN with a positive available quantity.")
    exact_manufacturer = bool(canonical_manufacturer) and (
        offered_manufacturer.casefold() == canonical_manufacturer.casefold()
    )
    if exact_mpn and exact_manufacturer:
        identity_status = "exact_part"
    elif exact_mpn and (not canonical_manufacturer or not offered_manufacturer):
        identity_status = "manufacturer_unconfirmed"
    else:
        identity_status = "alternate_candidate"
    return {
        "analysis_id": analysis_id,
        "project_name": report.get("project_name"),
        "bom_name": report.get("bom_name") or report.get("filename"),
        "revision": report.get("revision"),
        "requested_mpn": canonical_mpn,
        "requested_manufacturer": canonical_manufacturer,
        "supplier": supplier,
        "quote_reference": quote_reference,
        "offered_mpn": offered_mpn,
        "offered_manufacturer": offered_manufacturer,
        "identity_status": identity_status,
        "requires_engineering_review": identity_status != "exact_part",
        "currency": currency,
        "unit_price": price_breaks[0]["unit_price"] if price_breaks else None,
        "price_break_quantity": price_breaks[0]["quantity"] if price_breaks else None,
        "price_breaks": price_breaks,
        "minimum_order_quantity": minimum_order_quantity,
        "pack_quantity": pack_quantity,
        "stock": stock,
        "lead_time_weeks": lead_time_weeks,
        "price_date": price_date,
        "valid_until": valid_until,
        "source_url": source_url,
        "notes": notes,
        "recorded_by": str(ctx.get("user_id") or ""),
        "evidence_kind": (
            "user_entered_inventory_override"
            if stock_override
            else "user_entered_supplier_quote"
        ),
        "stock_override": stock_override,
    }


async def procurement_quotes_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Quote payload must be an object."}, 400)

    analysis_id = str(body.get("analysis_id") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved BOM analysis and part."}, 400)
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
        if not report:
            return _json({"detail": "Report not found"}, 404)
        record = _prepare_procurement_quote_record(body, report=report, ctx=ctx, analysis_id=analysis_id)
        saved = get_store().create_procurement_quote(
            record, workspace_id=ctx["workspace_id"]
        )
    except ProcurementQuoteIdentityError as exc:
        return _json({"detail": str(exc)}, 409)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "quote": saved}, 201)


async def procurement_quotes_bulk_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Quote import payload must be an object."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    batch_id = str(body.get("import_batch_id") or "").strip()
    raw_quotes = body.get("quotes")
    if not analysis_id:
        return _json({"detail": "Select a saved BOM analysis before importing prices."}, 400)
    try:
        uuid.UUID(batch_id)
    except (ValueError, AttributeError):
        return _json({"detail": "Import batch identifier is invalid. Choose the file again and retry."}, 400)
    if not isinstance(raw_quotes, list) or not raw_quotes or len(raw_quotes) > 1000:
        return _json({"detail": "Import between 1 and 1,000 price rows at a time."}, 400)
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
        if not report:
            return _json({"detail": "Report not found"}, 404)
        records = []
        for index, raw in enumerate(raw_quotes, start=1):
            if not isinstance(raw, dict):
                return _json({"detail": f"Row {index}: quote row must be an object."}, 400)
            try:
                record = _prepare_procurement_quote_record(
                    raw, report=report, ctx=ctx, analysis_id=analysis_id
                )
                row_number = int(raw.get("import_row_number") or index)
                if row_number < 1:
                    raise ValueError("Source row number must be positive.")
            except (ValueError, TypeError) as exc:
                return _json({"detail": f"Row {index}: {exc}"}, 400)
            record["import_batch_id"] = batch_id
            record["import_row_number"] = row_number
            records.append(record)
        fingerprint = hashlib.sha256(
            json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        for record in records:
            record["import_batch_fingerprint"] = fingerprint

        store = get_store()
        existing = [
            quote for quote in store.list_procurement_quotes(
                workspace_id=ctx["workspace_id"], analysis_id=analysis_id
            )
            if quote.get("import_batch_id") == batch_id
        ]
        if existing:
            if len(existing) == len(records) and all(
                quote.get("import_batch_fingerprint") == fingerprint for quote in existing
            ):
                saved = sorted(existing, key=lambda quote: int(quote.get("import_row_number") or 0))
            else:
                return _json({"detail": "This import ID was already used with different rows. Choose the file again to create a new import."}, 409)
        else:
            saved = store.create_procurement_quotes(records, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "analysis_id": analysis_id, "quotes": saved, "saved_count": len(saved)}, 201)


@offload_sync_handler
def design_impact_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(
            migration_tools.design_impact_payload(
                workspace_id=ctx["workspace_id"],
                analysis_id=request.query_params.get("analysis_id") or None,
                selected_mpn=request.query_params.get("mpn") or "",
            )
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)


@offload_sync_handler
def cost_optimization_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    qty = request.query_params.get("build_quantity") or "100"
    try:
        build_quantity = int(qty)
    except ValueError:
        return _json({"detail": "Build quantity must be a whole number."}, 400)
    if build_quantity < 1 or build_quantity > 10_000_000:
        return _json({"detail": "Build quantity must be between 1 and 10,000,000."}, 400)
    target_raw = request.query_params.get("target_unit_cost")
    try:
        target_unit_cost = float(target_raw) if target_raw not in (None, "") else None
    except (TypeError, ValueError):
        return _json({"detail": "Target unit cost must be a valid number."}, 400)
    if target_unit_cost is not None and (not math.isfinite(target_unit_cost) or target_unit_cost <= 0):
        return _json({"detail": "Target unit cost must be greater than zero."}, 400)
    try:
        return _json(
            migration_tools.cost_optimization_payload(
                workspace_id=ctx["workspace_id"],
                analysis_id=request.query_params.get("analysis_id") or None,
                build_quantity=build_quantity,
                target_unit_cost=target_unit_cost,
            )
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)


async def cost_optimization_export(request: Request) -> Response:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    export_format = str(request.path_params.get("format") or "").strip().lower()
    if export_format not in {"xlsx", "pdf"}:
        return _json({"detail": "Choose xlsx or pdf."}, 400)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Export payload must be an object."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved BOM analysis."}, 400)
    try:
        build_quantity = int(body.get("build_quantity") or 0)
        target_value = body.get("target_unit_cost")
        target_unit_cost = float(target_value) if target_value not in (None, "") else None
    except (TypeError, ValueError, OverflowError):
        return _json({"detail": "Cost optimization inputs must be valid numbers."}, 400)
    if build_quantity < 1 or build_quantity > 10_000_000:
        return _json({"detail": "Build quantity must be between 1 and 10,000,000."}, 400)
    if target_unit_cost is not None and (not math.isfinite(target_unit_cost) or target_unit_cost <= 0):
        return _json({"detail": "Target unit cost must be greater than zero."}, 400)
    selections = body.get("selected_opportunities")
    if not isinstance(selections, list) or not selections or len(selections) > 200:
        return _json({"detail": "Select between 1 and 200 opportunities to export."}, 400)
    try:
        payload = await run_in_threadpool(
            migration_tools.cost_optimization_payload,
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            build_quantity=build_quantity,
            target_unit_cost=target_unit_cost,
        )
        optimization = payload.get("optimization") if isinstance(payload, dict) else {}
        fresh_rows = optimization.get("opportunities") if isinstance(optimization, dict) else []
        by_id = {
            str(row.get("Opportunity ID") or ""): row
            for row in fresh_rows if isinstance(row, dict)
        }
        selected_rows = []
        adjustments: dict[str, float] = {}
        for selection in selections:
            if not isinstance(selection, dict):
                return _json({"detail": "Each selected opportunity must include an ID."}, 400)
            opportunity_id = str(selection.get("id") or "").strip()
            try:
                adjustment = float(selection.get("adjustment") or 0)
            except (TypeError, ValueError, OverflowError):
                return _json({"detail": "Adjustment costs must be valid numbers."}, 400)
            if not opportunity_id or opportunity_id not in by_id:
                return _json({"detail": "A selected opportunity is stale. Recalculate and select current options."}, 409)
            if not math.isfinite(adjustment) or adjustment < 0 or adjustment > 1_000_000_000:
                return _json({"detail": "Adjustment costs must be between zero and 1,000,000,000."}, 400)
            adjustments[opportunity_id] = adjustment
            selected_rows.append(by_id[opportunity_id])
        export_context = {
            "bom_name": payload.get("bom_name"),
            "filename": payload.get("filename"),
            "project_name": payload.get("project_name"),
            "build_quantity": build_quantity,
        }
        file_payload, media_type, filename = await run_in_threadpool(
            cost_optimization_exports.build_cost_optimization_export,
            export_format,
            context=export_context,
            rows=selected_rows,
            adjustments=adjustments,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    await run_in_threadpool(admin_intelligence.record, ctx, "report_exported",
        metadata={"format": export_format, "tool": "cost_optimization"})
    return Response(
        file_payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def cost_optimization_decisions(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        workspace_store = get_store()
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)

    if request.method == "GET":
        analysis_id = str(request.query_params.get("analysis_id") or "").strip()
        if not analysis_id:
            return _json({"detail": "analysis_id is required."}, 400)
        try:
            decisions = workspace_store.list_cost_decisions(
                workspace_id=ctx["workspace_id"], analysis_id=analysis_id
            )
        except WorkspaceAccessError:
            return _json({"detail": "Report not found."}, 404)
        return _json({"ok": True, "decisions": decisions})

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Decision payload must be an object."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    part_number = str(body.get("part_number") or "").strip()
    manufacturer = str(body.get("manufacturer") or "").strip()
    category = str(body.get("category") or "").strip()
    supplier = str(body.get("supplier") or "").strip()
    opportunity_id = str(body.get("opportunity_id") or "").strip()
    recommended_part_number = str(body.get("recommended_part_number") or "").strip()
    reviewer = str(body.get("reviewer") or "").strip()
    rationale = str(body.get("rationale") or "").strip()
    if not analysis_id or not part_number or not manufacturer or not category or not supplier:
        return _json({"detail": "Select a saved BOM and a current savings opportunity."}, 400)
    if not reviewer or len(reviewer) > 120:
        return _json({"detail": "Enter a reviewer name (up to 120 characters)."}, 400)
    if not rationale or len(rationale) > 3000:
        return _json({"detail": "Enter a rationale (up to 3,000 characters)."}, 400)
    try:
        build_quantity = int(body.get("build_quantity") or 0)
        target_raw = body.get("target_unit_cost")
        target_unit_cost = float(target_raw) if target_raw not in (None, "") else None
        purchase_quantity = int(body.get("recommended_purchase_quantity") or 0)
        target_unit_price = float(body.get("target_unit_price") or 0)
        adjustment_costs = float(body.get("adjustment_costs") or 0)
    except (TypeError, ValueError):
        return _json({"detail": "Cost decision inputs must be valid numbers."}, 400)
    if build_quantity < 1 or build_quantity > 10_000_000:
        return _json({"detail": "Build quantity must be between 1 and 10,000,000."}, 400)
    if target_unit_cost is not None and (not math.isfinite(target_unit_cost) or target_unit_cost <= 0):
        return _json({"detail": "Target cost must be greater than zero."}, 400)
    if not math.isfinite(adjustment_costs) or adjustment_costs < 0 or adjustment_costs > 1_000_000_000:
        return _json({"detail": "Adjustment costs must be between zero and 1,000,000,000."}, 400)
    try:
        current = migration_tools.cost_optimization_payload(
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            build_quantity=build_quantity,
            target_unit_cost=target_unit_cost,
        )
        optimization = current.get("optimization") or {}
        candidate = next(
            (
                row for row in optimization.get("opportunities", [])
                if str(row.get("Part Number") or "").strip().casefold() == part_number.casefold()
                and str(row.get("Manufacturer") or "").strip().casefold() == manufacturer.casefold()
                and str(row.get("Category") or "").strip().casefold() == category.casefold()
                and str(row.get("Supplier") or "").strip().casefold() == supplier.casefold()
                and int(row.get("Recommended Purchase Quantity") or row.get("Required Order Quantity") or 0) == purchase_quantity
                and math.isclose(float(row.get("Estimated Target Price") or 0), target_unit_price, rel_tol=1e-8, abs_tol=1e-8)
                and (not opportunity_id or str(row.get("Opportunity ID") or "") == opportunity_id)
                and (not recommended_part_number or str(row.get("Recommended Part Number") or row.get("Part Number") or "").strip().casefold() == recommended_part_number.casefold())
            ),
            None,
        )
        if not candidate:
            return _json(
                {"detail": "This savings option is no longer verified for the selected report and quantity. Recalculate the page and review current evidence."},
                409,
            )
        if opportunity_id:
            previous_decision = next(
                (
                    row for row in workspace_store.list_cost_decisions(
                        workspace_id=ctx["workspace_id"],
                        analysis_id=analysis_id,
                    )
                    if str(row.get("opportunity_id") or "") == opportunity_id
                    and math.isclose(
                        float(row.get("adjustment_costs") or 0),
                        adjustment_costs,
                        rel_tol=1e-8,
                        abs_tol=1e-8,
                    )
                ),
                None,
            )
            if previous_decision:
                return _json({"ok": True, "decision": previous_decision}, 200)
        saved = workspace_store.create_cost_decision(
            {
                "analysis_id": analysis_id,
                "created_by": str(ctx.get("user_id") or ""),
                "reviewer": reviewer,
                "rationale": rationale,
                "status": "Pending review",
                "decision_type": (
                    "supplier_selection"
                    if category.casefold() == "cheaper authorized source"
                    else "packaging_selection"
                    if category.casefold() == "packaging variant"
                    else "alternate_selection"
                    if category.casefold() == "approved alternate"
                    else "portfolio_pooling"
                    if category.casefold() == "portfolio volume pooling"
                    else "price_break"
                ),
                "title": f"{part_number} · {category}",
                "part_number": part_number,
                "recommended_part_number": str(candidate.get("Recommended Part Number") or part_number),
                "opportunity_id": str(candidate.get("Opportunity ID") or ""),
                "edr_decision_id": str(candidate.get("EDR Decision ID") or ""),
                "manufacturer": str(candidate.get("Manufacturer") or ""),
                "current_supplier": str(candidate.get("Current Supplier") or ""),
                "recommended_supplier": supplier,
                "currency": str(candidate.get("Currency") or ""),
                "build_quantity": build_quantity,
                "required_order_quantity": candidate.get("Required Order Quantity"),
                "recommended_purchase_quantity": candidate.get("Recommended Purchase Quantity") or candidate.get("Required Order Quantity"),
                "estimated_extra_quantity": candidate.get("Extra Quantity") or 0,
                "current_unit_price": candidate.get("Current Unit Price"),
                "recommended_unit_price": candidate.get("Estimated Target Price"),
                "estimated_net_savings": float(candidate.get("Estimated Run Savings") or 0) - adjustment_costs,
                "gross_estimated_savings": candidate.get("Estimated Run Savings"),
                "adjustment_costs": adjustment_costs,
                "evidence_snapshot": {
                    **candidate,
                    "Adjustment Costs": adjustment_costs,
                    "Net Savings After Adjustments": float(candidate.get("Estimated Run Savings") or 0) - adjustment_costs,
                },
                "target_unit_cost": target_unit_cost,
            },
            workspace_id=ctx["workspace_id"],
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "decision": saved}, 201)


async def supply_risk_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    try:
        analysis_id = str(body.get("analysis_id") or "").strip()
        payload = migration_tools.supply_risk_payload(
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id or None,
            build_quantity=int(body.get("build_quantity") or 100),
            stock_reduction_percent=int(
                body.get("stock_reduction_percent")
                if body.get("stock_reduction_percent") is not None else 25
            ),
            supplier_loss=int(body.get("supplier_loss") or 0),
            demand_growth_percent=int(body.get("demand_growth_percent") or 0),
            include_lifecycle_event=bool(body.get("include_lifecycle_event")),
        )
        if analysis_id:
            report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
            if report:
                from apps.api.supply_refresh import public_evidence
                payload["live_evidence"] = {
                    key: public_evidence(value) for key, value in (report.get("supply_risk_live_evidence") or {}).items()
                    if isinstance(value, dict)
                }
                payload["live_evidence_updated_at"] = report.get("supply_risk_live_evidence_updated_at")
        return _json(payload)
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)


async def supply_refresh_jobs_post(request: Request) -> JSONResponse:
    from apps.api import supply_refresh_jobs as jobs
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict) or not isinstance(body.get("parts"), list):
        return _json({"detail": "A saved BOM and parts are required."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    if not analysis_id or not 1 <= len(body["parts"]) <= 2000:
        return _json({"detail": "Select a BOM with 1–2,000 parts."}, 400)
    try:
        report = await run_in_threadpool(_get_visible_report, analysis_id, workspace_id=ctx["workspace_id"])
        if not report:
            return _json({"detail": "Report not found."}, 404)
        from src.normalizer import normalize_part_number
        from apps.api.supply_refresh_jobs import identity
        report_parts = [row for row in report.get("parts") or [] if isinstance(row, dict)]
        parts = []
        seen = set()
        for part in body["parts"]:
            if not isinstance(part, dict) or not str(part.get("mpn") or "").strip():
                return _json({"detail": "Each part requires an MPN."}, 400)
            mpn = str(part["mpn"]).strip()
            maker = str(part.get("manufacturer") or "").strip()
            match = next((row for row in report_parts
                if normalize_part_number(str(row.get("MPN") or row.get("mpn") or row.get("Part Number") or "")) == normalize_part_number(mpn)
                and (not maker or str(row.get("Manufacturer") or row.get("manufacturer") or "").strip().casefold() == maker.casefold())), None)
            if not match:
                return _json({"detail": f"{mpn} is not in the selected saved BOM."}, 400)
            try:
                quantity = max(1, int(float(part.get("required_units") or 1)))
                horizon = max(0, min(52, float(part.get("lead_time_horizon_weeks") or 0)))
            except (TypeError, ValueError, OverflowError):
                return _json({"detail": "Invalid quantity or lead-time horizon."}, 400)
            item = {"mpn": str(match.get("MPN") or match.get("mpn") or match.get("Part Number") or mpn).strip(),
                    "manufacturer": str(match.get("Manufacturer") or match.get("manufacturer") or maker).strip(),
                    "required_units": quantity, "lead_time_horizon_weeks": horizon}
            key = identity(item)
            if key not in seen:
                seen.add(key)
                parts.append(item)
        job = await run_in_threadpool(jobs.get_queue().enqueue, str(ctx["workspace_id"]),
                                      {"analysis_id": analysis_id, "parts": parts})
        return _json({"job": jobs.public_job(job)}, 202)
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except Exception:
        logging.exception("supply_refresh_enqueue_failed")
        return _json({"detail": "The supplier refresh queue is unavailable."}, 503)


async def supply_refresh_jobs_latest(request: Request) -> JSONResponse:
    from apps.api import supply_refresh_jobs as jobs
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = str(request.query_params.get("analysis_id") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved BOM."}, 400)
    try:
        job = await run_in_threadpool(jobs.get_queue().latest, str(ctx["workspace_id"]), analysis_id)
        return _json({"job": jobs.public_job(job)})
    except Exception:
        logging.exception("supply_refresh_lookup_failed")
        return _json({"detail": "The supplier refresh queue is unavailable."}, 503)


async def supply_refresh_jobs_get(request: Request) -> JSONResponse:
    from apps.api import supply_refresh_jobs as jobs
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        job = await run_in_threadpool(jobs.get_queue().get, str(request.path_params["job_id"]), str(ctx["workspace_id"]))
        return _json({"job": jobs.public_job(job)}) if job else _json({"detail": "Refresh job not found."}, 404)
    except Exception:
        logging.exception("supply_refresh_poll_failed")
        return _json({"detail": "The supplier refresh queue is unavailable."}, 503)


async def supply_refresh_worker_execute(body: dict, ctx: dict, on_part=None) -> JSONResponse:
    return await execute_supply_risk_refresh(body, ctx, on_part=on_part)


async def supply_risk_refresh_post(request: Request) -> JSONResponse:
    """Refresh exact BOM stock and candidate evidence through configured suppliers."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    return await execute_supply_risk_refresh(body, ctx)


async def execute_supply_risk_refresh(body: Any, ctx: dict[str, Any], on_part=None) -> JSONResponse:
    """Shared execution path for synchronous callers and the durable refresh worker."""
    if not isinstance(body, dict):
        return _json({"detail": "Refresh payload must be an object."}, 400)
    stage = str(body.get("stage") or "both").strip()
    if stage not in {"exact", "mitigations", "both"}:
        return _json({"detail": "Unknown supplier refresh stage."}, 400)
    from apps.api.supply_refresh import (
        DISCOVERY_LIMIT, SUPPLIER_BUDGET_SECONDS, classify_supply_blocker, fresh_snapshot, hydrate_candidates,
        public_evidence, snapshot_key,
    )
    analysis_id = str(body.get("analysis_id") or "").strip()
    raw_parts = body.get("parts")
    if not analysis_id or not isinstance(raw_parts, list) or not raw_parts or len(raw_parts) > 100:
        return _json({"detail": "Select a saved BOM and between one and 100 parts to refresh."}, 400)
    if stage in {"mitigations", "both"} and len(raw_parts) > DISCOVERY_LIMIT:
        return _json({"detail": f"Discover mitigations for at most {DISCOVERY_LIMIT} parts per request."}, 400)
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        report = None
    if not report:
        return _json({"detail": "Report not found."}, 404)

    def normalized_mpn(value: Any) -> str:
        from src.normalizer import normalize_part_number

        return normalize_part_number(str(value or "").strip())

    report_parts = [row for row in report.get("parts") or [] if isinstance(row, dict)]
    requested: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_parts:
        if not isinstance(raw, dict):
            continue
        mpn = str(raw.get("mpn") or "").strip()
        manufacturer = str(raw.get("manufacturer") or "").strip()
        if not mpn:
            continue
        match = next((row for row in report_parts
            if normalized_mpn(row.get("MPN") or row.get("mpn") or row.get("Part Number")) == normalized_mpn(mpn)
            and (not manufacturer or str(row.get("Manufacturer") or row.get("manufacturer") or "").strip().casefold() == manufacturer.casefold())), None)
        if not match:
            return _json({"detail": f"{mpn} is not in the selected saved BOM."}, 400)
        canonical_mpn = str(match.get("MPN") or match.get("mpn") or match.get("Part Number") or mpn).strip()
        canonical_manufacturer = str(match.get("Manufacturer") or match.get("manufacturer") or manufacturer).strip()
        identity = (normalized_mpn(canonical_mpn), canonical_manufacturer.casefold())
        if identity in seen:
            continue
        seen.add(identity)
        try:
            required_units = max(0, int(float(raw.get("required_units") or 0)))
        except (TypeError, ValueError, OverflowError):
            required_units = 0
        try:
            lead_time_horizon_weeks = max(0.0, min(52.0, float(raw.get("lead_time_horizon_weeks", 16))))
        except (TypeError, ValueError, OverflowError):
            lead_time_horizon_weeks = 16.0
        requested.append({
            "mpn": canonical_mpn,
            "manufacturer": canonical_manufacturer,
            "description": str(match.get("Description") or match.get("description") or ""),
            "category": str(match.get("Category") or match.get("category") or match.get("component_type") or ""),
            "quantity": match.get("quantity_per_parent") or match.get("Quantity per Parent") or match.get("Quantity") or match.get("quantity") or 1,
            "quantity_per_parent": match.get("quantity_per_parent") or match.get("Quantity per Parent") or match.get("Quantity") or match.get("quantity") or 1,
            "effective_quantity": match.get("effective_quantity") or match.get("Effective Quantity") or match.get("quantity_per_parent") or match.get("Quantity per Parent") or match.get("Quantity") or match.get("quantity") or 1,
            "parent_mpn": match.get("Parent MPN") or match.get("parent_mpn") or "",
            "line_type": match.get("Line Type") or match.get("line_type") or "part",
            "required_units": required_units,
            "lead_time_horizon_weeks": lead_time_horizon_weeks,
            "source_row": match,
        })

    from apps.api.legacy_supplier_workflow import (
        _part_analysis,
        _part_data_for_row,
        configured_supplier_count,
        production_analysis_enabled,
    )
    enabled = bool(production_analysis_enabled() and configured_supplier_count() > 0)
    if not enabled:
        return _json({
            "ok": True,
            "analysis_id": analysis_id,
            "live_lookup_enabled": False,
            "configured_supplier_count": configured_supplier_count(),
            "refreshed_count": 0,
            "parts": [],
            "gap": "Live supplier refresh is unavailable in this environment. Add warehouse or broker stock as a clearly labeled planning input.",
        })

    def _refresh_one(row: dict[str, Any], phase: str = stage, saved_override=None) -> dict[str, Any]:
        from src.normalizer import normalize_part_number
        from apps.api.json_safe import json_safe

        mpn = row["mpn"]
        manufacturer = row["manufacturer"]
        lookup_row = {key: value for key, value in row.items() if key != "source_row"}
        saved = saved_override or (report.get("supply_risk_live_evidence") or {}).get(snapshot_key(mpn, manufacturer)) or {}
        exact_ms = 0
        if phase == "mitigations":
            if not fresh_snapshot(saved):
                return {**saved, "mpn": mpn, "manufacturer": manufacturer,
                        "discovery_status": "exact_snapshot_missing_or_stale", "alternates": [],
                        "stage1_exact_ms": 0, "stage2_mitigation_ms": 0}
            exact = saved["_discovery_context"]
            snapshot_at = saved["exact_snapshot_at"]
        else:
            started = time.perf_counter()
            # Provider-level single-flight caching also applies to normal
            # lookups. Avoid retry storms during a whole-BOM refresh.
            from contextlib import nullcontext
            from integrations.supplier_request_manager import supplier_time_budget
            from integrations.supplier_aggregator import supplier_primary_query_only
            with supplier_time_budget(30), (supplier_primary_query_only() if on_part else nullcontext()):
                exact = _part_data_for_row(lookup_row, force_refresh=False, supplier_retry_limit=0)
            exact_ms = round((time.perf_counter() - started) * 1000)
            snapshot_at = datetime.now(timezone.utc).isoformat()
        try:
            exact_stock = exact.get("total_market_stock")
            if exact_stock is None:
                exact_stock = exact.get("stock_total")
            exact_stock = float(exact_stock) if exact_stock not in (None, "") else None
        except (TypeError, ValueError, OverflowError):
            exact_stock = None
        if exact_stock is not None and not math.isfinite(exact_stock):
            exact_stock = None
        # Overall supplier health is intentionally stricter than an individual
        # stock observation: a Newark timeout must not erase a verified exact
        # listing from DigiKey or Mouser. Validate each offer independently.
        exact_identity_verified = bool(exact.get("supplier_data_verified"))
        supplier_results = exact.get("all_supplier_results") if isinstance(exact.get("all_supplier_results"), list) else []
        from apps.api.supply_diagnostics import supplier_stock_diagnostics, supplier_family
        diagnostics = supplier_stock_diagnostics(mpn, manufacturer, supplier_results, str(exact.get("retrieved_at") or ""))
        if not any(row["reason"] == "verified_stock" for row in diagnostics):
            logging.info("supply_stock_unresolved mpn=%s manufacturer=%s diagnostics=%s", mpn, manufacturer, diagnostics)
        offers: list[dict[str, Any]] = []
        for item in supplier_results:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source") or "").strip()
            source_key = re.sub(r"[^a-z0-9]", "", source.casefold())
            if not any(name in source_key for name in ("digikey", "mouser", "newark", "element14", "farnell")):
                continue
            if str(item.get("provider_status") or "").casefold() not in {"available", "ok"}:
                continue
            if normalized_mpn(item.get("manufacturer_part_number") or item.get("mpn")) != normalized_mpn(mpn):
                continue
            returned_manufacturer = str(item.get("manufacturer") or "").strip()
            if manufacturer and not returned_manufacturer:
                continue
            if manufacturer and returned_manufacturer:
                from apps.api.manufacturer_identity import manufacturers_match
                if not manufacturers_match(manufacturer, returned_manufacturer, mpn=mpn):
                    continue
            stock_value = item.get("stock_total")
            try:
                stock = int(float(stock_value)) if stock_value not in (None, "") else None
            except (TypeError, ValueError, OverflowError):
                stock = None
            if stock is None:
                continue
            price_value = item.get("unit_price")
            try:
                price = float(price_value) if price_value not in (None, "") else None
                if price is not None and (not math.isfinite(price) or price <= 0):
                    price = None
            except (TypeError, ValueError, OverflowError):
                price = None
            lead_value = item.get("lead_time_weeks")
            try:
                lead = float(lead_value) if lead_value not in (None, "") else None
                if lead is not None and (not math.isfinite(lead) or lead < 0):
                    lead = None
            except (TypeError, ValueError, OverflowError):
                lead = None
            from src.saved_bom_cost import price_breaks_from_payload
            breaks = price_breaks_from_payload(
                item.get("price_breaks") or [],
                currency=str(item.get("unit_price_currency") or item.get("currency") or ""),
            )
            offers.append({
                "supplier": source,
                "packaging": item.get("packaging") or item.get("supplier_packaging_mpn") or "",
                "minimum_order_quantity": item.get("minimum_order_quantity"),
                "pack_quantity": item.get("pack_quantity"),
                "price_breaks": [
                    {"quantity": b.get("price_break_quantity"), "unit_price": b.get("unit_price"),
                     "currency": b.get("currency")}
                    for b in breaks if b.get("price_break_quantity") and b.get("unit_price")
                ],
                "offered_mpn": str(item.get("manufacturer_part_number") or mpn),
                "manufacturer": returned_manufacturer,
                "stock": max(0, stock),
                "unit_price": price,
                "currency": str(item.get("unit_price_currency") or item.get("currency") or "USD"),
                "lead_time_weeks": lead,
                "product_url": str(item.get("product_detail_url") or item.get("source_url") or ""),
                "retrieved_at": str(item.get("retrieved_at") or exact.get("retrieved_at") or datetime.now(timezone.utc).isoformat()),
                "is_current": True,
                "stock_verified": True,
                "evidence_class": "live-authorized-supplier",
            })

        readiness = classify_supply_blocker(
            offers, exact.get("lifecycle_status"), bool(exact.get("lifecycle_conflict")),
            int(row.get("required_units") or 0), float(row.get("lead_time_horizon_weeks") or 0),
        )
        needs_alternates = readiness["needs_alternates"]
        discovery_started = time.perf_counter()
        analysis = _part_analysis(
            lookup_row, part_data=exact, search_alternatives=True, force_refresh=True,
            reuse_original_data=True, discovery_budget_seconds=SUPPLIER_BUDGET_SECONDS,
            single_fallback=True,
        ) if needs_alternates and phase != "exact" else {}
        raw_alternates = analysis.get("Alternate Candidates") or analysis.get("alternate_candidates") or []
        alternates: list[dict[str, Any]] = []
        if isinstance(raw_alternates, list):
            for candidate in raw_alternates:
                if not isinstance(candidate, dict):
                    continue
                compliance = candidate.get("compliance_evidence") if isinstance(candidate.get("compliance_evidence"), dict) else {}
                rohs = compliance.get("rohs") if isinstance(compliance.get("rohs"), dict) else {}
                field_sources = candidate.get("field_sources") if isinstance(candidate.get("field_sources"), dict) else {}
                rohs_source_class = str(
                    rohs.get("evidence_class")
                    or field_sources.get("rohs_status")
                    or field_sources.get("rohs")
                    or ""
                )
                alternates.append({
                    "mpn": str(candidate.get("mpn") or candidate.get("Alternative Part") or "").strip(),
                    "manufacturer": str(candidate.get("manufacturer") or candidate.get("Manufacturer") or "").strip(),
                    "description": str(candidate.get("description") or ""),
                    "source": str(candidate.get("source") or candidate.get("supplier") or candidate.get("Evidence Source") or candidate.get("Supplier") or ""),
                    "source_identity_verified": bool(candidate.get("source_identity_verified")),
                    "drop_in_verified": bool(candidate.get("drop_in_verified")),
                    "comparison_family": candidate.get("comparison_family") or "",
                    "comparison_rows": candidate.get("comparison_rows") or [],
                    "recommendation_score": candidate.get("recommendation_score") or 0,
                    "lifecycle_status": str(candidate.get("lifecycle_status") or candidate.get("lifecycle") or candidate.get("Lifecycle") or "Unknown"),
                    "lifecycle_conflict": bool(candidate.get("lifecycle_conflict")),
                    "stock": candidate.get("stock"),
                    "stock_verified": bool(candidate.get("source_identity_verified") and candidate.get("stock") is not None),
                    "unit_price": candidate.get("unit_price"),
                    "currency": str(candidate.get("currency") or "USD"),
                    "lead_time_weeks": candidate.get("lead_time_weeks"),
                    "rohs_status": str(candidate.get("rohs_status") or rohs.get("reported_value") or rohs.get("status") or ""),
                    "rohs_evidence_class": rohs_source_class,
                    "compliance_evidence": compliance,
                    "field_sources": field_sources,
                    "discovery_supplier_evidence": candidate.get("discovery_supplier_evidence") or {},
                    "product_url": str(candidate.get("product_url") or ""),
                    "datasheet_url": str(candidate.get("datasheet_url") or ""),
                    "retrieved_at": str(candidate.get("retrieved_at") or exact.get("retrieved_at") or datetime.now(timezone.utc).isoformat()),
                })
        if analysis:
            alternates, candidate_diagnostics = hydrate_candidates(
                alternates, _part_data_for_row, int(row.get("required_units") or 0),
                original_mpn=mpn, original_data=exact, discovery_only=bool(on_part)
            )
        else:
            candidate_diagnostics = []
        discovery_ms = round((time.perf_counter() - discovery_started) * 1000) if analysis else 0
        provider_health = exact.get("provider_health") if isinstance(exact.get("provider_health"), dict) else {}
        # Sum the independently identity-matched source rows. The aggregator's
        # combined completeness flag can be false when one configured provider
        # is unavailable, even though other exact supplier stocks are usable.
        # Multiple catalog rows from the same distributor may represent the
        # same inventory. Count each distributor's largest observation once.
        stock_by_supplier: dict[str, int] = {}
        for offer in offers:
            source = supplier_family(offer.get("supplier"))
            stock_by_supplier[source] = max(stock_by_supplier.get(source, 0), int(offer["stock"]))
        stock_total = sum(stock_by_supplier.values()) if stock_by_supplier else None
        if stock_total is None and exact_identity_verified:
            stock_total = exact_stock
        unit_price = exact.get("unit_price")
        try:
            unit_price = float(unit_price) if unit_price not in (None, "") else None
            if unit_price is not None and (not math.isfinite(unit_price) or unit_price <= 0):
                unit_price = None
        except (TypeError, ValueError, OverflowError):
            unit_price = None
        return {
            "mpn": mpn,
            "manufacturer": manufacturer,
            "stock_total": stock_total,
            "needs_alternates": needs_alternates,
            "readiness": readiness,
            "refresh_stage": phase,
            "exact_snapshot_at": snapshot_at,
            "_discovery_context": json_safe(exact),
            "stage1_exact_ms": exact_ms,
            "stage2_mitigation_ms": discovery_ms,
            # Keep discovery results across an exact-stock refresh. Their own
            # timestamps still govern whether they can be used as evidence.
            "discovery_status": (saved.get("discovery_status") if phase == "exact" else analysis.get("discovery_status"))
                or ("not_requested" if phase == "exact" else "not_needed"),
            "discovery_attempted_at": (saved.get("discovery_attempted_at") if phase == "exact"
                else datetime.now(timezone.utc).isoformat() if needs_alternates else saved.get("discovery_attempted_at")),
            "candidate_diagnostics": saved.get("candidate_diagnostics", []) if phase == "exact" else candidate_diagnostics,
            # A verified reading from one exact supplier is usable stock
            # evidence. `stock_data_complete` separately reports whether all
            # returned exact listings included a stock quantity.
            "stock_verified": bool(offers),
            "supplier_data_verified": exact_identity_verified,
            "stock_data_complete": bool(exact.get("stock_data_complete")),
            "supplier_count": (
                len({
                    re.sub(r"[^a-z0-9]", "", str(offer.get("supplier") or "").casefold())
                    for offer in offers
                })
                or exact.get("supplier_count")
            ),
            "lifecycle_status": str(exact.get("lifecycle_status") or "Unknown"),
            "lifecycle_conflict": bool(exact.get("lifecycle_conflict")),
            "unit_price": unit_price,
            "currency": str(exact.get("unit_price_currency") or exact.get("currency") or "USD"),
            "lead_time_weeks": exact.get("lead_time_weeks"),
            "rohs_status": str(exact.get("rohs_status") or ""),
            "compliance_evidence": exact.get("compliance_evidence") if isinstance(exact.get("compliance_evidence"), dict) else {},
            "offers": offers,
            "supplier_diagnostics": diagnostics,
            "alternates": saved.get("alternates", []) if phase == "exact" else alternates,
            "provider_health": {
                "summary_message": str(provider_health.get("summary_message") or ""),
                "configured_count": provider_health.get("configured_count"),
                "successful_count": provider_health.get("successful_count"),
                "failed_count": provider_health.get("failed_count"),
            },
            "retrieved_at": str(exact.get("retrieved_at") or datetime.now(timezone.utc).isoformat()),
        }

    def refresh_one(row: dict[str, Any], phase: str = stage, saved_override=None) -> dict[str, Any]:
        from integrations.supplier_capacity import workspace_scope
        with workspace_scope(ctx["workspace_id"]):
            return _refresh_one(row, phase, saved_override)

    def refresh_batch() -> list[dict[str, Any]]:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        if not requested:
            return []
        results: list[dict[str, Any] | None] = [None] * len(requested)
        # Discovery has a four-second budget per blocker. Start more bounded
        # workers for this stage so blockers do not wait through many waves.
        workers = 24 if stage == "mitigations" else 16
        with ThreadPoolExecutor(max_workers=min(workers, len(requested)), thread_name_prefix="supply-risk-refresh") as executor:
            futures = {executor.submit(refresh_one, row): index for index, row in enumerate(requested)}
            for future in as_completed(futures):
                index = futures[future]
                try:
                    results[index] = future.result()
                except Exception as exc:  # noqa: BLE001 - keep other BOM lines usable
                    row = requested[index]
                    saved = (report.get("supply_risk_live_evidence") or {}).get(snapshot_key(row["mpn"], row["manufacturer"])) or {}
                    results[index] = {
                        **(saved if stage == "mitigations" else {}),
                        "mpn": row["mpn"],
                        "manufacturer": row["manufacturer"],
                        "discovery_attempted_at": datetime.now(timezone.utc).isoformat() if stage == "mitigations"
                            else saved.get("discovery_attempted_at"),
                        "discovery_status": "refresh_failed",
                        "offers": saved.get("offers", []) if stage == "mitigations" else [],
                        "alternates": saved.get("alternates", []),
                        "candidate_diagnostics": saved.get("candidate_diagnostics", []),
                        "stock_verified": bool(saved.get("stock_verified")) if stage == "mitigations" else False,
                        "supplier_data_verified": bool(saved.get("supplier_data_verified")) if stage == "mitigations" else False,
                        "supplier_diagnostics": [{
                            "supplier": "Refresh",
                            "reason": "api_timeout" if isinstance(exc, TimeoutError) else "refresh_failed",
                            "retrieved_at": datetime.now(timezone.utc).isoformat(),
                            "provider_status": "error",
                        }],
                        "error": str(exc)[:240] or "Supplier lookup failed for this part.",
                    }
                if on_part and results[index] is not None:
                    from apps.api.supply_refresh import public_evidence
                    from apps.api.json_safe import json_safe
                    on_part(json_safe(public_evidence(results[index])))
        return [item for item in results if item is not None]

    pipeline_timing: dict[str, int] = {}

    def refresh_pipeline() -> list[dict[str, Any]]:
        """Overlap bounded discovery with exact lookups for completed blockers."""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from apps.api.supply_refresh import public_evidence
        from apps.api.json_safe import json_safe

        started = time.perf_counter()
        discovery_started = None
        results: list[dict[str, Any] | None] = [None] * len(requested)

        def publish(item):
            if on_part:
                on_part(json_safe(public_evidence(item)))

        # One bounded window covers the whole batch. Provider pacing still
        # controls each HTTP request across workers and replicas. A per-row
        # 30-second wait alone can multiply across several worker waves.
        from integrations.supplier_request_manager import supplier_time_budget
        from apps.api.supply_refresh import EXACT_BATCH_BUDGET_SECONDS, DISCOVERY_BATCH_GRACE_SECONDS
        exact_deadline = time.monotonic() + EXACT_BATCH_BUDGET_SECONDS
        discovery_deadline = exact_deadline + DISCOVERY_BATCH_GRACE_SECONDS
        def bounded_exact(row):
            remaining = exact_deadline - time.monotonic()
            if remaining <= 0:
                return {"mpn": row["mpn"], "manufacturer": row["manufacturer"],
                        "stock_verified": False, "needs_alternates": False,
                        "discovery_status": "exact_time_budget_reached", "offers": [],
                        "supplier_diagnostics": [{"supplier": "Refresh", "reason": "api_timeout"}]}
            with supplier_time_budget(remaining):
                return refresh_one(row, "exact")

        def bounded_discovery(row, item):
            remaining = discovery_deadline - time.monotonic()
            if remaining <= 0:
                return {**item, "discovery_status": "time_budget_reached"}
            with supplier_time_budget(min(SUPPLIER_BUDGET_SECONDS, remaining)):
                return refresh_one(row, "mitigations", item)

        with ThreadPoolExecutor(max_workers=min(50, len(requested))) as exact_pool, \
             ThreadPoolExecutor(max_workers=16) as discovery_pool:
            exact = {exact_pool.submit(bounded_exact, row): i for i, row in enumerate(requested)}
            discoveries = {}
            for future in as_completed(exact):
                i = exact[future]
                row = requested[i]
                try:
                    item = future.result()
                except Exception:
                    logging.exception("supply_refresh_exact_failed")
                    item = {"mpn": row["mpn"], "manufacturer": row["manufacturer"],
                            "stock_verified": False, "needs_alternates": False,
                            "discovery_status": "refresh_failed", "offers": [],
                            "supplier_diagnostics": [{"supplier": "Refresh", "reason": "refresh_failed"}]}
                results[i] = item
                publish(item)
                if item.get("needs_alternates"):
                    if discovery_started is None:
                        discovery_started = time.perf_counter()
                    discoveries[discovery_pool.submit(bounded_discovery, row, item)] = i
            exact_finished = time.perf_counter()
            for future in as_completed(discoveries):
                i = discoveries[future]
                try:
                    item = {**future.result(), "pipeline_discovery_completed": True}
                except Exception:
                    logging.exception("supply_refresh_discovery_failed")
                    continue  # The durable job can retry this blocker in stage 2.
                results[i] = item
                publish(item)
        finished = time.perf_counter()
        pipeline_timing.update(
            stage1_exact_ms=round((exact_finished - started) * 1000),
            stage2_mitigation_ms=round((finished - discovery_started) * 1000) if discovery_started else 0,
        )
        return [item for item in results if item is not None]

    pipeline = (stage == "exact" and body.get("pipeline_discovery") is True
                and on_part is not None and 0 < len(requested) <= DISCOVERY_LIMIT)
    batch_started = time.perf_counter()
    try:
        refreshed = await run_in_threadpool(refresh_pipeline if pipeline else refresh_batch)
    except Exception as exc:  # noqa: BLE001
        logging.exception("supply_risk_live_refresh_failed")
        return _json({"detail": str(exc)[:240] or "Live supplier refresh failed."}, 502)
    batch_ms = round((time.perf_counter() - batch_started) * 1000)
    from src.normalizer import normalize_part_number

    persisted_evidence: dict[str, dict[str, Any]] = {}
    for item in refreshed:
        identity = re.sub(r"[^a-z0-9]", "", normalize_part_number(str(item.get("mpn") or "")).casefold())
        manufacturer = str(item.get("manufacturer") or "").strip().casefold()
        if identity:
            persisted_evidence[f"{identity}::{manufacturer}"] = item
    try:
        saved_evidence = get_store().save_supply_risk_live_evidence(
            analysis_id,
            workspace_id=ctx["workspace_id"],
            evidence_by_part=persisted_evidence,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if saved_evidence is None:
        return _json({"detail": "Report not found."}, 404)
    if on_part is None:
        await run_in_threadpool(recalculate_report_health, analysis_id, workspace_id=ctx["workspace_id"])
    return _json({
        "ok": True,
        "analysis_id": analysis_id,
        "live_lookup_enabled": True,
        "configured_supplier_count": configured_supplier_count(),
        "requested_count": len(requested),
        "processed_count": len(refreshed),
        "refreshed_count": sum(1 for item in refreshed if item.get("stock_verified")),
        "persisted_count": len(persisted_evidence),
        "parts": [public_evidence(item) for item in refreshed],
        "timings": pipeline_timing if pipeline else {
            "stage1_exact_ms": batch_ms if stage == "exact" else max((item.get("stage1_exact_ms", 0) for item in refreshed), default=0),
            "stage2_mitigation_ms": batch_ms if stage == "mitigations" else max((item.get("stage2_mitigation_ms", 0) for item in refreshed), default=0),
        },
        "gap": None if any(item.get("stock_verified") or item.get("alternates") for item in refreshed) else "Configured suppliers returned no verified stock or qualified alternate options for these lines.",
    })


async def supply_risk_export(request: Request) -> Response:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    export_format = str(request.path_params.get("format") or "").strip().lower()
    if export_format not in {"xlsx", "pdf"}:
        return _json({"detail": "Choose xlsx or pdf."}, 400)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Export payload must be an object."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved BOM analysis."}, 400)
    try:
        build_quantity = int(body.get("build_quantity") or 0)
        stock_reduction = int(body.get("stock_reduction_percent") or 0)
        supplier_loss = int(body.get("supplier_loss") or 0)
        demand_growth = int(body.get("demand_growth_percent") or 0)
    except (TypeError, ValueError, OverflowError):
        return _json({"detail": "Supply scenario values must be whole numbers."}, 400)
    if not 1 <= build_quantity <= 10_000_000:
        return _json({"detail": "Target build quantity must be between 1 and 10,000,000."}, 400)
    if not 0 <= stock_reduction <= 100 or supplier_loss < 0 or demand_growth < 0:
        return _json({"detail": "Supply scenario stress values are outside their allowed range."}, 400)
    raw_selections = body.get("selected_mitigations") or []
    if not isinstance(raw_selections, list) or len(raw_selections) > 200:
        return _json({"detail": "Selected mitigations must be a list of no more than 200 items."}, 400)
    selections: list[dict[str, Any]] = []
    for item in raw_selections:
        if not isinstance(item, dict):
            return _json({"detail": "A selected mitigation is invalid."}, 400)
        mpn = str(item.get("mpn") or "").strip()[:160]
        if not mpn:
            return _json({"detail": "Each selected mitigation must identify a BOM part."}, 400)
        clean: dict[str, Any] = {
            "mpn": mpn,
            "manufacturer": str(item.get("manufacturer") or "").strip()[:160],
            "mitigation_type": str(item.get("mitigation_type") or "").strip()[:80],
            "recommended_mpn": str(item.get("recommended_mpn") or "").strip()[:160],
            "supplier": str(item.get("supplier") or "").strip()[:120],
            "currency": str(item.get("currency") or "").strip()[:8],
            "retrieved_at": str(item.get("retrieved_at") or "").strip()[:80],
        }
        for source_key, target_key in (
            ("available_stock", "available_stock"),
            ("lead_time_weeks", "lead_time_weeks"),
            ("unit_price", "unit_price"),
        ):
            value = item.get(source_key)
            if value in (None, ""):
                clean[target_key] = None
                continue
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return _json({"detail": "Mitigation stock, lead time, and unit price must be numeric."}, 400)
            if not math.isfinite(number) or number < 0:
                return _json({"detail": "Mitigation numeric evidence must be zero or greater."}, 400)
            clean[target_key] = number
        selections.append(clean)
    try:
        payload = await run_in_threadpool(
            migration_tools.supply_risk_payload,
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            build_quantity=build_quantity,
            stock_reduction_percent=stock_reduction,
            supplier_loss=supplier_loss,
            demand_growth_percent=demand_growth,
            include_lifecycle_event=bool(body.get("include_lifecycle_event")),
        )
        if payload.get("scope") != "analysis" or not payload.get("scenario"):
            return _json({"detail": "A saved BOM analysis is required."}, 400)
        scenario = payload.get("scenario") if isinstance(payload.get("scenario"), dict) else {}
        scenario_rows = [row for row in scenario.get("rows") or [] if isinstance(row, dict)]
        procurement_payload = await run_in_threadpool(
            migration_tools.procurement_payload,
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
        )
        procurement_parts = [
            row for row in procurement_payload.get("parts") or [] if isinstance(row, dict)
        ] if isinstance(procurement_payload, dict) else []
        procurement_by_part = {
            (
                str(row.get("mpn") or "").strip().casefold(),
                str(row.get("manufacturer") or "").strip().casefold(),
            ): row
            for row in procurement_parts
        }
        part_keys = {
            (str(row.get("Part Number") or "").strip().casefold(), str(row.get("Manufacturer") or "").strip().casefold())
            for row in scenario_rows
        }
        if any((item["mpn"].casefold(), item["manufacturer"].casefold()) not in part_keys for item in selections):
            return _json({"detail": "A selected mitigation is not part of this saved BOM analysis."}, 409)
        selected_by_part = {
            (item["mpn"].casefold(), item["manufacturer"].casefold()): item
            for item in selections
        }

        def supplier_key(value: Any) -> str:
            normalized = "".join(character for character in str(value or "").casefold() if character.isalnum())
            if "digikey" in normalized:
                return "digikey"
            if "mouser" in normalized:
                return "mouser"
            if "newark" in normalized or "farnell" in normalized:
                return "newark"
            return normalized

        known_capacities: list[int] = []
        for row in scenario_rows:
            row_key = (
                str(row.get("Part Number") or "").strip().casefold(),
                str(row.get("Manufacturer") or "").strip().casefold(),
            )
            selected = selected_by_part.get(row_key)
            available = row.get("Scenario Stock")
            try:
                available_stock = float(available) if available is not None else None
            except (TypeError, ValueError, OverflowError):
                available_stock = None
            if str(body.get("stress_test") or "") == "primary-outage":
                procurement_part = procurement_by_part.get(row_key)
                primary_supplier = supplier_key((procurement_part or {}).get("supplier"))
                original_stock = row.get("Original Stock")
                try:
                    original_stock_value = float(original_stock) if original_stock is not None else None
                except (TypeError, ValueError, OverflowError):
                    original_stock_value = None
                offers = (procurement_part or {}).get("supplier_offers") or []
                if isinstance(offers, list) and primary_supplier and original_stock_value is not None:
                    primary_offer = next((offer for offer in offers if isinstance(offer, dict)
                        and supplier_key(offer.get("supplier") or offer.get("distributor")) == primary_supplier
                        and offer.get("is_current") is True
                        and offer.get("stock_verified") is True
                        and offer.get("stock") is not None), None)
                    if primary_offer:
                        try:
                            available_stock = max(0.0, original_stock_value - float(primary_offer.get("stock")))
                            row["Scenario Stock"] = available_stock
                        except (TypeError, ValueError, OverflowError):
                            pass
            if selected and selected.get("available_stock") is not None:
                mitigation_stock = float(selected["available_stock"])
                if selected.get("mitigation_type") == "approved-alternate":
                    available_stock = (available_stock or 0) + mitigation_stock
                else:
                    available_stock = max(available_stock or 0, mitigation_stock)
            try:
                quantity_per_build = float(row.get("Quantity per Build") or 0)
            except (TypeError, ValueError, OverflowError):
                quantity_per_build = 0
            if available_stock is not None and quantity_per_build > 0:
                known_capacities.append(max(0, int(available_stock // quantity_per_build)))
        export_context = {
            "analysis_label": payload.get("analysis_label"),
            "filename": payload.get("filename"),
            "bom_name": payload.get("bom_name"),
            "build_quantity": build_quantity,
            "stress_test": body.get("stress_test") or "baseline",
            "lead_time_horizon": body.get("lead_time_horizon") or "not specified",
            "known_buildable_units": min(known_capacities) if known_capacities else None,
            "stock_coverage": payload.get("stock_coverage") or "unknown",
        }
        file_payload, media_type, filename = await run_in_threadpool(
            supply_risk_exports.build_supply_risk_export,
            export_format,
            context=export_context,
            rows=scenario_rows,
            selected_mitigations=selections,
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    await run_in_threadpool(admin_intelligence.record, ctx, "report_exported",
        metadata={"format": export_format, "tool": "supply_risk"})
    return Response(
        file_payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


async def supply_risk_scenarios(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        store = get_store()
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if request.method == "GET":
        analysis_id = str(request.query_params.get("analysis_id") or "").strip()
        if not analysis_id:
            return _json({"detail": "analysis_id is required."}, 400)
        try:
            scenarios = store.list_supply_scenarios(
                workspace_id=ctx["workspace_id"], analysis_id=analysis_id
            )
        except WorkspaceAccessError:
            return _json({"detail": "Report not found."}, 404)
        except PersistenceNotConfiguredError as exc:
            return _json({"detail": str(exc)}, 503)
        return _json({"ok": True, "scenarios": scenarios})

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Scenario payload must be an object."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    if not analysis_id:
        return _json({"detail": "Select a saved analysis before saving a scenario."}, 400)
    try:
        build_quantity = int(body.get("build_quantity") or 0)
        stock_reduction_percent = int(body.get("stock_reduction_percent") or 0)
        supplier_loss = int(body.get("supplier_loss") or 0)
        demand_growth_percent = int(body.get("demand_growth_percent") or 0)
    except (TypeError, ValueError):
        return _json({"detail": "Scenario inputs must be whole numbers."}, 400)
    if build_quantity < 1 or build_quantity > 10_000_000:
        return _json({"detail": "Build quantity must be between 1 and 10,000,000."}, 400)
    if not 0 <= stock_reduction_percent <= 100:
        return _json({"detail": "Stock reduction must be between 0 and 100 percent."}, 400)
    if supplier_loss < 0 or demand_growth_percent < 0:
        return _json({"detail": "Supplier loss and demand growth cannot be negative."}, 400)
    include_lifecycle_event = bool(body.get("include_lifecycle_event"))
    try:
        payload = migration_tools.supply_risk_payload(
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
            build_quantity=build_quantity,
            stock_reduction_percent=stock_reduction_percent,
            supplier_loss=supplier_loss,
            demand_growth_percent=demand_growth_percent,
            include_lifecycle_event=include_lifecycle_event,
        )
        if payload.get("scope") != "analysis" or not payload.get("scenario"):
            return _json({"detail": "A saved BOM analysis is required."}, 400)
        scenario = payload["scenario"]
        saved = store.create_supply_scenario(
            {
                "analysis_id": analysis_id,
                "created_by": str(ctx.get("user_id") or ""),
                "title": str(body.get("title") or "").strip()[:120]
                or f"Stock reduction {stock_reduction_percent}% · build {build_quantity}",
                "mode": payload.get("mode"),
                "parameters": payload.get("parameters") or {},
                "summary": {
                    "buildable_units": scenario.get("buildable_units"),
                    "baseline_buildable_units": scenario.get("baseline_buildable_units"),
                    "buildability_status": scenario.get("buildability_status"),
                    "limiting_part": scenario.get("limiting_part"),
                    "shortage_components": scenario.get("shortage_components"),
                    "stock_coverage": payload.get("stock_coverage"),
                    "stock_coverage_gap": payload.get("stock_coverage_gap"),
                },
                "scenario": scenario,
            },
            workspace_id=ctx["workspace_id"],
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found."}, 404)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, "scenario": saved}, 201)


async def portfolio_candidates_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not plan_limits.effective_plan(ctx).get("datasheet_comparison"):
        return _json({"detail": "Component qualification is not included in this account's entitlements."}, 402)
    try:
        body = await request.json()
        analysis_id = str(body.get("analysis_id") or "").strip()
        mpn = str(body.get("mpn") or "").strip()
        if not analysis_id or not mpn or len(mpn) > 160:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        return _json({"detail": "Select a saved component."}, 400)
    try:
        report = await run_in_threadpool(_get_visible_report, analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        report = None
    if not report:
        return _json({"detail": "Report not found"}, 404)
    part = next((p for p in report.get("parts") or [] if isinstance(p, dict) and
                 str(p.get("mpn") or p.get("MPN") or p.get("Part Number") or "").strip().casefold() == mpn.casefold()), None)
    if not part:
        return _json({"detail": "Component not found in this revision."}, 404)
    from apps.api.portfolio_candidates import discover
    try:
        candidates = await run_in_threadpool(discover, part, mpn)
    except Exception:
        logging.exception("Portfolio candidate lookup failed")
        return _json({"detail": "Supplier candidate lookup is temporarily unavailable. Retry or enter an MPN for comparison."}, 503)
    return _json({"ok": True, "candidates": candidates})


@offload_sync_handler
def portfolio_details_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    from apps.api.portfolio_summary import portfolio_details
    from apps.api.workspace_store import get_store
    try:
        result = portfolio_details(workspace_id=ctx["workspace_id"], store=get_store(),
            kind=request.query_params.get("kind", ""), offset=int(request.query_params.get("offset", "0")))
    except (ValueError, TypeError):
        return _json({"detail": "Invalid portfolio detail request"}, 400)
    return _json({"ok": True, **result})


@offload_sync_handler
def portfolio_summary_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    from apps.api.portfolio_summary import portfolio_summary
    from apps.api.workspace_store import get_store
    return _json(portfolio_summary(workspace_id=ctx["workspace_id"], store=get_store()))


@offload_sync_handler
def portfolio_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json(migration_tools.portfolio_payload(workspace_id=ctx["workspace_id"]))


async def portfolio_health_recalculate_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip() if isinstance(body, dict) else ""
    if not analysis_id:
        return _json({"detail": "analysis_id is required"}, 400)
    try:
        result = recalculate_report_health(
            analysis_id,
            workspace_id=ctx["workspace_id"],
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if not result:
        return _json({"detail": "Report not found"}, 404)
    return _json(result)


@offload_sync_handler
def detailed_risk_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = request.query_params.get("analysis_id") or None
    try:
        return _json(
            migration_tools.detailed_risk_payload(
                workspace_id=ctx["workspace_id"], analysis_id=analysis_id
            )
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)



async def supplier_lookup_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    def lookup():
        from integrations.supplier_capacity import workspace_scope
        with workspace_scope(ctx["workspace_id"]):
            return supplier_lookup.lookup_exact_part(str(body.get("mpn") or ""))
    result = await run_in_threadpool(lookup)
    await run_in_threadpool(admin_intelligence.record, ctx, "supplier_lookup")
    return _json(result)


async def edr_buying_evidence_post(request: Request) -> JSONResponse:
    """Refresh offers only for approved candidates in a visible saved BOM."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    ids = body.get("decision_ids")
    if not analysis_id or not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(not isinstance(i, str) for i in ids):
        return _json({"detail": "A saved BOM and up to 100 decision IDs are required."}, 400)
    try:
        report = await run_in_threadpool(_get_visible_report, analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        report = None
    if not report:
        return _json({"detail": "Report not found."}, 404)

    def refresh():
        from apps.api.edr_buying_evidence import refresh_approved_evidence
        from integrations.supplier_aggregator import get_best_part_data
        from integrations.supplier_request_manager import supplier_time_budget
        from src.parts_compare import _public_compare_supplier_evidence

        selected = set(ids)
        records = get_store().list_decision_records(workspace_id=ctx["workspace_id"], analysis_id=analysis_id)
        records.extend(_carried_avl_for_report(report, ctx["workspace_id"]))
        revision = str(report.get("revision") or "")
        scoped = [r for r in records if str(r.get("id") or r.get("decision_id") or "") in selected
                  and str(r.get("analysis_id") or "") == analysis_id
                  and (not r.get("revision") or str(r["revision"]) == revision)]
        def lookup(mpn, maker):
            from integrations.supplier_capacity import workspace_scope
            with workspace_scope(ctx["workspace_id"]):
                if body.get("purpose") == "supply-risk":
                    with supplier_time_budget(5):
                        return get_best_part_data(mpn, manufacturer=maker, supplier_retry_limit=0)
                return get_best_part_data(mpn, manufacturer=maker, supplier_retry_limit=0)
        return refresh_approved_evidence(scoped, lookup, _public_compare_supplier_evidence)

    return _json({"ok": True, "evidence": await run_in_threadpool(refresh)})


async def find_replacement_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    # Optional analysis_id is soft context only. Stale/inaccessible IDs must not
    # 404 the search — find_replacement_payload degrades to standalone.
    def lookup():
        from integrations.supplier_capacity import workspace_scope
        with workspace_scope(ctx["workspace_id"]):
            return migration_tools.find_replacement_payload(
                workspace_id=ctx["workspace_id"],
                mpn=str(body.get("mpn") or body.get("part_number") or ""),
                manufacturer=str(body.get("manufacturer") or ""),
                analysis_id=body.get("analysis_id") or None,
            )
    result = await run_in_threadpool(lookup)
    status = 200 if result.get("ok") else 400
    return _json(result, status)


async def ask_cadivor_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    history = body.get("history") if isinstance(body.get("history"), list) else []
    clean_history: list[dict[str, str]] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or item.get("text") or "").strip()
        if role and content:
            clean_history.append({"role": role, "content": content})
    try:
        result = migration_tools.ask_cadivor_payload(
            workspace_id=ctx["workspace_id"],
            analysis_id=str(body.get("analysis_id") or ""),
            question=str(body.get("question") or ""),
            history=clean_history,
            user_context=ctx,
            mode=str(body.get("mode") or "bom"),
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if result.get("ok"):
        status = 200
    elif result.get("code") == "ai_credit_limit":
        status = 429
    elif result.get("code") == "ai_credits_unavailable":
        status = 503
    else:
        status = 400
    return _json(result, status)


@offload_sync_handler
def monitoring_preferences_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json({
        "ok": True,
        "preferences": monitoring_store.get_user_preferences(
            ctx["workspace_id"], ctx["user_id"], ctx["email"]
        ),
    })


async def monitoring_preferences_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Expected a JSON object."}, 400)
    if "supplier_checks" in body and not isinstance(body["supplier_checks"], bool):
        return _json({"detail": "supplier_checks must be true or false."}, 400)
    if body.get("supplier_checks") is True:
        plan = plan_limits.effective_plan(ctx)
        base_limit = plan.get("monitored_parts_limit")
        workspace_scopes = [
            row for row in get_store().list_monitoring_analyses()
            if str(row.get("workspace_id") or "") == str(ctx["workspace_id"])
        ]
        workspace_scopes = customer_visible_analyses(workspace_scopes, production=is_production_runtime())
        excluded = monitoring_store.unwatched_analysis_ids(ctx["workspace_id"])
        desired_parts = sum(
            max(0, int(row.get("total_parts") or 0))
            for row in grouped_watch_analyses(workspace_scopes)
            if row["is_current"] and str(row.get("analysis_id") or "") not in excluded
        )
        if base_limit is None:
            monitoring_store.set_workspace_monitoring_capacity(ctx["workspace_id"], None)
        else:
            over_limit = max(0, desired_parts - max(0, int(base_limit)))
            if over_limit:
                token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
                try:
                    allocation, allocation_status = subscription_billing_service.request_action(
                        access_token=token,
                        action="allocate_monitored_part_credits",
                        payload={
                            "workspace_id": ctx["workspace_id"],
                            "required_credits": over_limit,
                        },
                        origin=request.headers.get("origin", ""),
                        timeout_seconds=8,
                        internal_context={
                            "user_id": str(ctx["user_id"]),
                            "workspace_id": str(ctx["workspace_id"]),
                        },
                    )
                except subscription_billing_service.SubscriptionBillingError:
                    return _json({"detail": "Monitoring capacity could not be confirmed. Try again shortly."}, 503)
                if allocation_status != 200 or allocation.get("allocated") is not True:
                    return _json({
                        "code": "monitored_parts_limit",
                        "detail": (
                            f"This workspace has {desired_parts:,} component slots to monitor, above the "
                            f"included limit of {int(base_limit):,}. Add monitored-parts capacity or remove analyses "
                            "from monitoring before enabling scheduled checks."
                        ),
                        "required_overage_credits": over_limit,
                    }, 402)
            monitoring_store.set_workspace_monitoring_capacity(
                ctx["workspace_id"],
                max(max(0, int(base_limit)), desired_parts),
            )
    try:
        prefs = monitoring_store.update_user_preferences(
            ctx["workspace_id"],
            ctx["user_id"],
            ctx["email"],
            body if isinstance(body, dict) else {},
        )
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    if body.get("supplier_checks") is False and not any(
        row.get("workspace_id") == ctx["workspace_id"]
        for row in monitoring_store.list_user_preferences(supplier_checks=True)
    ):
        monitoring_store.set_workspace_monitoring_capacity(ctx["workspace_id"], 0)
    return _json({"ok": True, "preferences": prefs})


@offload_sync_handler
def monitoring_slack_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        team_service.require_admin(ctx)
        can_manage = True
    except TeamError:
        can_manage = False
    return _json({
        "ok": True,
        "integration": {
            **monitoring_store.get_workspace_slack_integration(ctx["workspace_id"]),
            "can_manage": can_manage,
        },
    })


async def monitoring_slack_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        team_service.require_admin(ctx)
    except TeamError as exc:
        return _team_error(exc)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return _json({"detail": "enabled must be true or false."}, 400)
    webhook_url = str(body.get("webhook_url") or "").strip()
    clear = body.get("clear") is True
    if clear and webhook_url:
        return _json({"detail": "Clear the saved Slack connection or replace it, not both."}, 400)
    replace_webhook = bool(webhook_url or clear)
    encrypted: str | None = None
    if webhook_url:
        try:
            encrypted = slack_notifications.encrypt_webhook_url(webhook_url)
        except slack_notifications.SlackConfigurationError as exc:
            return _json({"detail": str(exc)}, 400)
    current = monitoring_store.get_workspace_slack_integration(ctx["workspace_id"])
    configured_after = False if clear else (bool(encrypted) or bool(current.get("configured")))
    if body["enabled"] and not configured_after:
        return _json({"detail": "Add a Slack incoming webhook URL before enabling Slack alerts."}, 400)
    if body["enabled"] and not current.get("encryption_ready"):
        return _json({"detail": "Slack webhook encryption is not configured on Cadivor."}, 503)
    try:
        integration = monitoring_store.set_workspace_slack_integration(
            ctx["workspace_id"],
            enabled=bool(body["enabled"]) and not clear,
            webhook_ciphertext=encrypted,
            replace_webhook=replace_webhook,
        )
    except Exception:  # noqa: BLE001
        logging.exception("monitoring_slack_integration_update_failed")
        return _json({"detail": "Slack alerts could not be updated."}, 503)
    return _json({"ok": True, "integration": {**integration, "can_manage": True}})


@offload_sync_handler
def monitoring_alerts_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = (request.query_params.get("analysis_id") or "").strip() or None
    return _json(
        {
            "ok": True,
            "analysis_id": analysis_id,
            "alerts": monitoring_store.list_alerts(
                ctx["workspace_id"], analysis_id=analysis_id
            ),
            "refresh_history": monitoring_store.list_refresh_history(ctx["workspace_id"]),
            "preferences": monitoring_store.get_user_preferences(
                ctx["workspace_id"], ctx["user_id"], ctx["email"]
            ),
        }
    )


async def monitoring_acknowledge_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    alert = monitoring_store.acknowledge_alert(ctx["workspace_id"], str(body.get("alert_id") or ""))
    if not alert:
        return _json({"detail": "Alert not found"}, 404)
    return _json({"ok": True, "alert": alert})


async def monitoring_notify_post(request: Request) -> JSONResponse:
    """Explicit email notification action — never implied by refresh or page GET.

    Requires a specific ``alert_id`` owned by the caller's workspace. Delivery
    still respects preference and ``CADIVOR_MONITORING_EMAIL_ENABLED`` gates.
    """
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    alert_id = str((body or {}).get("alert_id") or "").strip()
    if not alert_id:
        return _json(
            {
                "detail": (
                    "alert_id is required. Refresh never sends email — "
                    "Notify is the explicit delivery action."
                )
            },
            400,
        )
    alerts = monitoring_store.list_alerts(ctx["workspace_id"])
    alert = next((a for a in alerts if str(a.get("id") or "") == alert_id), None)
    if not alert:
        return _json({"detail": "Alert not found"}, 404)
    if alert.get("active") is False or str(alert.get("status") or "").lower() == "inactive":
        return _json({"detail": "Alert is inactive and cannot be notified"}, 409)
    result = monitoring_store.deliver_alert_email(
        ctx["workspace_id"],
        alert,
        user_id=ctx["user_id"],
        recipient_email=ctx["email"],
    )
    return _json({**result, "explicit_notify": True, "alert_id": alert_id})


@offload_sync_handler
def plan_usage_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json({
        "ok": True,
        **plan_limits.usage_snapshot(
            ctx["workspace_id"], ctx, include_ai_credit_history=True
        ),
    })


def _sync_workspace_monitoring_entitlement(
    ctx: dict[str, Any],
    *,
    addon_capacity: int,
) -> None:
    updated = {**ctx, "monitored_parts_addon_capacity": max(0, int(addon_capacity))}
    capacity = plan_limits.effective_plan(updated).get("monitored_parts_limit")
    monitoring_store.set_workspace_monitoring_capacity(
        str(ctx["workspace_id"]),
        None if capacity is None else max(0, int(capacity)),
    )


@offload_sync_handler
def billing_status_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="status",
            origin=request.headers.get("origin", ""),
        )
        if status < 200 or status >= 300:
            raise subscription_billing_service.SubscriptionBillingError("Billing status unavailable")
    except subscription_billing_service.SubscriptionBillingError:
        result = {
            "ok": False,
            "checkout_enabled": False,
            "charges_created": False,
            "has_active_subscription": False,
            "can_manage_billing": False,
            "stripe_mode": "unavailable",
            "plans": [],
            "gap": "Plan billing is temporarily unavailable. Please try again or contact support.",
        }
    result["plan_catalog"] = billing_prep.plan_catalog()
    return _json(result)


async def billing_checkout_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="checkout",
            payload={
                "plan": body.get("plan") or body.get("plan_token") or "",
                "billing_interval": body.get("billing_interval") or "month",
            },
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    if status == 200 and result.get("ok", True):
        await run_in_threadpool(admin_intelligence.record, ctx, "checkout_started")
    return _json(result, status)


@offload_sync_handler
def billing_professional_api_addon_checkout_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="professional_api_addon_checkout",
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


async def billing_monitored_parts_addon_checkout_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    interval = str(body.get("billing_interval") or "").strip().lower()
    if interval not in {"month", "year"}:
        return _json({"detail": "Choose monthly or annual billing."}, 400)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="monitored_parts_addon_checkout",
            payload={"billing_interval": interval},
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    if status == 200 and result.get("addon_added") is True:
        try:
            _sync_workspace_monitoring_entitlement(
                ctx,
                addon_capacity=int(result.get("capacity") or 0),
            )
            supabase_auth.invalidate_account_entitlements(token)
            result["monitoring_capacity_synced"] = True
        except Exception as exc:  # noqa: BLE001
            logging.warning("monitored_parts_capacity_sync_failed exception=%s", type(exc).__name__)
            result["monitoring_capacity_synced"] = False
            result["detail"] = (
                str(result.get("detail") or "Capacity is active.")
                + " The monitoring schedule will refresh its capacity shortly."
            )
    return _json(result, status)


@offload_sync_handler
def billing_monitored_parts_addon_remove_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="monitored_parts_addon_remove",
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    if status == 200 and result.get("addon_removed") is True:
        try:
            _sync_workspace_monitoring_entitlement(ctx, addon_capacity=0)
            supabase_auth.invalidate_account_entitlements(token)
            result["monitoring_capacity_synced"] = True
        except Exception as exc:  # noqa: BLE001
            logging.warning("monitored_parts_capacity_sync_failed exception=%s", type(exc).__name__)
            result["monitoring_capacity_synced"] = False
            result["detail"] = (
                str(result.get("detail") or "Capacity was removed.")
                + " The monitoring schedule will refresh its capacity shortly."
            )
    return _json(result, status)


async def billing_usage_overage_checkout_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    kind = str(body.get("credit_kind") or "").strip()
    payload: dict[str, Any]
    if kind == "bom_analysis":
        payload = {"credit_kind": kind}
    elif kind == "ask_cadivor":
        pack_id = str(body.get("pack_id") or "").strip()
        if pack_id not in {"ask_100", "ask_500", "ask_1500"}:
            return _json({"detail": "Choose a supported Ask Cadivor credit pack."}, 400)
        payload = {"credit_kind": kind, "pack_id": pack_id}
    else:
        return _json({"detail": "Choose a supported usage pack."}, 400)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="usage_overage_checkout",
            payload=payload,
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


def _developer_api_entitled(ctx: dict[str, Any]) -> bool:
    return bool(plan_limits.effective_plan(ctx).get("api_access"))


@offload_sync_handler
def developer_api_keys_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _developer_api_entitled(ctx):
        return _json({"detail": "Developer API access is not active for this account."}, 403)
    try:
        team_service.require_admin(ctx)
        result, status = subscription_billing_service.request_action(
            access_token=ctx["access_token"],
            action="developer_api_keys_list",
            payload={"workspace_id": ctx["workspace_id"]},
            timeout_seconds=8,
            internal_context={
                "user_id": str(ctx["user_id"]),
                "workspace_id": str(ctx["workspace_id"]),
            },
        )
    except TeamError as exc:
        return _team_error(exc)
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Developer API settings are temporarily unavailable."}, 503)
    if status != 200:
        return _json({"detail": result.get("detail") or "Developer API keys could not be loaded."}, status)
    return JSONResponse(
        {"ok": True, "keys": result.get("keys") or []},
        headers={"Cache-Control": "no-store"},
    )


async def developer_api_keys_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _developer_api_entitled(ctx):
        return _json({"detail": "Developer API access is not active for this account."}, 403)
    try:
        team_service.require_admin(ctx)
    except TeamError as exc:
        return _team_error(exc)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    name = " ".join(str(body.get("name") or "").split())
    if not name or len(name) > 80:
        return _json({"detail": "Enter an API key name of 1 to 80 characters."}, 400)
    try:
        result, status = subscription_billing_service.request_action(
            access_token=ctx["access_token"],
            action="developer_api_key_create",
            payload={"workspace_id": ctx["workspace_id"], "name": name},
            origin=request.headers.get("origin", ""),
            timeout_seconds=8,
            internal_context={
                "user_id": str(ctx["user_id"]),
                "workspace_id": str(ctx["workspace_id"]),
            },
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Developer API settings are temporarily unavailable."}, 503)
    if status != 201 or not isinstance(result.get("key"), dict):
        return _json({"detail": result.get("detail") or "API key could not be created."}, status or 503)
    return JSONResponse(
        {"ok": True, "key": result["key"]},
        status_code=201,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@offload_sync_handler
def developer_api_key_delete(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _developer_api_entitled(ctx):
        return _json({"detail": "Developer API access is not active for this account."}, 403)
    try:
        team_service.require_admin(ctx)
    except TeamError as exc:
        return _team_error(exc)
    key_id = str(request.path_params.get("key_id") or "").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=ctx["access_token"],
            action="developer_api_key_revoke",
            payload={"workspace_id": ctx["workspace_id"], "key_id": key_id},
            timeout_seconds=8,
            internal_context={
                "user_id": str(ctx["user_id"]),
                "workspace_id": str(ctx["workspace_id"]),
            },
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Developer API settings are temporarily unavailable."}, 503)
    if status != 200:
        return _json({"detail": result.get("detail") or "API key could not be revoked."}, status)
    return _json({"ok": True, "revoked": True})


def _developer_webhook_admin_context(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return None, denied or _json({"detail": "Unauthorized"}, 401)
    if not _developer_api_entitled(ctx):
        return None, _json({"detail": "Developer API access is not active for this account."}, 403)
    try:
        team_service.require_admin(ctx)
    except TeamError as exc:
        return None, _team_error(exc)
    return ctx, None


async def developer_webhooks_get(request: Request) -> JSONResponse:
    ctx, denied = _developer_webhook_admin_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        store = get_store()
        rows, deliveries = await run_in_threadpool(
            lambda: (
                store.list_developer_webhooks(ctx["workspace_id"]),
                store.list_developer_webhook_deliveries(ctx["workspace_id"], limit=50),
            )
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("developer_webhooks_load_failed exception=%s", type(exc).__name__)
        return _json({"detail": "Webhook settings are temporarily unavailable."}, 503)
    return JSONResponse(
        {
            "ok": True,
            "encryption_configured": developer_webhooks.encryption_key_configured(),
            "allowed_event_types": developer_webhooks.allowed_event_types(),
            "webhooks": [developer_webhooks.public_webhook(row) for row in rows],
            "deliveries": deliveries,
        },
        headers={"Cache-Control": "no-store"},
    )


async def developer_webhooks_post(request: Request) -> JSONResponse:
    ctx, denied = _developer_webhook_admin_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not developer_webhooks.encryption_key_configured():
        return _json({"detail": "Webhook encryption is not configured on the Cadivor API service."}, 503)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    try:
        prepared, signing_secret = developer_webhooks.prepare_webhook(
            workspace_id=ctx["workspace_id"],
            created_by=ctx["user_id"],
            name=str(body.get("name") or ""),
            url=str(body.get("url") or ""),
            event_types=body.get("event_types"),
        )
    except developer_webhooks.DeveloperWebhookError as exc:
        return _json({"detail": str(exc)}, 400 if "not configured" not in str(exc).lower() else 503)
    try:
        saved = await run_in_threadpool(get_store().create_developer_webhook, prepared)
    except Exception as exc:  # noqa: BLE001
        logging.warning("developer_webhook_create_failed exception=%s", type(exc).__name__)
        return _json({"detail": "Webhook could not be saved."}, 503)
    return JSONResponse(
        {"ok": True, "webhook": developer_webhooks.public_webhook(saved), "signing_secret": signing_secret},
        status_code=201,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


async def developer_webhook_delete(request: Request) -> JSONResponse:
    ctx, denied = _developer_webhook_admin_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    webhook_id = str(request.path_params.get("webhook_id") or "").strip()
    try:
        removed = await run_in_threadpool(
            get_store().delete_developer_webhook, ctx["workspace_id"], webhook_id
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("developer_webhook_delete_failed exception=%s", type(exc).__name__)
        return _json({"detail": "Webhook could not be removed."}, 503)
    if not removed:
        return _json({"detail": "Webhook not found."}, 404)
    return _json({"ok": True, "removed": True})


async def developer_webhook_test_post(request: Request) -> JSONResponse:
    ctx, denied = _developer_webhook_admin_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    webhook_id = str(request.path_params.get("webhook_id") or "").strip()
    store = get_store()
    try:
        hook = await run_in_threadpool(
            store.get_developer_webhook, ctx["workspace_id"], webhook_id
        )
        if not hook or hook.get("active") is not True:
            return _json({"detail": "Webhook not found."}, 404)
        queued = await run_in_threadpool(
            developer_webhooks.queue_event,
            store,
            workspace_id=ctx["workspace_id"],
            webhook_id=webhook_id,
            event_type="webhook.test",
            data={"message": "Cadivor webhook test delivery."},
        )
        if not queued.get("queued"):
            return _json({"detail": "The test delivery could not be queued."}, 409)
        delivery_counts = await run_in_threadpool(
            developer_webhooks.dispatch_due, store,
            workspace_id=ctx["workspace_id"], webhook_id=webhook_id, limit=20,
        )
        delivery = await run_in_threadpool(
            store.get_developer_webhook_delivery,
            ctx["workspace_id"], webhook_id, queued["event_id"],
        )
    except developer_webhooks.DeveloperWebhookError as exc:
        return _json({"detail": str(exc)}, 400)
    except Exception as exc:  # noqa: BLE001
        logging.warning("developer_webhook_test_failed exception=%s", type(exc).__name__)
        return _json({"detail": "Webhook test could not be delivered."}, 503)
    return _json({
        "ok": True,
        "delivery": delivery or {},
        "dispatch": delivery_counts,
    })


@offload_sync_handler
def _developer_api_key_context(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    authorization = str(request.headers.get("authorization") or "")
    candidate = authorization.removeprefix("Bearer ").strip() if authorization.startswith("Bearer ") else ""
    api_key = candidate or str(request.headers.get("x-api-key") or "").strip()
    if not api_key or not api_key.startswith("cdv_live_"):
        return None, _json({"detail": "A valid Cadivor API key is required."}, 401)
    denied = _security_limit_response(
        "developer-ip", "ip:" + security_limits.client_address(request), 1200, 60
    )
    if denied is not None:
        return None, denied
    try:
        result, status = subscription_billing_service.request_public_action(
            action="developer_api_key_resolve",
            payload={"api_key": api_key},
            timeout_seconds=5,
        )
    except subscription_billing_service.SubscriptionBillingError:
        return None, _json({"detail": "Developer API authentication is temporarily unavailable."}, 503)
    if status != 200 or result.get("ok") is not True:
        code = status if status in {401, 403} else 503
        return None, _json({"detail": result.get("detail") or "API key could not be verified."}, code)
    user_id = str(result.get("user_id") or "").strip()
    workspace_id = str(result.get("workspace_id") or "").strip()
    key_id = str(result.get("key_id") or "").strip()
    if not user_id or not workspace_id or not key_id:
        return None, _json({"detail": "API key could not be verified."}, 401)
    try:
        membership = get_auth_store().membership_for_user_workspace(user_id, workspace_id)
    except Exception:  # noqa: BLE001
        return None, _json({"detail": "Workspace access could not be checked."}, 503)
    if not membership:
        return None, _json({"detail": "This API key no longer has active workspace access."}, 403)
    denied = _security_limit_response("developer-key", "key:" + key_id, 180, 60)
    if denied is not None:
        return None, denied
    if _throttled(request, "developer-api", limit=180, window=60, identity=key_id):
        return None, _json({"detail": "API request rate limit reached. Retry shortly."}, 429)
    credits = result.get("usage_credits")
    ctx: dict[str, Any] = {
        "user_id": user_id,
        "workspace_id": workspace_id,
        "key_id": key_id,
        "plan": str(result.get("plan") or "Subscription inactive"),
        "pricing_version": "option_b" if result.get("pricing_version") == "option_b" else "legacy",
        "trial_status": result.get("trial_status"),
        "api_access_addon_active": result.get("api_access_addon_active") is True,
        "monitored_parts_addon_capacity": (
            max(0, min(100_000, int(result.get("monitored_parts_addon_capacity") or 0)))
            if isinstance(result.get("monitored_parts_addon_capacity", 0), (int, float))
            and not isinstance(result.get("monitored_parts_addon_capacity", 0), bool)
            else 0
        ),
        "usage_credits": credits if isinstance(credits, dict) else {},
    }
    ctx["entitlement_overrides"] = plan_limits.account_feature_overrides(user_id)
    monthly_limit = plan_limits.effective_plan(ctx).get("api_calls_per_month")
    if isinstance(monthly_limit, int) and monthly_limit > 0:
        from apps.api import developer_api_usage
        try:
            allowed = developer_api_usage.consume(workspace_id, monthly_limit)
        except developer_api_usage.UsageUnavailable:
            return None, _json({"detail": "API usage metering is temporarily unavailable."}, 503)
        if not allowed:
            return None, _json({"code": "monthly_api_limit", "detail": "Monthly API request allowance reached. It resets at the start of the next UTC month."}, 429)
    return ctx, None


async def developer_api_reports_get(request: Request) -> JSONResponse:
    ctx, denied = await _developer_api_key_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        limit = int(request.query_params.get("limit") or 25)
    except ValueError:
        limit = 25
    if limit < 1 or limit > 100:
        return _json({"detail": "limit must be between 1 and 100."}, 400)
    try:
        offset = int(request.query_params.get("offset") or 0)
    except ValueError:
        offset = 0
    if offset < 0 or offset > 100_000:
        return _json({"detail": "offset must be between 0 and 100000."}, 400)
    try:
        rows = customer_visible_analyses(
            list_reports(workspace_id=ctx["workspace_id"]),
            production=is_production_runtime(),
        )
    except PersistenceNotConfiguredError:
        return _json({"detail": "Report storage is unavailable."}, 503)
    summaries = [
        {
            key: row.get(key)
            for key in (
                "id", "analysis_id", "created_at", "project_name", "bom_name",
                "revision", "total_parts", "health_score", "health_status",
                "high_risk_count", "medium_risk_count", "low_risk_count", "mode",
            )
            if key in row
        }
        for row in rows[offset : offset + limit]
    ]
    next_offset = offset + len(summaries)
    return _json({
        "ok": True,
        "reports": summaries,
        "limit": limit,
        "offset": offset,
        "total": len(rows),
        "next_offset": next_offset if next_offset < len(rows) else None,
    })


async def developer_api_report_get(request: Request) -> JSONResponse:
    ctx, denied = await _developer_api_key_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = str(request.path_params.get("analysis_id") or "").strip()
    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except (WorkspaceAccessError, PersistenceNotConfiguredError):
        report = None
    if not report:
        return _json({"detail": "Report not found."}, 404)
    return JSONResponse(
        {"ok": True, "report": annotate_report_parts(report)},
        headers={"Cache-Control": "no-store"},
    )


async def developer_api_release_gate_get(request: Request) -> JSONResponse:
    """Return an advisory release review for one saved report and its decisions."""
    ctx, denied = await _developer_api_key_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    analysis_id = str(request.path_params.get("analysis_id") or "").strip()
    if not analysis_id or len(analysis_id) > 160:
        return _json({"detail": "A valid saved analysis_id is required."}, 400)

    try:
        report = _get_visible_report(analysis_id, workspace_id=ctx["workspace_id"])
    except PersistenceNotConfiguredError:
        return _json({"detail": "Report storage is unavailable."}, 503)
    except WorkspaceAccessError:
        report = None
    if not report:
        return _json({"detail": "Report not found."}, 404)

    try:
        from src.normalizer import normalize_part_number

        report = annotate_report_parts(report)
        store = get_store()
        records = await run_in_threadpool(
            store.list_decision_records,
            workspace_id=ctx["workspace_id"],
            analysis_id=analysis_id,
        )
        approvals_by_record: dict[str, list[str]] = {}
        for approval_status in ("pending", "approved", "rejected"):
            approvals = await run_in_threadpool(
                store.list_decision_record_approvers,
                workspace_id=ctx["workspace_id"],
                status=approval_status,
            )
            for approval in approvals:
                record_id = str(approval.get("decision_record_id") or "").strip()
                if record_id:
                    statuses = approvals_by_record.setdefault(record_id, [])
                    status = str(approval.get("status") or approval_status).strip().lower()
                    if status and status not in statuses:
                        statuses.append(status)
    except PersistenceNotConfiguredError:
        return _json({"detail": "Decision storage is unavailable."}, 503)
    except Exception as exc:  # noqa: BLE001
        logging.warning("developer_api_release_gate_failed exception=%s", type(exc).__name__)
        return _json({"detail": "Release review is temporarily unavailable."}, 503)

    def normalized_mpn(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            return str(normalize_part_number(text) or "").casefold()
        except Exception:  # noqa: BLE001
            return text.casefold()

    records_by_source_part: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        source_part_key = normalized_mpn(record.get("part_a"))
        if not source_part_key:
            continue
        record_id = str(record.get("id") or record.get("decision_id") or "").strip()
        records_by_source_part.setdefault(source_part_key, []).append({
            "id": record_id,
            "decision": str(record.get("decision") or ""),
            "decision_label": str(record.get("decision_label") or ""),
            "reviewer": str(record.get("reviewer") or ""),
            "created_at": record.get("created_at"),
            "validation_checks": [
                str(item) for item in (record.get("validation_checks") or [])
                if isinstance(item, str)
            ],
            "follow_up_action": str(record.get("follow_up_action") or ""),
            "follow_up_owner": str(record.get("follow_up_owner") or ""),
            "follow_up_due_date": record.get("follow_up_due_date"),
            "approver_statuses": approvals_by_record.get(record_id, []),
        })

    review_findings: list[dict[str, Any]] = []
    missing_decisions: list[dict[str, Any]] = []
    pending_approval_record_ids: set[str] = set()
    for part in report.get("parts") or []:
        if not isinstance(part, dict):
            continue
        risk_level = str(part.get("risk_level") or part.get("Risk Level") or "Needs verification").strip()
        normalized_risk = risk_level.casefold()
        if normalized_risk not in {"high", "critical", "needs verification", "unknown", "not assessed"}:
            continue
        mpn = ""
        for key in (
            "manufacturer_part_number", "Manufacturer Part Number", "MPN", "mpn",
            "Mfr Part Number", "Mfr. Part Number", "Part Number", "part_number",
        ):
            value = part.get(key)
            if value is not None and str(value).strip():
                mpn = str(value).strip()
                break
        part_records = records_by_source_part.get(normalized_mpn(mpn), []) if mpn else []
        if not part_records:
            missing_decisions.append({
                "mpn": mpn or None,
                "risk_level": risk_level,
                "reason": "No decision record is linked to this part in the selected saved report.",
            })
        for record in part_records:
            if "pending" in record["approver_statuses"] and record["id"]:
                pending_approval_record_ids.add(record["id"])
        review_findings.append({
            "mpn": mpn or None,
            "manufacturer": str(part.get("manufacturer") or part.get("Manufacturer") or ""),
            "risk_level": risk_level,
            "risk_reasons": [
                str(item) for item in (part.get("risk_reasons") or [])
                if isinstance(item, str)
            ],
            "decision_records": part_records,
            "decision_record_missing": not bool(part_records),
        })

    needs_verification_count = sum(
        1 for finding in review_findings
        if str(finding.get("risk_level") or "").casefold() in {"needs verification", "unknown", "not assessed"}
    )
    status = "review_required" if review_findings else "no_high_or_unverified_findings"
    return _json({
        "ok": True,
        "analysis_id": analysis_id,
        "status": status,
        "advisory_only": True,
        "release_authorized": False,
        "report": {
            "project_name": report.get("project_name"),
            "bom_name": report.get("bom_name") or report.get("filename"),
            "revision": report.get("revision"),
            "created_at": report.get("created_at"),
            "mode": report.get("mode"),
            "total_parts": report.get("total_parts") or len(report.get("parts") or []),
        },
        "summary": {
            "high_risk_count": report.get("high_risk_count", 0),
            "medium_risk_count": report.get("medium_risk_count", 0),
            "needs_verification_count": needs_verification_count,
            "review_finding_count": len(review_findings),
            "missing_decision_record_count": len(missing_decisions),
            "pending_approval_record_count": len(pending_approval_record_ids),
        },
        "review_findings": review_findings,
        "missing_decision_records": missing_decisions,
        "data_note": (
            "This check uses the selected saved report and its linked decision records. "
            "It does not refresh supplier data, block an Altium export, or authorize product release."
        ),
    }, 200)


@offload_sync_handler
def billing_portal_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        result, status = subscription_billing_service.request_action(
            access_token=token,
            action="portal",
            origin=request.headers.get("origin", ""),
        )
    except subscription_billing_service.SubscriptionBillingError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


async def billing_checkout_prep_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    result = billing_prep.prepare_checkout_intent(
        workspace_id=ctx["workspace_id"],
        plan_token=str(body.get("plan") or body.get("plan_token") or ""),
        user_id=ctx["user_id"],
    )
    status = 200 if result.get("ok") else 409
    return _json(result, status)


@offload_sync_handler
def billing_public_catalog_get(request: Request) -> JSONResponse:
    """Expose only public plan prices for the marketing pricing page."""
    try:
        result, status = subscription_billing_service.request_public_catalog()
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"ok": False, "detail": "Pricing is temporarily unavailable."}, 503)
    if status < 200 or status >= 300 or result.get("ok") is not True:
        return _json({"ok": False, "detail": "Pricing is temporarily unavailable."}, 503)

    raw_plans = result.get("plans")
    if not isinstance(raw_plans, list):
        return _json({"ok": False, "detail": "Pricing is temporarily unavailable."}, 503)
    plans = []
    for value in raw_plans:
        if not isinstance(value, dict):
            continue
        annual = value.get("annual") if isinstance(value.get("annual"), dict) else {}
        from src.plans import apply_option_b_capacity, get_plan
        name = str(value.get("name") or "")
        feature_plan = apply_option_b_capacity(get_plan(name)) if name in {"Starter", "Professional", "Business"} else {}
        plans.append(
            {
                "name": str(value.get("name") or ""),
                "token": str(value.get("token") or ""),
                "max_parts_per_bom": feature_plan.get("max_parts_per_bom"),
                "monthly_bom_limit": feature_plan.get("monthly_bom_limit"),
                "enabled": value.get("enabled") is True,
                "amount": value.get("amount") if isinstance(value.get("amount"), int) else None,
                "currency": str(value.get("currency") or ""),
                "interval": str(value.get("interval") or ""),
                "annual": {
                    "enabled": annual.get("enabled") is True,
                    "amount": annual.get("amount") if isinstance(annual.get("amount"), int) else None,
                    "currency": str(annual.get("currency") or ""),
                    "interval": str(annual.get("interval") or ""),
                    "discount_percent": annual.get("discount_percent")
                    if isinstance(annual.get("discount_percent"), (int, float))
                    else None,
                },
            }
        )
    response = _json({"ok": True, "plans": plans}, 200)
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@offload_sync_handler
def billing_public_addons_catalog_get(request: Request) -> JSONResponse:
    """Expose configured add-on amounts without Stripe identifiers."""
    try:
        result, status = subscription_billing_service.request_public_action(
            action="addons_catalog"
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"ok": False, "detail": "Usage pack pricing is temporarily unavailable."}, 503)
    if status < 200 or status >= 300 or result.get("ok") is not True:
        return _json({"ok": False, "detail": "Usage pack pricing is temporarily unavailable."}, 503)

    raw_addons = result.get("addons") if isinstance(result.get("addons"), dict) else {}
    addons: dict[str, dict[str, Any]] = {}
    analysis = raw_addons.get("bom_analysis") if isinstance(raw_addons.get("bom_analysis"), dict) else {}
    analysis_amount = analysis.get("amount")
    analysis_credits = analysis.get("credits")
    addons["bom_analysis"] = {
        "enabled": analysis.get("enabled") is True,
        "amount": analysis_amount if isinstance(analysis_amount, int) and not isinstance(analysis_amount, bool) else None,
        "currency": str(analysis.get("currency") or "").lower(),
        "credits": analysis_credits if isinstance(analysis_credits, int) and not isinstance(analysis_credits, bool) and analysis_credits > 0 else None,
        "interval": "one_time",
    }
    monitored = raw_addons.get("monitored_parts") if isinstance(raw_addons.get("monitored_parts"), dict) else {}
    monitored_capacity = monitored.get("capacity")
    addons["monitored_parts"] = {
        "enabled": monitored.get("enabled") is True,
        "capacity": monitored_capacity if isinstance(monitored_capacity, int) and not isinstance(monitored_capacity, bool) and monitored_capacity > 0 else None,
        "monthly": monitored.get("monthly") if isinstance(monitored.get("monthly"), dict) else {},
        "annual": monitored.get("annual") if isinstance(monitored.get("annual"), dict) else {},
    }
    response = _json({"ok": True, "addons": addons}, 200)
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@offload_sync_handler
def one_time_report_status_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        result, status = one_time_report_service.request_action(
            access_token=request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
            action="status",
        )
    except one_time_report_service.OneTimeReportServiceError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


@offload_sync_handler
def one_time_report_checkout_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        result, status = one_time_report_service.request_action(
            access_token=request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
            action="checkout",
            payload={"tier": request.query_params.get("tier", "standard")},
        )
    except one_time_report_service.OneTimeReportServiceError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


@offload_sync_handler
def one_time_report_refund_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        result, status = one_time_report_service.request_action(
            access_token=_bearer_token(request), action="refund",
            payload={"order_id": str(request.path_params["order_id"])},
        )
    except one_time_report_service.OneTimeReportServiceError as exc:
        return _json({"ok": False, "detail": str(exc)}, 503)
    return _json(result, status)


async def admin_report_pricing_provision_post(request: Request) -> JSONResponse:
    from apps.api.supplier_admin import _is_super_admin
    ctx, denied = await _auth_context_async(request, enforce_maintenance=False)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _use_supabase_auth() or ctx.get("platform_role") != "admin":
        return _json({"detail": "Super-admin access is required."}, 403)
    try:
        supabase_auth.require_admin_assurance(_bearer_token(request))
        if not await run_in_threadpool(_is_super_admin, ctx.get("user_id")):
            return _json({"detail": "Super-admin access is required."}, 403)
        result, status = await run_in_threadpool(partial(
            one_time_report_service.request_action, access_token=_bearer_token(request),
            action="admin_provision", timeout_seconds=60,
        ))
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("report_price_provision_failed")
        return _json({"detail": "Price provisioning could not be completed."}, 503)
    return _json(result, status)


@offload_sync_handler
def connectors_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json(connectors.connector_status_payload())


def _subscription_billing_readiness(
    *, access_token: str, origin: str = ""
) -> dict[str, Any]:
    """Report readiness from the Stripe integration the app actually uses.

    ``billing_prep`` only describes the unused migration checkout prototype.
    Settings plan changes and the billing portal route through the Supabase
    ``subscription-checkout`` Edge Function, so readiness must probe that path.
    """
    try:
        result, status_code = subscription_billing_service.request_action(
            access_token=access_token,
            action="status",
            origin=origin,
        )
    except subscription_billing_service.SubscriptionBillingError:
        return {
            "status": "unknown",
            "enabled": False,
            "gap": "Stripe billing status could not be reached.",
        }

    if status_code < 200 or status_code >= 300 or result.get("ok") is not True:
        return {
            "status": "unknown",
            "enabled": False,
            "gap": "Stripe billing status could not be verified.",
        }

    checkout_enabled = result.get("checkout_enabled") is True
    can_manage_billing = result.get("can_manage_billing") is True
    status = (
        "ready"
        if checkout_enabled
        else "partial"
        if can_manage_billing
        else "not_connected"
    )
    enabled_plans = sum(
        1
        for plan in (result.get("plans") or [])
        if isinstance(plan, dict) and plan.get("enabled") is True
    )
    return {
        "status": status,
        "enabled": checkout_enabled,
        "stripe_mode": result.get("stripe_mode"),
        "enabled_plan_count": enabled_plans,
        "can_manage_billing": can_manage_billing,
        "gap": None if checkout_enabled else result.get("gap"),
    }


@offload_sync_handler
def service_readiness_get(request: Request) -> JSONResponse:
    """Authenticated readiness for Settings: email, scheduler, connectors, billing.

    Status values reflect operational capability, not enable flags alone.
    Does not infer monitoring-email state from billing or plan-usage payloads.
    """
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        connector_payload = connectors.connector_status_payload()
        email = monitoring_store.monitoring_email_readiness()
        scheduler = monitoring_scheduler.scheduler_readiness()
        billing = _subscription_billing_readiness(
            access_token=request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
            origin=request.headers.get("origin", ""),
        )
        # File workflows must not imply live design-tool/vendor readiness.
        live_ready_count = int(
            connector_payload.get("live_ready_count")
            or connector_payload.get("ready_count")
            or 0
        )
        blocked_count = int(connector_payload.get("blocked_count") or 0)
        file_workflow_count = int(connector_payload.get("file_workflow_count") or 0)
        connector_status = str(connector_payload.get("live_status") or "not_connected")
        if connector_status not in {"ready", "partial", "not_connected", "unknown"}:
            if live_ready_count > 0 and blocked_count == 0:
                connector_status = "ready"
            elif live_ready_count > 0:
                connector_status = "partial"
            else:
                connector_status = "not_connected"
        return _json(
            {
                "ok": True,
                "monitoring_email": email,
                "scheduler": scheduler,
                "connectors": {
                    "status": connector_status,
                    "ready_count": live_ready_count,
                    "live_ready_count": live_ready_count,
                    "file_workflow_count": file_workflow_count,
                    "blocked_count": blocked_count,
                    "configured_unverified_count": int(
                        connector_payload.get("configured_unverified_count") or 0
                    ),
                    "connectors": connector_payload.get("connectors") or [],
                    "gap": connector_payload.get("gap"),
                },
                "billing_checkout": billing,
            }
        )
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).exception(
            "service_readiness_get failed: %s", type(exc).__name__
        )
        return _json(
            {
                "ok": False,
                "detail": "Service readiness could not be determined.",
                "monitoring_email": {"status": "unknown"},
                "scheduler": {"status": "unknown"},
                "connectors": {"status": "unknown"},
                "billing_checkout": {"status": "unknown"},
            },
            503,
        )


async def connectors_sync_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    connector_id = str(body.get("connector_id") or "plm.generic_bom_csv")
    rows = body.get("rows") if isinstance(body.get("rows"), list) else []
    result = connectors.sync_generic_bom_csv(rows, connector_id=connector_id)
    payload = {
        "ok": result.ok,
        "connector_id": result.connector_id,
        "mode": result.mode,
        "records": result.records,
        "gap": result.gap,
        "ran_at": result.ran_at,
        "workspace_id": ctx["workspace_id"],
    }
    return _json(payload, 200 if result.ok else 400)


@offload_sync_handler
def compliance_pack_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    pack_type = request.path_params.get("pack_type") or "rohs"
    analysis_id = request.query_params.get("analysis_id") or None
    try:
        report = migration_tools._require_analysis(analysis_id, workspace_id=ctx["workspace_id"])
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    if pack_type == "audit":
        return _json(compliance_packs.export_audit_bundle(report))
    return _json(compliance_packs.build_pack(report, pack_type))


def _visitor_header(request: Request) -> str:
    """Cloudflare Worker signed identity for anonymous public-audit rate limits."""
    for name, value in request.headers.items():
        if str(name).lower() == "x-cadivor-visitor":
            return str(value or "")
    return ""


@offload_sync_handler
def public_bom_stress_status(request: Request) -> JSONResponse:
    """Feature flag for the marketing free audit; optional bearer for QA verify.

    ``qa_verified`` is set only after server-side allowlist + confirmed-email
    checks. Query/body/client QA flags are ignored.
    """
    from src.public_bom_stress_test import (
        MAX_BYTES,
        MAX_ROWS,
        PREVIEW_ROWS,
        daily_enriched_row_limit,
        enabled,
        resolve_qa_session,
        turnstile_enabled,
    )

    # Never trust client qa flags — only Authorization → resolve_qa_session.
    qa = resolve_qa_session(_bearer_token(request) or None)
    return _json(
        {
            "ok": True,
            "enabled": bool(enabled()),
            "preview_rows": PREVIEW_ROWS,
            "max_rows": MAX_ROWS,
            "max_bytes": MAX_BYTES,
            "turnstile_required": bool(turnstile_enabled()),
            "qa_verified": bool(qa),
            "daily_enriched_row_limit": int(daily_enriched_row_limit()),
        }
    )


async def public_bom_stress_audit(request: Request) -> JSONResponse:
    """Check the small BOM and reveal only its top-five ranked preview."""
    from src.public_bom_stress_test import (
        MAX_BYTES,
        PUBLIC_BOM_BUDGET_MESSAGE,
        PUBLIC_BOM_LIMIT_MESSAGE,
        StressTestError,
        enabled,
        run_audit,
    )

    if not enabled():
        return _json(
            {"detail": "The free BOM stress test is being prepared. Please check back soon."},
            503,
        )
    try:
        form = await request.form(max_files=1, max_fields=12)
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid multipart upload."}, 400)
    upload = form.get("file")
    if upload is None or not callable(getattr(upload, "read", None)):
        return _json({"detail": "Missing file"}, 400)
    filename = str(getattr(upload, "filename", None) or "bom.csv")
    payload = await upload.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        return _json({"detail": "Upload a CSV or XLSX BOM smaller than 1 MB."}, 413)
    # Never authorize from client qa/email flags — only optional bearer for QA allowlist.
    turnstile_token = str(
        form.get("cf-turnstile-response")
        or form.get("turnstile_token")
        or ""
    ).strip() or None
    access_token = _bearer_token(request) or None
    remoteip = None
    forwarded = (request.headers.get("cf-connecting-ip") or "").strip()
    if forwarded:
        remoteip = forwarded.split(",")[0].strip()
    try:
        from functools import partial

        report = await run_in_threadpool(
            partial(
                run_audit,
                turnstile_token=turnstile_token,
                access_token=access_token,
                remoteip=remoteip,
            ),
            filename,
            payload,
            _visitor_header(request),
        )
    except StressTestError as exc:
        detail = str(exc)
        if detail in {PUBLIC_BOM_LIMIT_MESSAGE, PUBLIC_BOM_BUDGET_MESSAGE}:
            status = 429
        else:
            status = 400
        return _json({"detail": detail}, status)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_audit_failed")
        return _json({"detail": "The audit could not be completed. Please try later."}, 503)
    return _json({"ok": True, **report})


async def public_bom_stress_lead(request: Request) -> JSONResponse:
    """Capture email + send verification link for the locked remaining rows."""
    from src.public_bom_stress_test import (
        StressTestError,
        enabled,
        lead_source_from_query,
        request_full_report,
    )

    if not enabled():
        return _json(
            {"detail": "The free BOM stress test is being prepared. Please check back soon."},
            503,
        )
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    if not body.get("accepted_terms"):
        return _json(
            {"detail": "Accept the Terms of Service and Privacy Policy to continue."},
            400,
        )
    report_id = str(body.get("report_id") or "").strip()
    email = str(body.get("email") or "").strip()
    if not report_id or not email:
        return _json({"detail": "Report id and email are required."}, 400)
    try:
        email = await run_in_threadpool(supabase_auth.require_work_email, email)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    source = str(body.get("source") or "").strip()
    if not source:
        source = lead_source_from_query(request.query_params)
    try:
        address, verification_sent = await run_in_threadpool(
            request_full_report,
            report_id,
            email,
            _visitor_header(request),
            source=source,
        )
    except StressTestError as exc:
        return _json({"detail": str(exc)}, 400)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_lead_failed")
        return _json({"detail": "Could not send the verification link. Please try again later."}, 503)
    return _json(
        {"ok": True, "email": address, "verification_sent": bool(verification_sent)}
    )


async def public_bom_stress_share_post(request: Request) -> JSONResponse:
    """Create a read-only aggregate share after verifying the audit visitor."""
    from src.public_bom_stress_test import StressTestError, create_summary_share, enabled

    if not enabled():
        return _json({"detail": "The public audit is temporarily unavailable."}, 503)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    report_id = str(body.get("report_id") or "").strip()
    if not report_id:
        return _json({"detail": "Audit id is required."}, 400)
    try:
        share = await run_in_threadpool(
            create_summary_share, report_id, _visitor_header(request)
        )
    except StressTestError as exc:
        return _json({"detail": str(exc)}, 404)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_share_create_failed")
        return _json({"detail": "Could not create a share link."}, 503)
    return JSONResponse(
        {"ok": True, **share}, headers={"Cache-Control": "no-store"}
    )


async def public_bom_stress_share_get(request: Request) -> JSONResponse:
    """Return a sanitized audit summary for a non-expired share token."""
    from src.public_bom_stress_test import get_shared_summary

    token = str(request.path_params.get("token") or "").strip()
    try:
        summary = await run_in_threadpool(get_shared_summary, token)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_share_resolve_failed")
        return _json({"detail": "Shared audit summary unavailable."}, 503)
    if not summary:
        return _json({"detail": "This audit share link is invalid or expired."}, 404)
    return JSONResponse(
        {"ok": True, "summary": summary}, headers={"Cache-Control": "no-store"}
    )


async def public_contact_post(request: Request) -> JSONResponse:
    """Persist a public contact/demo/student request and notify Cadivor."""
    throttle_identity = request.client.host if request.client else "unknown"
    signed_visitor = _visitor_header(request)
    if signed_visitor:
        try:
            from src.public_bom_stress_test import visitor_hash

            throttle_identity = visitor_hash(signed_visitor)
        except Exception:  # noqa: BLE001
            return _json({"detail": "Refresh the page and try again."}, 403)
    if _throttled(
        request,
        "public-contact",
        limit=5,
        window=600,
        identity=throttle_identity,
    ):
        return _json({"detail": "Too many requests. Please try again later."}, 429)

    try:
        content_length = int(request.headers.get("content-length") or "0")
    except ValueError:
        return _json({"detail": "Invalid request size."}, 400)
    if content_length > 16_384:
        return _json({"detail": "Request is too large."}, 413)
    raw = await request.body()
    if len(raw) > 16_384:
        return _json({"detail": "Request is too large."}, 413)
    try:
        body = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _json({"detail": "Invalid JSON."}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request."}, 400)

    # Quietly accept honeypot hits so automated form fillers do not learn the
    # spam rule. The visitor still gets the standard confirmation state.
    if str(body.get("website") or "").strip():
        return _json({"ok": True, "received": True, "notification_status": "sent"}, 201)

    def field(name: str, limit: int, *, required: bool = False) -> str:
        value = str(body.get(name) or "").strip()
        if len(value) > limit:
            raise ValueError(f"{name}_too_long")
        if required and not value:
            raise ValueError(f"{name}_required")
        return value

    try:
        name = field("name", 120, required=True)
        email = field("email", 254, required=True).lower()
        company = field("company", 160)
        role = field("role", 120)
        team_size = field("team_size", 40)
        bom_volume = field("bom_volume", 60)
        plan_interest = field("plan_interest", 80)
        message = field("message", 4000, required=True)
        source = field("source", 80) or "marketing-site"
    except ValueError as exc:
        reason = str(exc)
        return _json({"detail": reason.replace("_", " ").capitalize() + "."}, 400)

    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return _json({"detail": "Enter a valid email address."}, 400)
    consent = body.get("consent")
    if consent is not True and str(consent or "").strip().lower() not in {"true", "on", "1"}:
        return _json(
            {"detail": "Please allow Cadivor to use these details to respond to your request."},
            400,
        )

    from src.email_routing import normalize_intent

    topic = normalize_intent(str(body.get("topic") or "general"))
    utm = sanitize_marketing_attribution(body.get("utm"))
    fields = {
        "name": name,
        "email": email,
        "company": company,
        "role": role,
        "team_size": team_size,
        "bom_volume": bom_volume,
        "plan_interest": plan_interest,
        "topic": topic,
        "message": message,
        "source": source,
        "utm": utm,
    }

    try:
        lead = await run_in_threadpool(marketing_leads.create_submission, fields)
    except PersistenceNotConfiguredError:
        return _json({"detail": "Contact requests are temporarily unavailable."}, 503)
    except marketing_leads.MarketingLeadError:
        logging.exception("public_contact_persistence_failed")
        return _json({"detail": "Contact requests are temporarily unavailable."}, 503)

    notification_status = "sent"
    try:
        from src.email_delivery import email_delivery_configured

        if not email_delivery_configured():
            notification_status = "not_configured"
        else:
            await run_in_threadpool(marketing_leads.send_contact_notification, lead)
    except Exception:  # noqa: BLE001
        notification_status = "failed"
        logging.warning("public_contact_notification_failed")
    try:
        await run_in_threadpool(
            marketing_leads.update_notification, str(lead["id"]), notification_status
        )
    except Exception:  # noqa: BLE001
        # The lead is already durable. Keep the user-facing success truthful
        # while allowing the team to find rows whose status is still pending.
        logging.warning("public_contact_notification_status_update_failed")

    status_code = 201 if notification_status == "sent" else 202
    return _json(
        {
            "ok": True,
            "received": True,
            "notification_status": notification_status,
        },
        status_code,
    )


async def public_marketing_analytics_post(request: Request) -> JSONResponse:
    """Store allowlisted first-party events without PII or BOM data."""
    throttle_identity = request.client.host if request.client else "unknown"
    signed_visitor = _visitor_header(request)
    if signed_visitor:
        try:
            from src.public_bom_stress_test import visitor_hash

            throttle_identity = visitor_hash(signed_visitor)
        except Exception:  # noqa: BLE001
            return _json({"ok": True, "accepted": False}, 202)
    if _throttled(
        request,
        "public-marketing-analytics",
        limit=180,
        window=60,
        identity=throttle_identity,
    ):
        return _json({"ok": True, "accepted": False}, 202)
    try:
        content_length = int(request.headers.get("content-length") or "0")
    except ValueError:
        return _json({"detail": "Invalid request size."}, 400)
    if content_length > 4096:
        return _json({"detail": "Request is too large."}, 413)
    raw = await request.body()
    if len(raw) > 4096:
        return _json({"detail": "Request is too large."}, 413)
    try:
        body = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _json({"detail": "Invalid JSON."}, 400)
    if marketing_analytics.validate_event(body) is None:
        return _json({"detail": "Unsupported or invalid analytics event."}, 400)
    try:
        await run_in_threadpool(marketing_analytics.record_event, body)
    except PersistenceNotConfiguredError:
        logging.warning("marketing_analytics_storage_unavailable")
        return _json({"ok": False, "accepted": False}, 202)
    except marketing_analytics.MarketingAnalyticsError:
        logging.warning("marketing_analytics_event_not_stored")
        return _json({"ok": False, "accepted": False}, 202)
    return _json({"ok": True, "accepted": True}, 202)


async def marketing_analytics_admin_get(request: Request) -> JSONResponse:
    """Show aggregated funnel counts to verified platform admins only."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        days = int(request.query_params.get("days") or 30)
    except ValueError:
        days = 30
    try:
        return _json(await run_in_threadpool(marketing_analytics.get_store().summary, days))
    except PersistenceNotConfiguredError:
        return _json({"detail": "Marketing analytics storage is not configured."}, 503)
    except Exception:  # noqa: BLE001
        logging.exception("marketing_analytics_summary_failed")
        return _json({"detail": "Marketing analytics summary is unavailable."}, 503)


async def public_bom_audit_completions_admin_get(request: Request) -> JSONResponse:
    """List emails only for non-QA free audits completed after email verification."""
    from src.public_bom_stress_test import list_admin_completed_audits

    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        days = int(request.query_params.get("days") or 30)
    except ValueError:
        days = 30
    days = max(1, min(days, 180))
    try:
        records = await run_in_threadpool(list_admin_completed_audits, days)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_audit_completion_admin_read_failed")
        return _json({"detail": "Free-audit completion records are unavailable."}, 503)
    return _json({"ok": True, "days": days, "records": records})


@offload_sync_handler
def runtime_maintenance_get(request: Request) -> JSONResponse:
    """Return the maintenance notice so signed-in users can see a branded screen."""
    ctx, denied = _auth_context(request, enforce_maintenance=False, skip_entitlements=True)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    return _json(
        {
            "maintenance_mode": bool(ctx.get("maintenance_mode")),
            "maintenance_message": str(ctx.get("maintenance_message") or ""),
            "is_admin": ctx.get("platform_role") == "admin",
            "planned_maintenance_message": str(
                ctx.get("planned_maintenance_message") or ""
            ),
            "planned_maintenance_starts_at": ctx.get(
                "planned_maintenance_starts_at"
            ),
            "planned_maintenance_ends_at": ctx.get(
                "planned_maintenance_ends_at"
            ),
        }
    )


async def public_service_status_get(request: Request) -> JSONResponse:
    """Return public maintenance notices for the sign-in screen."""
    if not _use_supabase_auth():
        return _json(
            {
                "maintenance_mode": False,
                "maintenance_message": "",
                "planned_maintenance_message": "",
                "planned_maintenance_starts_at": None,
                "planned_maintenance_ends_at": None,
            }
        )
    try:
        status = await run_in_threadpool(supabase_auth.public_service_status)
    except AuthNotConfiguredError:
        return _json({"detail": "Cadivor service status is temporarily unavailable."}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("public_service_status_failed")
        return _json({"detail": "Cadivor service status is temporarily unavailable."}, 503)
    return _json(status)


async def admin_platform_settings_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request, enforce_maintenance=False)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    if not _use_supabase_auth():
        return _json({"detail": "Platform settings require production Supabase Auth."}, 503)
    try:
        overview = await run_in_threadpool(
            supabase_auth.admin_platform_overview,
            str(ctx.get("access_token") or ""),
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("admin_platform_overview_failed")
        return _json({"detail": "Platform settings are temporarily unavailable."}, 503)
    return _json({"ok": True, "overview": overview})


async def admin_platform_maintenance_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request, enforce_maintenance=False)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    if not _use_supabase_auth():
        return _json({"detail": "Platform settings require production Supabase Auth."}, 503)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON."}, 400)
    enabled = body.get("maintenance_mode")
    if not isinstance(enabled, bool):
        return _json({"detail": "Choose whether maintenance mode should be enabled."}, 400)
    message = str(body.get("maintenance_message") or "").strip()
    if len(message) > 280:
        return _json({"detail": "The maintenance message must be 280 characters or fewer."}, 400)
    if enabled and not message:
        return _json({"detail": "Add a customer message before enabling maintenance mode."}, 400)
    current_enabled = bool(ctx.get("maintenance_mode"))
    expected_confirmation = (
        ("ENABLE MAINTENANCE" if enabled else "DISABLE MAINTENANCE")
        if enabled != current_enabled
        else "UPDATE MAINTENANCE MESSAGE"
    )
    if str(body.get("confirmation") or "").strip() != expected_confirmation:
        return _json({"detail": f"Type {expected_confirmation} exactly to apply this change."}, 400)
    try:
        await run_in_threadpool(
            supabase_auth.admin_set_maintenance_mode,
            access_token=str(ctx.get("access_token") or ""),
            enabled=enabled,
            message=message,
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("admin_platform_maintenance_update_failed")
        return _json({"detail": "Cadivor could not update maintenance mode. No change was confirmed."}, 503)
    return _json(
        {
            "ok": True,
            "maintenance_mode": enabled,
            "maintenance_message": message
            or "Cadivor is undergoing scheduled maintenance. Please try again shortly.",
        }
    )


async def admin_platform_planned_maintenance_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request, enforce_maintenance=False)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    if not _use_supabase_auth():
        return _json({"detail": "Platform settings require production Supabase Auth."}, 503)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON."}, 400)

    message = str(body.get("message") or "").strip()
    starts_at_raw = str(body.get("starts_at") or "").strip()
    ends_at_raw = str(body.get("ends_at") or "").strip()
    if len(message) > 280:
        return _json({"detail": "The notice must be 280 characters or fewer."}, 400)
    if bool(message) != bool(starts_at_raw) or bool(message) != bool(ends_at_raw):
        return _json(
            {"detail": "Enter a notice and both dates, or clear all three fields."},
            400,
        )

    def parse_notice_time(value: str) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None

    starts_at = parse_notice_time(starts_at_raw)
    ends_at = parse_notice_time(ends_at_raw)
    if bool(starts_at_raw) and (starts_at is None or ends_at is None):
        return _json({"detail": "Enter valid start and end dates with a time zone."}, 400)
    if starts_at and ends_at and ends_at <= starts_at:
        return _json({"detail": "The end time must be after the start time."}, 400)

    try:
        await run_in_threadpool(
            supabase_auth.admin_set_planned_maintenance,
            access_token=str(ctx.get("access_token") or ""),
            message=message,
            starts_at=starts_at.isoformat() if starts_at else None,
            ends_at=ends_at.isoformat() if ends_at else None,
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("admin_platform_planned_maintenance_update_failed")
        return _json({"detail": "The planned maintenance notice could not be saved."}, 503)

    return _json(
        {
            "ok": True,
            "planned_maintenance_message": message,
            "planned_maintenance_starts_at": starts_at.isoformat() if starts_at else None,
            "planned_maintenance_ends_at": ends_at.isoformat() if ends_at else None,
        }
    )


async def account_entitlements_admin_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        email = team_service.normalize_email(request.query_params.get("email") or "")
    except TeamError as exc:
        return _team_error(exc)
    store = get_store()
    finder = getattr(store, "find_account_by_email", None)
    getter = getattr(store, "get_account_entitlement_overrides", None)
    if not callable(finder) or not callable(getter):
        return _json({"detail": "Account entitlement storage is unavailable."}, 503)
    try:
        account = await run_in_threadpool(finder, email)
        if not account:
            return _json({"detail": "Account not found."}, 404)
        overrides = await run_in_threadpool(getter, str(account["user_id"]))
    except Exception:  # noqa: BLE001
        logging.exception("account_entitlements_admin_read_failed")
        return _json({"detail": "Account entitlements are temporarily unavailable."}, 503)
    return _json({"ok": True, "account": {"email": account["email"], "feature_overrides": overrides}})


async def account_entitlements_admin_put(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Expected a JSON object."}, 400)
    try:
        email = team_service.normalize_email(str(body.get("email") or ""))
        feature_overrides = plan_limits.validated_feature_overrides(body.get("feature_overrides"))
    except TeamError as exc:
        return _team_error(exc)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    store = get_store()
    finder = getattr(store, "find_account_by_email", None)
    setter = getattr(store, "set_account_entitlement_overrides", None)
    if not callable(finder) or not callable(setter):
        return _json({"detail": "Account entitlement storage is unavailable."}, 503)
    try:
        account = await run_in_threadpool(finder, email)
        if not account:
            return _json({"detail": "Account not found."}, 404)
        await run_in_threadpool(
            setter,
            user_id=str(account["user_id"]),
            feature_overrides=feature_overrides,
            updated_by=str(ctx["user_id"]),
        )
        if _use_supabase_auth():
            try:
                synced, sync_status = subscription_billing_service.request_action(
                    access_token=ctx["access_token"],
                    action="developer_api_access_override_sync",
                    payload={
                        "target_user_id": str(account["user_id"]),
                        "enabled": feature_overrides.get("api_access"),
                    },
                    timeout_seconds=8,
                )
            except subscription_billing_service.SubscriptionBillingError:
                return _json({"detail": "Feature overrides were saved, but API access could not be synchronized. Retry this save."}, 503)
            if sync_status != 200 or synced.get("synced") is not True:
                return _json({"detail": "Feature overrides were saved, but API access could not be synchronized. Retry this save."}, 503)
    except Exception:  # noqa: BLE001
        logging.exception("account_entitlements_admin_write_failed")
        return _json({"detail": "Account entitlements could not be saved."}, 503)
    return _json({"ok": True, "account": {"email": account["email"], "feature_overrides": feature_overrides}})


async def admin_users_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        users = await run_in_threadpool(
            supabase_auth.admin_list_accounts, str(ctx.get("access_token") or "")
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("admin_users_list_failed")
        return _json({"detail": "Account list is temporarily unavailable."}, 503)
    return _json({"ok": True, "users": users})


async def admin_user_profile_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    raw_user_id = str(request.path_params.get("target_user_id") or "").strip()
    try:
        target_user_id = str(uuid.UUID(raw_user_id))
    except (ValueError, TypeError):
        return _json({"detail": "Account was not found."}, 404)
    try:
        profile = await run_in_threadpool(
            lambda: supabase_auth.admin_get_account_profile(
                access_token=str(ctx.get("access_token") or ""),
                target_user_id=target_user_id,
            )
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except Exception:  # noqa: BLE001
        logging.exception("admin_user_profile_read_failed")
        return _json({"detail": "The user profile is temporarily unavailable."}, 503)
    return _json({"ok": True, "user": profile})


async def _super_admin_access(request: Request, action: str, target: str | None = None):
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return None, denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin" or not _use_supabase_auth():
        return None, _json({"detail": "Super-admin access is required."}, 403)
    try:
        await run_in_threadpool(admin_intelligence.authorize, _bearer_token(request), action, target)
    except AuthError as exc:
        return None, _json({"detail": exc.detail}, exc.status_code)
    return ctx, None


async def admin_user_history_get(request: Request) -> JSONResponse:
    try:
        target = str(uuid.UUID(str(request.path_params["target_user_id"])))
    except (ValueError, TypeError):
        return _json({"detail": "Account not found."}, 404)
    _, denied = await _super_admin_access(request, "profile_history", target)
    if denied:
        return denied
    try:
        result = await run_in_threadpool(admin_intelligence.history, target)
    except KeyError:
        return _json({"detail": "Account not found."}, 404)
    except Exception:  # noqa: BLE001
        logging.exception("admin_user_history_failed")
        return _json({"detail": "User history is temporarily unavailable."}, 503)
    return _json({"ok": True, "history": result})


async def admin_user_report_get(request: Request) -> JSONResponse:
    try:
        target = str(uuid.UUID(str(request.path_params["target_user_id"])))
    except (ValueError, TypeError):
        return _json({"detail": "Account not found."}, 404)
    _, denied = await _super_admin_access(request, "report_inspection", target)
    if denied:
        return denied
    try:
        result = await run_in_threadpool(admin_intelligence.inspect_report, target,
            str(request.query_params.get("kind") or ""), str(request.path_params["report_id"]))
    except Exception:  # noqa: BLE001
        logging.exception("admin_report_inspection_failed")
        return _json({"detail": "Report inspection is temporarily unavailable."}, 503)
    if result is None:
        return _json({"detail": "Report was not found or has expired."}, 404)
    from apps.api.json_safe import json_safe
    return _json({"ok": True, "report": json_safe(result)})


async def admin_users_export_get(request: Request) -> Response:
    _, denied = await _super_admin_access(request, "lead_export")
    if denied:
        return denied
    try:
        users = await run_in_threadpool(supabase_auth.admin_list_accounts, _bearer_token(request))
        search = str(request.query_params.get("search") or "").strip().lower()
        status = str(request.query_params.get("status") or "").strip().lower()
        users = [u for u in users if
            (not status or str(u.get("account_status") or "").lower() == status) and
            (not search or any(search in str(u.get(k) or "").lower() for k in
              ("email", "full_name", "role_title", "company_name", "role", "plan", "account_status")))]
        rows = await run_in_threadpool(admin_intelligence.lead_rows, users)
        import csv
        import io
        columns = ["Email", "Company Domain", "Role", "Plan Tier", "Account Status",
            "Signup Date", "Last Active", "Acquisition Source / UTM", "Total BOMs Analyzed",
            "Free Audits Run", "Total Parts Checked", "Reports Exported", "Checkout Started (Yes/No)"]
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            # Prevent spreadsheet formula execution from user-controlled fields.
            safe = {k: admin_intelligence.csv_cell(v) for k, v in row.items()}
            writer.writerow(safe)
    except Exception:  # noqa: BLE001
        logging.exception("admin_users_export_failed")
        return _json({"detail": "User export is temporarily unavailable."}, 503)
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="cadivor-users.csv"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


async def product_activity_post(request: Request) -> JSONResponse:
    from apps.api import product_activity_queue
    # Bound request size before parsing. Analytics are optional and never write inline.
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 65536:
            return _json({"detail": "Activity batch too large."}, 413)
    key = product_activity_queue.begin_auth(request.headers.get("authorization") or "")
    if key is None:
        return _json({"accepted": 0}, 202)
    validated = False
    try:
        ctx, denied = await _auth_context_async(request, skip_entitlements=True)
        if denied or not ctx:
            return denied or _json({"detail": "Unauthorized"}, 401)
        body = json.loads(raw)
        events = body.get("events") if isinstance(body, dict) and "events" in body else [body]
        if not isinstance(events, list) or not 1 <= len(events) <= product_activity_queue.MAX_BATCH:
            raise ValueError("Invalid activity batch.")
        if not all(isinstance(event, dict) for event in events):
            raise ValueError("Invalid activity event.")
        accepted = product_activity_queue.enqueue(ctx, events)
        validated = True
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        return _json({"detail": str(exc)}, 400)
    finally:
        product_activity_queue.end_auth(key, accepted=validated)
    return _json({"accepted": accepted}, 202)


async def admin_user_billing_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        target_user_id = str(uuid.UUID(str(request.path_params.get("target_user_id") or "")))
    except (ValueError, TypeError):
        return _json({"detail": "Account was not found."}, 404)
    try:
        result, status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=str(ctx.get("access_token") or ""),
                action="admin_manual_plan_billing_list",
                payload={"target_user_id": target_user_id},
                timeout_seconds=12,
            )
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Manual billing history is temporarily unavailable."}, 503)
    return _json(result, status)


async def admin_user_billing_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    try:
        target_user_id = str(uuid.UUID(str(request.path_params.get("target_user_id") or "")))
    except (ValueError, TypeError):
        return _json({"detail": "Account was not found."}, 404)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON."}, 400)
    requested_action = str(body.get("action") or "").strip().lower()
    action_map = {
        "create_invoice": "admin_manual_plan_invoice_create",
        "send_invoice": "admin_manual_plan_invoice_send",
        "record_payment": "admin_manual_plan_payment_record",
        "void_invoice": "admin_manual_plan_invoice_void",
    }
    edge_action = action_map.get(requested_action)
    if not edge_action:
        return _json({"detail": "Choose a supported manual billing action."}, 400)
    payload: dict[str, Any] = {"target_user_id": target_user_id}
    if requested_action == "create_invoice":
        payload.update({
            "plan": body.get("plan"),
            "billing_interval": body.get("billing_interval"),
            "due_days": body.get("due_days", 30),
        })
    else:
        payload.update({
            "invoice_id": body.get("invoice_id"),
            **({
                "payment_method": body.get("payment_method"),
                "payment_reference": body.get("payment_reference", ""),
            } if requested_action == "record_payment" else {}),
        })
    try:
        result, status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=str(ctx.get("access_token") or ""),
                action=edge_action,
                payload=payload,
                timeout_seconds=45,
            )
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Manual billing is temporarily unavailable. Check Stripe before retrying."}, 503)
    return _json(result, status)


async def admin_user_status_patch(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    raw_user_id = str(request.path_params.get("target_user_id") or "").strip()
    try:
        target_user_id = str(uuid.UUID(raw_user_id))
    except (ValueError, TypeError):
        return _json({"detail": "Account was not found."}, 404)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON."}, 400)
    status = str(body.get("status") or "").strip().lower()
    if status not in {"active", "suspended"}:
        return _json({"detail": "Choose active or suspended."}, 400)
    reason = " ".join(str(body.get("reason") or "").split())[:500]
    if target_user_id == str(ctx.get("user_id") or ""):
        return _json({"detail": "Administrators cannot change their own account status."}, 409)
    try:
        await run_in_threadpool(
            lambda: supabase_auth.admin_set_account_status(
                access_token=str(ctx.get("access_token") or ""),
                target_user_id=target_user_id,
                status=status,
                reason=reason,
            )
        )
        sync_result, sync_status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=str(ctx.get("access_token") or ""),
                action="admin_sync_account_status",
                payload={"target_user_id": target_user_id, "status": status},
                timeout_seconds=12,
            )
        )
        if sync_status != 200 or sync_result.get("ok") is not True:
            return _json(
                {"detail": "Account status was saved, but sign-in controls did not sync. Retry this update."},
                503,
            )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except subscription_billing_service.SubscriptionBillingError:
        return _json(
            {"detail": "Account status was saved, but sign-in controls did not sync. Retry this update."},
            503,
        )
    except Exception:  # noqa: BLE001
        logging.exception("admin_user_status_update_failed")
        return _json({"detail": "Account status could not be updated."}, 503)
    return _json({"ok": True, "account_status": status})


async def admin_user_delete(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if ctx.get("platform_role") != "admin":
        return _json({"detail": "Platform administrator access is required."}, 403)
    raw_user_id = str(request.path_params.get("target_user_id") or "").strip()
    try:
        target_user_id = str(uuid.UUID(raw_user_id))
    except (ValueError, TypeError):
        return _json({"detail": "Account was not found."}, 404)
    if target_user_id == str(ctx.get("user_id") or ""):
        return _json({"detail": "Administrators cannot delete their own account."}, 409)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON."}, 400)
    try:
        confirmation_email = team_service.normalize_email(
            str(body.get("confirmation_email") or "")
        )
    except TeamError as exc:
        return _team_error(exc)

    token = str(ctx.get("access_token") or "")
    payload = {
        "target_user_id": target_user_id,
        "confirmation_email": confirmation_email,
    }
    try:
        preflight, preflight_status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=token,
                action="admin_validate_account_deletion",
                payload=payload,
                timeout_seconds=12,
            )
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Account deletion could not be validated. Try again shortly."}, 503)
    if preflight_status != 200 or preflight.get("ok") is not True:
        return _json(
            {"detail": str(preflight.get("detail") or "Account deletion could not be validated.")},
            preflight_status if 400 <= preflight_status < 600 else 503,
        )

    try:
        await run_in_threadpool(
            lambda: account_admin_service.validate_migration_account_data(
                user_id=target_user_id
            )
        )
    except account_admin_service.AccountAdminError as exc:
        return _json({"detail": exc.detail}, exc.status_code)

    try:
        prepared, prepare_status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=token,
                action="admin_prepare_account_deletion",
                payload=payload,
                timeout_seconds=25,
            )
        )
    except subscription_billing_service.SubscriptionBillingError:
        return _json({"detail": "Account deletion could not be prepared. Try again shortly."}, 503)
    if prepare_status != 200 or prepared.get("prepared") is not True:
        return _json(
            {"detail": str(prepared.get("detail") or "Account deletion could not be prepared.")},
            prepare_status if 400 <= prepare_status < 600 else 503,
        )

    try:
        migration_cleanup = await run_in_threadpool(
            lambda: account_admin_service.delete_migration_account_data(
                user_id=target_user_id,
                email=confirmation_email,
            )
        )
    except account_admin_service.AccountAdminError as exc:
        return _json(
            {
                "detail": (
                    exc.detail
                    + " The account is suspended with deletion pending; retry after resolving the workspace issue."
                )
            },
            exc.status_code,
        )

    try:
        deletion, deletion_status = await run_in_threadpool(
            lambda: subscription_billing_service.request_action(
                access_token=token,
                action="admin_delete_account",
                payload=payload,
                timeout_seconds=30,
            )
        )
    except subscription_billing_service.SubscriptionBillingError:
        logging.exception("admin_user_delete_bridge_failed")
        return _json(
            {
                "detail": (
                    "Private workspace data was cleaned, but account removal did not finish. "
                    "Retry the deletion to complete it."
                )
            },
            503,
        )
    if deletion_status != 200 or deletion.get("deleted") is not True:
        return _json(
            {
                "detail": (
                    "Private workspace data was cleaned, but account removal did not finish. "
                    + str(deletion.get("detail") or "Retry the deletion to complete it.")
                ),
                "cleanup": migration_cleanup,
            },
            deletion_status if 400 <= deletion_status < 600 else 503,
        )
    return _json({"ok": True, "deleted": True, "cleanup": migration_cleanup})




async def public_bom_stress_verified_get(request: Request) -> JSONResponse:
    """Return the full public audit only for the verified session email owner.

    Authorization uses the bearer JWT → Supabase user email (via
    ``verified_report``). Caller-supplied email query/body values are ignored.
    """
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = _bearer_token(request)
    # Explicitly ignore any client-supplied email; ownership is token-derived.
    _ = request.query_params.get("email")
    from src.public_bom_stress_test import normalize_stress_report_id, verified_report

    # Selector only — verified_report still requires the session email owns it.
    report_id = normalize_stress_report_id(request.query_params.get("report_id"))
    try:
        from functools import partial

        report = await run_in_threadpool(
            partial(verified_report, report_id=report_id), token
        )
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_verified_failed")
        return _json({"detail": "Verified public audit unavailable."}, 503)
    if not report:
        return _json({"detail": "Verified public audit not found."}, 404)
    return _json({"ok": True, "report": report})


async def public_bom_stress_complete_post(request: Request) -> JSONResponse:
    """Enrich remaining pending rows after confirmed email ownership."""
    from src.public_bom_stress_test import (
        PUBLIC_BOM_BUDGET_MESSAGE,
        PUBLIC_BOM_COMPLETE_IN_PROGRESS_MESSAGE,
        PUBLIC_BOM_EMAIL_QUOTA_MESSAGE,
        StressTestError,
        complete_audit,
        enabled,
        normalize_stress_report_id,
    )

    if not enabled():
        return _json(
            {"detail": "The free BOM stress test is being prepared. Please check back soon."},
            503,
        )
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        await run_in_threadpool(supabase_auth.require_work_email, str(ctx["email"]))
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    token = _bearer_token(request)
    body: dict[str, Any] = {}
    try:
        raw = await request.body()
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                body = parsed
    except Exception:  # noqa: BLE001
        body = {}
    # Ignore any client email/qa flags; ownership is bearer-derived inside complete_audit.
    _ = body.get("email")
    _ = body.get("qa")
    report_id = normalize_stress_report_id(
        body.get("report_id") or request.query_params.get("report_id")
    )
    try:
        report = await run_in_threadpool(complete_audit, token, report_id)
    except StressTestError as exc:
        detail = str(exc)
        if detail in {PUBLIC_BOM_EMAIL_QUOTA_MESSAGE, PUBLIC_BOM_BUDGET_MESSAGE}:
            return _json({"detail": detail}, 429)
        if detail == PUBLIC_BOM_COMPLETE_IN_PROGRESS_MESSAGE:
            return _json({"detail": detail}, 409)
        if "not found" in detail.lower():
            return _json({"detail": detail}, 404)
        return _json({"detail": detail}, 400)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_complete_failed")
        return _json({"detail": "Could not finish the audit. Please try later."}, 503)
    return _json({"ok": True, "report": report})


async def public_bom_stress_verified_export_get(request: Request) -> Response:
    """CSV/XLSX download for an owned, fully enriched public audit."""
    from src.public_bom_stress_test import (
        StressTestError,
        enabled,
        export_verified_report,
        normalize_stress_report_id,
    )

    if not enabled():
        return _json(
            {"detail": "The free BOM stress test is being prepared. Please check back soon."},
            503,
        )
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    token = _bearer_token(request)
    _ = request.query_params.get("email")
    report_id = normalize_stress_report_id(request.query_params.get("report_id"))
    fmt = str(request.query_params.get("format") or "csv").strip().lower()
    try:
        from functools import partial

        body, media_type, filename = await run_in_threadpool(
            partial(export_verified_report, report_id=report_id, format=fmt),
            token,
        )
    except StressTestError as exc:
        detail = str(exc)
        status = 404 if "not found" in detail.lower() else 400
        return _json({"detail": detail}, status)
    except Exception:  # noqa: BLE001
        logging.exception("public_bom_stress_export_failed")
        return _json({"detail": "Export unavailable."}, 503)
    await run_in_threadpool(admin_intelligence.record, ctx, "report_exported",
        metadata={"format": fmt, "tool": "free_audit"})
    return Response(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


async def monitoring_refresh_post(request: Request) -> JSONResponse:
    """Explicit monitoring refresh (the only monitoring path that persists).

    Scope (never inferred silently):
    - ``analysis_id`` (+ optional ``part_number``): refresh that analysis / part
    - ``scope=portfolio``: clearly labeled workspace-wide refresh
    Mock delivery by default; supports ``dry_run=1`` (derive only, no writes,
    no email). Cron callers authenticate with ``x-cadivor-cron-token``.
    """
    cron_header = request.headers.get("x-cadivor-cron-token")
    cron_ok = monitoring_scheduler.authorize_cron(cron_header)
    ctx, denied = await _auth_context_async(request)
    if denied and not cron_ok:
        return denied or _json({"detail": "Unauthorized"}, 401)
    body: dict[str, Any] = {}
    try:
        raw = await request.body()
        if raw:
            parsed = json.loads(raw)
            body = parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        body = {}

    def _param(name: str) -> str:
        return str(request.query_params.get(name) or body.get(name) or "").strip()

    if cron_ok:
        workspace_id = _param("workspace_id")
        if not workspace_id:
            return _json({"detail": "workspace_id required for cron refresh"}, 400)
    else:
        assert ctx is not None
        workspace_id = ctx["workspace_id"]
    analysis_id = _param("analysis_id") or None
    part_number = _param("part_number") or None
    portfolio = _param("scope").casefold() == "portfolio"
    dry_run = _param("dry_run").casefold() in {"1", "true", "yes"}
    if not portfolio and not analysis_id:
        return _json(
            {
                "detail": "analysis_id is required, or pass scope=portfolio for a "
                "workspace-wide refresh.",
            },
            400,
        )
    if portfolio and (analysis_id or part_number):
        return _json(
            {"detail": "scope=portfolio cannot be combined with analysis_id or part_number."},
            400,
        )
    try:
        return _json(
            monitoring_scheduler.run_workspace_refresh(
                workspace_id,
                analysis_id=analysis_id,
                part_number=part_number,
                portfolio=portfolio,
                dry_run=dry_run,
            )
        )
    except WorkspaceAccessError:
        return _json({"detail": "Report not found"}, 404)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)


async def monitoring_live_refresh_post(request: Request) -> JSONResponse:
    """Explicit live supplier poll for one saved analysis or exact MPN."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request"}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    part_number = str(body.get("part_number") or "").strip() or None
    if not analysis_id:
        return _json({"detail": "analysis_id is required for live supplier refresh"}, 400)
    result = await run_in_threadpool(
        monitoring_scheduler.run_live_analysis_refresh,
        ctx["workspace_id"], analysis_id, part_number=part_number,
    )
    status = 200 if result.get("ok") else (404 if result.get("status") == "not_found" else 409)
    return _json(result, status)


async def _run_monitoring_refresh_job(job_id: str, workspace_id: str, analysis_id: str, part_number: str | None):
    def progress(processed: int, total: int) -> None:
        bom_analysis_jobs.update_job(
            job_id, workspace_id, stage="suppliers", processed=processed, total=total,
            status_message=f"Checked {processed} of {total} parts.",
        )

    try:
        result = await run_in_threadpool(
            monitoring_scheduler.run_live_analysis_refresh,
            workspace_id, analysis_id, part_number=part_number, on_progress=progress,
            on_row=lambda row: bom_analysis_jobs.record_job_row(job_id, workspace_id, row),
        )
        if not result.get("ok"):
            status = str(result.get("status") or "unavailable")
            message = "Saved analysis was not found." if status == "not_found" else "Live supplier refresh is unavailable for this analysis."
            bom_analysis_jobs.fail_job(job_id, workspace_id, status_message=message, error_status=409)
            return
        bom_analysis_jobs.complete_job(
            job_id, workspace_id, report_url="/monitoring?analysis_id=" + analysis_id,
            total=int(result.get("supplier_calls") or 0), result=result,
        )
    except Exception:  # noqa: BLE001
        logging.exception("Monitoring refresh job failed: %s", job_id)
        bom_analysis_jobs.fail_job(
            job_id, workspace_id, status_message="Supplier refresh did not complete. Please retry.",
            error_status=500,
        )


async def monitoring_live_refresh_job_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except (ValueError, TypeError):
        return _json({"detail": "Invalid request."}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid request."}, 400)
    analysis_id = str(body.get("analysis_id") or "").strip()
    part_number = str(body.get("part_number") or "").strip() or None
    if not analysis_id:
        return _json({"detail": "analysis_id is required."}, 400)
    workspace_id = str(ctx["workspace_id"])
    job_id = "monitor-" + str(uuid.uuid4())
    bom_analysis_jobs.create_job(job_id, workspace_id, status_message="Preparing supplier refresh.")
    return JSONResponse(
        {"job_id": job_id, "status": "running"}, status_code=202,
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(_run_monitoring_refresh_job, job_id, workspace_id, analysis_id, part_number),
    )


async def monitoring_live_refresh_job_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    job_id = str(request.path_params.get("job_id") or "")
    job = bom_analysis_jobs.get_job(job_id, str(ctx["workspace_id"])) if job_id.startswith("monitor-") else None
    if not job:
        return _json({"detail": "Supplier refresh job not found."}, 404)
    return JSONResponse(job, headers={"Cache-Control": "no-store"})


async def monitoring_scheduled_post(request: Request) -> JSONResponse:
    """Accept a cron cycle quickly; supplier and email work runs in the background."""
    if not monitoring_scheduler.authorize_cron(
        request.headers.get("x-cadivor-cron-token")
    ):
        return _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    dry_run = isinstance(body, dict) and body.get("dry_run") is True
    if dry_run:
        result = await run_in_threadpool(
            monitoring_scheduler.run_scheduled_cycle, dry_run=True
        )
        return _json(result, 200 if result.get("ok") else 409)

    run_id = str(body.get("run_id") or uuid.uuid4()).strip()
    try:
        run = await run_in_threadpool(monitoring_store.begin_scheduled_run, run_id)
    except ValueError as exc:
        return _json({"detail": str(exc)}, 400)
    if run.get("busy"):
        return _json(
            {
                "ok": False,
                "status": "already_running",
                "active_run_id": run.get("id"),
            },
            409,
        )
    if not run.get("created"):
        status = str(run.get("status") or "failed")
        return _json(
            {
                "ok": status == "running" or status == "succeeded",
                "status": status,
                "run_id": run_id,
                "result": run.get("result") or {},
                "error": run.get("error"),
            },
            202 if status == "running" else 200,
        )
    return JSONResponse(
        {
            "ok": True,
            "status": "accepted",
            "run_id": run_id,
        },
        status_code=202,
        background=BackgroundTask(_execute_scheduled_monitoring_run, run_id),
    )


def _execute_scheduled_monitoring_run(run_id: str) -> None:
    """Run the slow supplier cycle off-request and persist an observable result."""
    try:
        result = monitoring_scheduler.run_scheduled_cycle(
            dry_run=False,
            progress_callback=lambda: monitoring_store.touch_scheduled_run(run_id)
        )
        if not result.get("ok"):
            status = "failed"
        elif result.get("failures"):
            status = "completed_with_failures"
        else:
            status = "succeeded"
        monitoring_store.finish_scheduled_run(run_id, status=status, result=result)
    except Exception as exc:  # noqa: BLE001
        logging.exception("scheduled_monitoring_cycle_failed", extra={"run_id": run_id})
        try:
            monitoring_store.finish_scheduled_run(
                run_id,
                status="failed",
                error="Scheduled supplier checks did not complete. See API logs for the run ID.",
            )
        except Exception:  # noqa: BLE001
            logging.exception("scheduled_monitoring_status_write_failed", extra={"run_id": run_id})


async def monitoring_scheduled_get(request: Request) -> JSONResponse:
    """Cron-only polling endpoint for a previously accepted scheduled cycle."""
    if not monitoring_scheduler.authorize_cron(
        request.headers.get("x-cadivor-cron-token")
    ):
        return _json({"detail": "Unauthorized"}, 401)
    run_id = str(request.path_params.get("run_id") or "").strip()
    run = await run_in_threadpool(monitoring_store.get_scheduled_run, run_id)
    if not run:
        return _json({"detail": "Monitoring run not found"}, 404)
    status = str(run.get("status") or "failed")
    return _json(
        {
            "ok": status == "succeeded",
            "status": status,
            "run_id": run_id,
            "result": run.get("result") or {},
            "error": run.get("error"),
            "started_at": run.get("started_at"),
            "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"),
        },
        200 if status != "running" else 202,
    )


def _team_error(exc: TeamError) -> JSONResponse:
    payload: dict[str, Any] = {"detail": exc.detail}
    if exc.code:
        payload["code"] = exc.code
    return _json(payload, exc.status_code)


@offload_sync_handler
def invitations_lookup_get(request: Request) -> JSONResponse:
    token = str(request.query_params.get("token") or "").strip()
    preview = team_service.lookup_invitation(token)
    if not preview:
        return _json({"detail": "This invitation is not valid or has expired."}, 404)
    return _json({"ok": True, **preview})


async def invitations_register_post(request: Request) -> JSONResponse:
    """Invite-only account creation (sandbox membership store).

    Public self-serve signup remains gated separately. This path never creates
    an empty personal workspace that bypasses the invitation.
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"detail": "Invalid JSON"}, 400)
    if not _accepted_terms(body):
        return _json(
            {"detail": "Agree to the Terms of Service and Privacy Policy to continue."},
            400,
        )
    token = str(body.get("token") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    preview = team_service.lookup_invitation(token)
    if not preview:
        return _json({"detail": "This invitation is not valid or has expired."}, 404)
    if email != str(preview["email"]).lower():
        return _json({"detail": "Use the email address this invitation was sent to."}, 400)
    if len(password) < 12:
        return _json({"detail": "Password must be at least 12 characters."}, 400)
    try:
        _record_legal_acceptance(
            email=email,
            source="invitation",
            workspace_name=str(preview.get("workspace_name") or "") or None,
            terms_version=str(body.get("terms_version") or "") or None,
            privacy_version=str(body.get("privacy_version") or "") or None,
        )
    except legal_acceptance.LegalAcceptanceError as exc:
        return _legal_acceptance_error(exc)
    if _use_supabase_auth():
        # Production: Supabase signup + verified login accepts pending invites.
        try:
            supabase_auth.signup(
                email,
                password,
                str(preview.get("workspace_name") or "Workspace"),
                captcha_token=str(body.get("captcha_token") or "") or None,
            )
        except AuthNotConfiguredError as exc:
            return _json({"detail": str(exc)}, 503)
        except AuthError as exc:
            return _json({"detail": exc.detail}, exc.status_code)
        return _json(
            {
                "ok": True,
                "email": email,
                "message": (
                    "If this address can be registered, a verification link will "
                    "arrive by email. After verifying, sign in to join the invited workspace."
                ),
                **legal_acceptance.published_versions(),
            },
            202,
        )
    from apps.api.sandbox_auth import get_auth_store

    store = get_auth_store()
    if not hasattr(store, "create_user_without_membership"):
        return _json({"detail": "Invite registration is unavailable."}, 503)
    try:
        user_id = store.create_user_without_membership(
            email=email, password=password, plan="Trial"
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    try:
        accepted = team_service.accept_pending_invitations(
            user_id=user_id, email=email
        )
    except TeamError as exc:
        return _team_error(exc)
    if not accepted:
        return _json(
            {
                "detail": "Account created but the invitation could not be accepted.",
            },
            409,
        )
    return _json(
        {
            "ok": True,
            "email": email,
            "user_id": user_id,
            "accepted": accepted,
            "message": "Account created. Sign in with this email to open the invited workspace.",
            **legal_acceptance.published_versions(),
        }
    )


async def workspace_invitations_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.list_invitations(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def workspace_invitations_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        result = team_service.create_invitation(
            ctx,
            email=str(body.get("email") or ""),
            role=str(body.get("role") or "engineer"),
            expires_in_days=body.get("expires_in_days"),
            web_origin=_web_origin(request),
        )
    except TeamError as exc:
        return _team_error(exc)
    return _json(result, 201)


@offload_sync_handler
def workspace_invitation_resend_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    invite_id = str(request.path_params.get("invite_id") or "")
    try:
        return _json(
            team_service.resend_invitation(
                ctx, invite_id, web_origin=_web_origin(request)
            )
        )
    except TeamError as exc:
        return _team_error(exc)


@offload_sync_handler
def workspace_invitation_cancel_post(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    invite_id = str(request.path_params.get("invite_id") or "")
    try:
        return _json(team_service.cancel_invitation(ctx, invite_id))
    except TeamError as exc:
        return _team_error(exc)


async def workspace_members_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.list_members(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def workspace_activity_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    try:
        return _json(team_service.list_activity(ctx, limit=limit))
    except TeamError as exc:
        return _team_error(exc)


async def workspace_activity_export_get(request: Request) -> Response:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        payload = await run_in_threadpool(team_service.export_activity_csv, ctx)
    except TeamError as exc:
        return _team_error(exc)
    except Exception:  # noqa: BLE001
        logging.exception("workspace_activity_export_failed")
        return _json({"detail": "Workspace activity export is unavailable."}, 503)
    return Response(
        payload,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="cadivor-workspace-activity.csv"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def workspace_settings_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.workspace_snapshot(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def workspace_settings_patch(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        return _json(team_service.update_workspace_settings(ctx, body))
    except TeamError as exc:
        return _team_error(exc)


@offload_sync_handler
def workspaces_list_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.list_workspaces(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def workspaces_create_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        return _json(
            team_service.create_workspace(ctx, str(body.get("name") or "")),
            201,
        )
    except TeamError as exc:
        return _team_error(exc)


async def workspaces_switch_post(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        return _json(
            team_service.switch_workspace(ctx, str(body.get("workspace_id") or ""))
        )
    except TeamError as exc:
        return _team_error(exc)


@offload_sync_handler
def settings_profile_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.get_profile(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def settings_profile_patch(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        return _json(team_service.update_profile(ctx, body))
    except TeamError as exc:
        return _team_error(exc)


@offload_sync_handler
def settings_preferences_get(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        return _json(team_service.get_preferences(ctx))
    except TeamError as exc:
        return _team_error(exc)


async def settings_preferences_patch(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    try:
        return _json(team_service.update_preferences(ctx, body))
    except TeamError as exc:
        return _team_error(exc)


async def settings_security_get(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    supabase = _use_supabase_auth()
    if supabase:
        try:
            mfa = await run_in_threadpool(
                supabase_auth.mfa_status,
                str(ctx.get("access_token") or ""),
                str(ctx.get("user_id") or ""),
                force_refresh=True,
            )
        except AuthError as exc:
            return _json({"detail": exc.detail}, exc.status_code)
    else:
        mfa = {
            "status": "unavailable",
            "enabled": False,
            "label": "Authenticator apps are available with Supabase Auth.",
            "factors": [],
        }
    return _json(
        {
            "ok": True,
            "auth_mode": "supabase" if supabase else "sandbox",
            "password_change_available": supabase,
            "password_reset_available": supabase,
            "mfa": mfa,
            "sessions": {
                "status": "planned" if not supabase else "basic",
                "revoke_others_available": supabase,
            },
            "connected_accounts": {
                "email_password": True,
                "social_sso": {"status": "planned"},
            },
        }
    )


# --------------------------------------------------------------------------
# Invitations, workspaces, profile, preferences, security (Settings)
# --------------------------------------------------------------------------

_THROTTLE: dict[str, list[float]] = {}
_THROTTLE_LOCK = threading.Lock()


def _throttled(
    request: Request,
    bucket: str,
    *,
    limit: int = 10,
    window: int = 60,
    identity: str | None = None,
) -> bool:
    """Best-effort per-process throttle for unauthenticated routes."""
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    client = identity or forwarded or (request.client.host if request.client else "unknown")
    key = f"{bucket}:{client}"
    now = time.monotonic()
    with _THROTTLE_LOCK:
        hits = [t for t in _THROTTLE.get(key, []) if now - t < window]
        if len(hits) >= limit:
            _THROTTLE[key] = hits
            return True
        hits.append(now)
        _THROTTLE[key] = hits
        if len(_THROTTLE) > 2048:
            for stale in [k for k, v in _THROTTLE.items() if not v or now - v[-1] >= window]:
                _THROTTLE.pop(stale, None)
    return False


def _team_error(exc: TeamError) -> JSONResponse:
    payload: dict[str, Any] = {"detail": exc.detail}
    if exc.code:
        payload["code"] = exc.code
    return _json(payload, exc.status_code)


async def _read_json_object(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return None, _json({"detail": "Invalid JSON"}, 400)
    if not isinstance(body, dict):
        return None, _json({"detail": "Expected a JSON object"}, 400)
    return body, None


async def _team_endpoint(
    request: Request,
    action: Any,
    *,
    body: bool = False,
    status_code: int = 200,
) -> JSONResponse:
    """Authenticate, run ``action(ctx, payload)`` off the event loop, map errors."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    payload: dict[str, Any] = {}
    if body:
        parsed, bad = await _read_json_object(request)
        if bad is not None or parsed is None:
            return bad or _json({"detail": "Invalid JSON"}, 400)
        payload = parsed
    try:
        result = await run_in_threadpool(action, ctx, payload)
    except TeamError as exc:
        return _team_error(exc)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, **result}, status_code)


def _flat(key: str, value: dict[str, Any]) -> dict[str, Any]:
    """Nested under ``key`` and flattened, so simple clients can read fields directly."""
    return {key: value, **{k: v for k, v in value.items() if k != "ok"}}


def _bearer_token(request: Request) -> str:
    return (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()


async def auth_invitation_lookup(request: Request) -> JSONResponse:
    """Token-gated, read-only view used to pre-fill the invitation sign-up form."""
    if _throttled(request, "invite-lookup", limit=30):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    token = str(request.query_params.get("token") or "")
    try:
        invitation = await run_in_threadpool(team_service.lookup_invitation, token)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    if invitation is None:
        return _json({"detail": "This invitation is not valid or has expired."}, 404)
    return _json(
        {
            "ok": True,
            "invitation": invitation,
            "signup_available": bool(
                _use_supabase_auth() and supabase_auth.supabase_auth_configured()
            ),
        }
    )


async def auth_invitation_signup(request: Request) -> JSONResponse:
    """Create an account for an invited address (email verification still required).

    Separate from the gated public self-serve ``/auth/signup``; this works only
    with a valid invitation token and never returns or creates a session.
    """
    if not _use_supabase_auth() or not supabase_auth.supabase_auth_configured():
        return _json({"detail": "Invitation account creation is not available"}, 503)
    denied = await _security_ip_limit(request, "invite-signup-ip", 5, 600)
    if denied is not None:
        return denied
    if _throttled(request, "invite-signup", limit=5):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    if not _accepted_terms(body):
        return _json(
            {"detail": "Agree to the Terms of Service and Privacy Policy to continue."},
            400,
        )
    preview = team_service.lookup_invitation(str(body.get("token") or ""))
    if not preview:
        return _json({"detail": "This invitation is not valid or has expired."}, 404)
    invite_email = str(preview.get("email") or "").strip().lower()
    body_email = str(body.get("email") or "").strip().lower()
    if body_email and body_email != invite_email:
        return _json({"detail": "Use the email address this invitation was sent to."}, 400)
    try:
        _record_legal_acceptance(
            email=invite_email,
            source="invitation",
            workspace_name=str(preview.get("workspace_name") or "") or None,
            terms_version=str(body.get("terms_version") or "") or None,
            privacy_version=str(body.get("privacy_version") or "") or None,
        )
    except legal_acceptance.LegalAcceptanceError as exc:
        return _legal_acceptance_error(exc)
    redirect_to = supabase_auth.web_redirect_url(_web_origin(request), "/login", _origins)
    try:
        await run_in_threadpool(
            lambda: supabase_auth.signup_for_invitation(
                token=str(body.get("token") or ""),
                password=str(body.get("password") or ""),
                redirect_to=redirect_to,
                full_name=str(body.get("full_name") or "") or None,
                captcha_token=str(body.get("captcha_token") or "") or None,
            )
        )
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json(
        {
            "accepted": True,
            "message": (
                "If this address can be registered, a verification link will arrive by email. "
                "Verify it, then sign in to join the workspace."
            ),
            **legal_acceptance.published_versions(),
        },
        202,
    )


async def auth_password_reset_request(request: Request) -> JSONResponse:
    if not _use_supabase_auth() or not supabase_auth.supabase_auth_configured():
        return _json({"detail": "Password reset is not available"}, 503)
    denied = await _security_ip_limit(request, "password-reset-ip", 5, 600)
    if denied is not None:
        return denied
    if _throttled(request, "password-reset", limit=5):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    email = str(body.get("email") or "").strip().lower()
    if email:
        denied = await run_in_threadpool(_security_limit_response, "password-reset-account", "email:" + email[:320], 3, 900)
        if denied is not None:
            return denied
    redirect_to = supabase_auth.web_redirect_url(_web_origin(request), "/reset-password", _origins)
    try:
        await run_in_threadpool(
            lambda: supabase_auth.request_password_reset(
                str(body.get("email") or ""), redirect_to=redirect_to
            )
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json(
        {
            "accepted": True,
            "message": "If an account exists for this address, a reset link will arrive by email.",
        },
        202,
    )


async def auth_password_reset_complete(request: Request) -> JSONResponse:
    if not _use_supabase_auth() or not supabase_auth.supabase_auth_configured():
        return _json({"detail": "Password reset is not available"}, 503)
    denied = await _security_ip_limit(request, "password-reset-complete-ip", 10, 600)
    if denied is not None:
        return denied
    if _throttled(request, "password-reset-complete", limit=10):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    try:
        await run_in_threadpool(
            lambda: supabase_auth.complete_password_reset(
                str(body.get("access_token") or ""), str(body.get("password") or "")
            )
        )
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json({"ok": True, "message": "Your password was updated. Sign in with the new password."})


async def auth_password_change(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _use_supabase_auth():
        return _json({"detail": "Password changes are managed by Supabase Auth only"}, 409)
    denied = await run_in_threadpool(
        _security_limit_response, "password-change-user", "user:" + str(ctx["user_id"]), 10, 600
    )
    if denied is not None:
        return denied
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    try:
        await run_in_threadpool(
            lambda: supabase_auth.change_password(
                _bearer_token(request),
                ctx["email"],
                str(body.get("current_password") or ""),
                str(body.get("new_password") or ""),
            )
        )
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json({"ok": True, "message": "Your password was updated."})


async def auth_sessions_revoke_others(request: Request) -> JSONResponse:
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    if not _use_supabase_auth():
        return _json({"detail": "Session management is available with Supabase Auth only"}, 409)
    try:
        await run_in_threadpool(supabase_auth.revoke_other_sessions, _bearer_token(request))
    except AuthNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
    return _json({"ok": True, "message": "Other devices were signed out."})


async def security_status_get(request: Request) -> JSONResponse:
    """Accurate account-security status; unavailable features are labelled."""
    ctx, denied = await _auth_context_async(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    managed = _use_supabase_auth()
    if managed:
        try:
            two_factor = await run_in_threadpool(
                supabase_auth.mfa_status,
                str(ctx.get("access_token") or ""),
                str(ctx.get("user_id") or ""),
                force_refresh=True,
            )
        except AuthError as exc:
            return _json({"detail": exc.detail}, exc.status_code)
    else:
        two_factor = {
            "status": "unavailable",
            "enabled": False,
            "label": "Authenticator apps are available with Supabase Auth.",
            "factors": [],
        }
    return _json(
        {
            "ok": True,
            "email": ctx["email"],
            "email_verified": True,
            "auth_provider": "supabase" if managed else "sandbox",
            "password": {
                "managed_by": "Supabase Auth" if managed else "Sandbox accounts",
                "change_available": managed,
                "reset_available": managed,
                "min_length": 12,
            },
            "two_factor": two_factor,
            "sessions": {
                "status": "available" if managed else "unavailable",
                "current_device": True,
                "revoke_others_available": managed,
                "device_list": "planned",
            },
            "connected_accounts": [
                {
                    "provider": "email",
                    "label": "Email and password",
                    "status": "connected",
                    "email": ctx["email"],
                }
            ],
            "single_sign_on": {"status": "planned", "label": "Planned - SSO is not available yet."},
        }
    )


async def invitations_accept_post(request: Request) -> JSONResponse:
    """Accept pending invitations addressed to the authenticated, verified email."""

    def _accept(ctx: dict[str, Any], _: dict[str, Any]) -> dict[str, Any]:
        accepted = team_service.accept_pending_invitations(
            user_id=ctx["user_id"], email=ctx["email"]
        )
        return {"accepted": accepted, "count": len(accepted)}

    return await _team_endpoint(request, _accept)


async def profile_get(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request, lambda ctx, _: _flat("profile", team_service.get_profile(ctx))
    )


async def profile_patch(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request,
        lambda ctx, body: _flat("profile", team_service.update_profile(ctx, body)),
        body=True,
    )


async def preferences_get(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request, lambda ctx, _: _flat("preferences", team_service.get_preferences(ctx))
    )


async def preferences_patch(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request,
        lambda ctx, body: _flat("preferences", team_service.update_preferences(ctx, body)),
        body=True,
    )


async def workspace_settings_get(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request, lambda ctx, _: {"workspace": team_service.workspace_snapshot(ctx)}
    )


async def workspace_settings_patch(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request,
        lambda ctx, body: {"workspace": team_service.update_workspace_settings(ctx, body)},
        body=True,
    )


async def workspaces_get(request: Request) -> JSONResponse:
    return await _team_endpoint(request, lambda ctx, _: team_service.list_workspaces(ctx))


async def workspaces_post(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request,
        lambda ctx, body: {"workspace": team_service.create_workspace(ctx, str(body.get("name") or ""))},
        body=True,
        status_code=201,
    )


async def workspaces_active_post(request: Request) -> JSONResponse:
    return await _team_endpoint(
        request,
        lambda ctx, body: {
            "workspace": team_service.switch_workspace(ctx, str(body.get("workspace_id") or ""))
        },
        body=True,
    )


async def workspace_members_get(request: Request) -> JSONResponse:
    return await _team_endpoint(request, lambda ctx, _: team_service.list_members(ctx))


async def workspace_member_patch(request: Request) -> JSONResponse:
    user_id = str(request.path_params.get("user_id") or "")
    return await _team_endpoint(
        request,
        lambda ctx, body: {
            "member": team_service.update_member_role(ctx, user_id, str(body.get("role") or ""))
        },
        body=True,
    )


async def workspace_member_delete(request: Request) -> JSONResponse:
    user_id = str(request.path_params.get("user_id") or "")
    return await _team_endpoint(
        request, lambda ctx, _: {"member": team_service.remove_member(ctx, user_id)}
    )


async def workspace_invitations_get(request: Request) -> JSONResponse:
    return await _team_endpoint(request, lambda ctx, _: team_service.list_invitations(ctx))


async def workspace_invitations_post(request: Request) -> JSONResponse:
    origin = _web_origin(request)
    return await _team_endpoint(
        request,
        lambda ctx, body: team_service.create_invitation(
            ctx,
            email=str(body.get("email") or ""),
            role=str(body.get("role") or ""),
            expires_in_days=body.get("expires_in_days"),
            web_origin=origin,
        ),
        body=True,
        status_code=201,
    )


async def workspace_invitation_resend(request: Request) -> JSONResponse:
    invite_id = str(request.path_params.get("invite_id") or "")
    origin = _web_origin(request)
    # Body is optional (expiry refresh); tolerate an empty request.
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001
        raw = {}
    expires = raw.get("expires_in_days") if isinstance(raw, dict) else None
    return await _team_endpoint(
        request,
        lambda ctx, _: team_service.resend_invitation(
            ctx, invite_id, expires_in_days=expires, web_origin=origin
        ),
    )


async def workspace_invitation_cancel(request: Request) -> JSONResponse:
    invite_id = str(request.path_params.get("invite_id") or "")
    return await _team_endpoint(
        request, lambda ctx, _: team_service.cancel_invitation(ctx, invite_id)
    )


async def workspace_activity_get(request: Request) -> JSONResponse:
    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    return await _team_endpoint(
        request, lambda ctx, _: team_service.list_activity(ctx, limit=limit)
    )



async def invitations_lookup_alias(request: Request) -> JSONResponse:
    response = await auth_invitation_lookup(request)
    if response.status_code != 200:
        return response
    payload = json.loads(response.body)
    return _json({**payload, **payload.get("invitation", {})})


async def invitations_register(request: Request) -> JSONResponse:
    """Create an account from an invitation.

    Supabase auth (production): creates an *unverified* Supabase user and asks
    them to verify email, then sign in (acceptance happens at verified sign-in).
    Sandbox auth (local/tests only): possession of the emailed token verifies
    the mailbox, so the account is created and the invitation accepted at once.
    """
    if _use_supabase_auth():
        return await auth_invitation_signup(request)
    if not sandbox_jwt_permitted():
        return _json({"detail": "Invitation account creation is not available"}, 503)
    if _throttled(request, "invite-register", limit=20):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
    if not _accepted_terms(body):
        return _json(
            {"detail": "Agree to the Terms of Service and Privacy Policy to continue."},
            400,
        )
    token = str(body.get("token") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    preview = team_service.lookup_invitation(token)
    if not preview:
        return _json({"detail": "This invitation is not valid or has expired."}, 404)
    if email != str(preview["email"]).lower():
        return _json({"detail": "Use the email address this invitation was sent to."}, 400)
    try:
        _record_legal_acceptance(
            email=email,
            source="invitation",
            workspace_name=str(preview.get("workspace_name") or "") or None,
            terms_version=str(body.get("terms_version") or "") or None,
            privacy_version=str(body.get("privacy_version") or "") or None,
        )
    except legal_acceptance.LegalAcceptanceError as exc:
        return _legal_acceptance_error(exc)
    try:
        result = await run_in_threadpool(
            lambda: team_service.register_from_invitation_sandbox(
                token,
                email,
                str(body.get("password") or ""),
            )
        )
    except TeamError as exc:
        return _team_error(exc)
    except PersistenceNotConfiguredError as exc:
        return _json({"detail": str(exc)}, 503)
    return _json({"ok": True, **result, **legal_acceptance.published_versions()})


async def start_supply_refresh_worker():
    from apps.api.supply_refresh_jobs import start_worker
    start_worker(supply_refresh_worker_execute)


async def stop_supply_refresh_worker():
    from apps.api.supply_refresh_jobs import stop_worker
    stop_worker()


@asynccontextmanager
async def api_lifespan(app):
    import asyncio
    from apps.api.postgres_store import warm_home_read_pool, close_home_read_pools, close_workspace_pools
    from apps.api.workspace_store import migration_database_url

    async def warm_home_connections():
        try:
            database_url = migration_database_url()
            if database_url:
                await asyncio.to_thread(warm_home_read_pool, database_url)
                await asyncio.to_thread(get_store)
                await asyncio.to_thread(lambda: get_auth_store().ensure_schema())
        except Exception:  # noqa: BLE001
            # The normal request path can still open a connection on demand.
            logging.warning("Home read pool warm-up failed; using on-demand connections.")

    stop_procurement = asyncio.Event()

    async def procurement_projection_worker():
        if not migration_database_url():
            return
        from apps.api.procurement_projection import rebuild_one

        while not stop_procurement.is_set():
            try:
                await asyncio.to_thread(lambda: rebuild_one(get_store()))
            except Exception:
                logging.exception("Procurement projection worker failed")
            try:
                await asyncio.wait_for(stop_procurement.wait(), timeout=10)
            except TimeoutError:
                pass

    warm_task = asyncio.create_task(warm_home_connections())
    procurement_task = asyncio.create_task(procurement_projection_worker())
    from apps.api import bom_discovery_jobs, product_activity_queue
    product_activity_queue.start()
    await start_supply_refresh_worker()
    bom_discovery_jobs.start_worker()
    try:
        yield
    finally:
        product_activity_queue.stop()
        bom_discovery_jobs.stop_worker()
        await stop_supply_refresh_worker()
        stop_procurement.set()
        await procurement_task
        await warm_task
        await asyncio.to_thread(close_home_read_pools)
        await asyncio.to_thread(close_workspace_pools)


app = Starlette(
    lifespan=api_lifespan,
    routes=[
        Route("/health", health, methods=["GET"]),
        Route("/auth/config", auth_signup_config, methods=["GET"]),
        Route("/auth/signup", auth_signup, methods=["POST"]),
        Route("/auth/work-email/validate", auth_work_email_validate, methods=["POST"]),
        Route("/auth/google/complete", auth_google_signup_complete, methods=["POST"]),
        Route("/auth/login", auth_login, methods=["POST"]),
        Route("/auth/login/complete", auth_login_complete, methods=["POST"]),
        Route("/auth/logout", auth_logout, methods=["POST"]),
        Route("/auth/me", auth_me, methods=["GET"]),
        Route("/auth/smoke-login", smoke_login, methods=["POST"]),
        Route("/auth/invitations/lookup", auth_invitation_lookup, methods=["GET"]),
        Route("/auth/invitations/signup", auth_invitation_signup, methods=["POST"]),
        Route("/auth/password-reset", auth_password_reset_request, methods=["POST"]),
        Route("/auth/password-reset/complete", auth_password_reset_complete, methods=["POST"]),
        Route("/auth/password", auth_password_change, methods=["POST"]),
        Route("/auth/sessions/revoke-others", auth_sessions_revoke_others, methods=["POST"]),
        Route("/security/status", security_status_get, methods=["GET"]),
        Route("/invitations/accept", invitations_accept_post, methods=["POST"]),
        Route("/invitations/lookup", invitations_lookup_alias, methods=["GET"]),
        Route("/invitations/register", invitations_register, methods=["POST"]),
        Route("/settings/profile", profile_get, methods=["GET"]),
        Route("/settings/profile", profile_patch, methods=["PATCH", "PUT"]),
        Route("/settings/preferences", preferences_get, methods=["GET"]),
        Route("/settings/preferences", preferences_patch, methods=["PATCH", "PUT"]),
        Route("/profile", profile_get, methods=["GET"]),
        Route("/profile", profile_patch, methods=["PATCH", "PUT"]),
        Route("/preferences", preferences_get, methods=["GET"]),
        Route("/preferences", preferences_patch, methods=["PATCH", "PUT"]),
        Route("/workspaces", workspaces_get, methods=["GET"]),
        Route("/workspaces", workspaces_post, methods=["POST"]),
        Route("/workspaces/active", workspaces_active_post, methods=["POST"]),
        Route("/workspace/settings", workspace_settings_get, methods=["GET"]),
        Route("/workspace/settings", workspace_settings_patch, methods=["PATCH", "PUT"]),
        Route("/workspace/members", workspace_members_get, methods=["GET"]),
        Route("/workspace/members/{user_id}", workspace_member_patch, methods=["PATCH"]),
        Route("/workspace/members/{user_id}", workspace_member_delete, methods=["DELETE"]),
        Route("/workspace/invitations", workspace_invitations_get, methods=["GET"]),
        Route("/workspace/invitations", workspace_invitations_post, methods=["POST"]),
        Route(
            "/workspace/invitations/{invite_id}/resend",
            workspace_invitation_resend,
            methods=["POST"],
        ),
        Route(
            "/workspace/invitations/{invite_id}",
            workspace_invitation_cancel,
            methods=["DELETE"],
        ),
        Route("/workspace/activity", workspace_activity_get, methods=["GET"]),
        Route("/workspace/activity/export.csv", workspace_activity_export_get, methods=["GET"]),
        # Compatibility aliases for the Next web client / sandbox tests.
        Route("/workspaces/switch", workspaces_switch_post, methods=["POST"]),
        Route(
            "/workspace/invitations/{invite_id}/cancel",
            workspace_invitation_cancel_post,
            methods=["POST"],
        ),
        Route("/settings/security", security_status_get, methods=["GET"]),
        Route("/boms/validate", boms_validate, methods=["POST"]),
        Route("/boms/jobs/{job_id}", boms_analyze_job, methods=["GET"]),
        Route("/boms/revision-preflight", boms_revision_preflight, methods=["POST"]),
        Route("/boms/analyze", boms_analyze, methods=["POST"]),
        Route("/report-directory", report_directory_get, methods=["GET"]),
        Route("/reports", reports_list, methods=["GET"]),
        Route("/report-presets", report_presets_get, methods=["GET"]),
        Route("/report-presets", report_presets_post, methods=["POST"]),
        Route("/report-presets/{preset_id}", report_preset_delete, methods=["DELETE"]),
        Route("/reports/{analysis_id}/export.csv", reports_csv_get, methods=["GET"]),
        Route("/reports/{analysis_id}/revisions", reports_revisions_get, methods=["GET"]),
        Route("/reports/{analysis_id}/summary", report_summary_get, methods=["GET"]),
        Route("/reports/{analysis_id}/discovery-status", report_discovery_status_get, methods=["GET"]),
        Route("/reports/{analysis_id}/build", reports_build_post, methods=["POST"]),
        Route("/reports/{analysis_id}/export/{file_format}", reports_export, methods=["GET"]),
        Route("/reports/{analysis_id}", reports_get, methods=["GET"]),
        Route("/reports/{analysis_id}", reports_delete, methods=["DELETE"]),
        Route("/reports/{analysis_id}", report_display_update, methods=["PATCH"]),
        Route("/projects", projects_list, methods=["GET"]),
        Route("/projects/{project_id}", projects_update, methods=["PATCH"]),
        Route("/projects/{project_id}", projects_delete, methods=["DELETE"]),
        Route("/boms/{bom_id}", boms_update, methods=["PATCH"]),
        Route("/boms/{bom_id}", boms_delete, methods=["DELETE"]),
        Route("/workspace/home", workspace_home, methods=["GET"]),
        Route("/workspace/priority-queue", workspace_priority_queue, methods=["GET"]),
        Route("/tools/monitoring", monitoring_get, methods=["GET"]),
        Route("/tools/monitoring/command-center", monitoring_command_center_get, methods=["GET"]),
        Route("/tools/monitoring/watch/{analysis_id}", monitoring_watch_put, methods=["PUT"]),
        Route("/tools/monitoring/daily-parts/{analysis_id}", monitoring_daily_parts, methods=["GET", "PUT"]),
        Route("/tools/monitoring/live-preview", monitoring_live_preview, methods=["POST"]),
        Route("/tools/compare-parts", compare_parts_post, methods=["POST"]),
        Route("/bom/parts/compare", bom_parts_compare_post, methods=["POST"]),
        Route("/api/bom/parts/compare", bom_parts_compare_post, methods=["POST"]),
        Route("/decision-records", decision_records_get, methods=["GET"]),
        Route("/decision-records/export/{template}", decision_records_export_get, methods=["GET"]),
        Route("/decision-records", decision_records_post, methods=["POST"]),
        Route("/decision-records/share", decision_record_share_post, methods=["POST"]),
        Route("/decision-records/share/{token}", decision_record_share_get, methods=["GET"]),
        Route("/decision-records/approvers", decision_record_approver_post, methods=["POST"]),
        Route("/decision-approvals/{token}", decision_record_approver_get, methods=["GET"]),
        Route("/decision-approvals/{token}/respond", decision_record_approver_respond, methods=["POST"]),
        Route("/tools/datasheet-qa", datasheet_qa_post, methods=["POST"]),
        Route("/tools/supplier-runtime", supplier_runtime_get, methods=["GET"]),
        Route("/tools/procurement/workspace", procurement_workspace_get, methods=["GET"]),
        Route("/tools/procurement", procurement_get, methods=["GET"]),
        Route("/tools/procurement/quotes", procurement_quotes_get, methods=["GET"]),
        Route("/tools/procurement/quotes", procurement_quotes_post, methods=["POST"]),
        Route("/tools/procurement/quotes/bulk", procurement_quotes_bulk_post, methods=["POST"]),
        Route("/tools/design-impact", design_impact_get, methods=["GET"]),
        Route("/tools/cost-optimization", cost_optimization_get, methods=["GET"]),
        Route("/tools/cost-optimization/export/{format}", cost_optimization_export, methods=["POST"]),
        Route("/tools/cost-optimization/decisions", cost_optimization_decisions, methods=["GET", "POST"]),
        Route("/tools/supply-risk", supply_risk_post, methods=["POST"]),
        Route("/tools/supply-risk/refresh", supply_risk_refresh_post, methods=["POST"]),
        Route("/tools/supply-risk/refresh-jobs", supply_refresh_jobs_post, methods=["POST"]),
        Route("/tools/supply-risk/refresh-jobs", supply_refresh_jobs_latest, methods=["GET"]),
        Route("/tools/supply-risk/refresh-jobs/{job_id}", supply_refresh_jobs_get, methods=["GET"]),
        Route("/tools/supply-risk/export/{format}", supply_risk_export, methods=["POST"]),
        Route("/tools/supply-risk/scenarios", supply_risk_scenarios, methods=["GET", "POST"]),
        Route("/api/portfolio/details", portfolio_details_get, methods=["GET"]),
        Route("/api/portfolio/candidates", portfolio_candidates_post, methods=["POST"]),
        Route("/api/portfolio/summary", portfolio_summary_get, methods=["GET"]),
        Route("/tools/portfolio", portfolio_get, methods=["GET"]),
        Route("/tools/portfolio/recalculate-health", portfolio_health_recalculate_post, methods=["POST"]),
        Route("/tools/detailed-risk", detailed_risk_get, methods=["GET"]),
        Route("/tools/supplier-lookup", supplier_lookup_post, methods=["POST"]),
        Route("/tools/procurement/approved-alternate-evidence", edr_buying_evidence_post, methods=["POST"]),
        Route("/tools/find-replacement", find_replacement_post, methods=["POST"]),
        Route("/tools/ask-cadivor", ask_cadivor_post, methods=["POST"]),
        Route("/tools/monitoring/preferences", monitoring_preferences_get, methods=["GET"]),
        Route("/tools/monitoring/preferences", monitoring_preferences_put, methods=["PUT"]),
        Route("/tools/monitoring/slack", monitoring_slack_get, methods=["GET"]),
        Route("/tools/monitoring/slack", monitoring_slack_put, methods=["PUT"]),
        Route("/tools/monitoring/alerts", monitoring_alerts_get, methods=["GET"]),
        Route("/tools/monitoring/acknowledge", monitoring_acknowledge_post, methods=["POST"]),
        Route("/tools/monitoring/notify", monitoring_notify_post, methods=["POST"]),
        Route("/tools/monitoring/refresh", monitoring_refresh_post, methods=["POST"]),
        Route("/tools/monitoring/live-refresh", monitoring_live_refresh_post, methods=["POST"]),
        Route("/tools/monitoring/live-refresh-jobs", monitoring_live_refresh_job_post, methods=["POST"]),
        Route("/tools/monitoring/live-refresh-jobs/{job_id}", monitoring_live_refresh_job_get, methods=["GET"]),
        Route("/tools/monitoring/scheduled-run", monitoring_scheduled_post, methods=["POST"]),
        Route("/tools/monitoring/scheduled-run/{run_id}", monitoring_scheduled_get, methods=["GET"]),
        Route("/billing/status", billing_status_get, methods=["GET"]),
        Route("/billing/checkout", billing_checkout_post, methods=["POST"]),
        Route("/billing/addons/professional-api/checkout", billing_professional_api_addon_checkout_post, methods=["POST"]),
        Route("/billing/addons/monitored-parts/checkout", billing_monitored_parts_addon_checkout_post, methods=["POST"]),
        Route("/billing/addons/monitored-parts/remove", billing_monitored_parts_addon_remove_post, methods=["POST"]),
        Route("/billing/addons/usage-overage/checkout", billing_usage_overage_checkout_post, methods=["POST"]),
        Route("/developer/api-keys", developer_api_keys_get, methods=["GET"]),
        Route("/developer/api-keys", developer_api_keys_post, methods=["POST"]),
        Route("/developer/api-keys/{key_id}", developer_api_key_delete, methods=["DELETE"]),
        Route("/developer/webhooks", developer_webhooks_get, methods=["GET"]),
        Route("/developer/webhooks", developer_webhooks_post, methods=["POST"]),
        Route("/developer/webhooks/{webhook_id}/test", developer_webhook_test_post, methods=["POST"]),
        Route("/developer/webhooks/{webhook_id}", developer_webhook_delete, methods=["DELETE"]),
        Route("/v1/analyses", developer_api_analyze_post, methods=["POST"]),
        Route("/v1/reports", developer_api_reports_get, methods=["GET"]),
        Route("/v1/reports/{analysis_id}", developer_api_report_get, methods=["GET"]),
        Route("/v1/release-gate/{analysis_id}", developer_api_release_gate_get, methods=["GET"]),
        Route("/billing/portal", billing_portal_post, methods=["POST"]),
        Route("/billing/public-catalog", billing_public_catalog_get, methods=["GET"]),
        Route("/billing/public-addons-catalog", billing_public_addons_catalog_get, methods=["GET"]),
        Route("/billing/checkout-prep", billing_checkout_prep_post, methods=["POST"]),
        Route("/billing/one-time-report", one_time_report_status_get, methods=["GET"]),
        Route("/billing/one-time-report/checkout", one_time_report_checkout_post, methods=["POST"]),
        Route("/billing/one-time-report/{order_id}/refund", one_time_report_refund_post, methods=["POST"]),
        Route("/admin/report-pricing/provision", admin_report_pricing_provision_post, methods=["POST"]),
        Route("/plan/usage", plan_usage_get, methods=["GET"]),
        Route("/runtime/maintenance", runtime_maintenance_get, methods=["GET"]),
        Route("/public/service-status", public_service_status_get, methods=["GET"]),
        Route("/integrations/connectors", connectors_get, methods=["GET"]),
        Route("/integrations/connectors/sync", connectors_sync_post, methods=["POST"]),
        Route("/integrations/service-readiness", service_readiness_get, methods=["GET"]),
        Route("/compliance/{pack_type}", compliance_pack_get, methods=["GET"]),
        Route("/public/bom-stress/status", public_bom_stress_status, methods=["GET"]),
        Route("/public/bom-stress/audit", public_bom_stress_audit, methods=["POST"]),
        Route("/public/bom-stress/lead", public_bom_stress_lead, methods=["POST"]),
        Route("/public/bom-stress/share", public_bom_stress_share_post, methods=["POST"]),
        Route("/public/bom-stress/share/{token}", public_bom_stress_share_get, methods=["GET"]),
        Route("/public/contact", public_contact_post, methods=["POST"]),
        Route("/public/analytics", public_marketing_analytics_post, methods=["POST"]),
        *supplier_admin_routes(_auth_context_async, _use_supabase_auth, _read_json_object),
        Route("/admin/marketing-analytics", marketing_analytics_admin_get, methods=["GET"]),
        Route("/admin/public-bom-audit-completions", public_bom_audit_completions_admin_get, methods=["GET"]),
        Route("/admin/platform-settings", admin_platform_settings_get, methods=["GET"]),
        Route("/admin/platform-settings/maintenance", admin_platform_maintenance_put, methods=["PUT"]),
        Route("/admin/platform-settings/planned-maintenance", admin_platform_planned_maintenance_put, methods=["PUT"]),
        Route("/admin/account-entitlements", account_entitlements_admin_get, methods=["GET"]),
        Route("/admin/account-entitlements", account_entitlements_admin_put, methods=["PUT"]),
        Route("/telemetry/events", product_activity_post, methods=["POST"]),
        Route("/admin/users/export.csv", admin_users_export_get, methods=["GET"]),
        Route("/admin/users", admin_users_get, methods=["GET"]),
        Route("/admin/users/{target_user_id}/history", admin_user_history_get, methods=["GET"]),
        Route("/admin/users/{target_user_id}/reports/{report_id}", admin_user_report_get, methods=["GET"]),
        Route("/admin/users/{target_user_id}", admin_user_profile_get, methods=["GET"]),
        Route("/admin/users/{target_user_id}/billing", admin_user_billing_get, methods=["GET"]),
        Route("/admin/users/{target_user_id}/billing", admin_user_billing_post, methods=["POST"]),
        Route("/admin/users/{target_user_id}", admin_user_status_patch, methods=["PATCH"]),
        Route("/admin/users/{target_user_id}", admin_user_delete, methods=["DELETE"]),
        Route(
            "/public/bom-stress/verified-report",
            public_bom_stress_verified_get,
            methods=["GET"],
        ),
        Route(
            "/public/bom-stress/complete",
            public_bom_stress_complete_post,
            methods=["POST"],
        ),
        Route(
            "/public/bom-stress/verified-report/export",
            public_bom_stress_verified_export_get,
            methods=["GET"],
        ),
    ],
    middleware=[
        Middleware(RequestTimingMiddleware),
        Middleware(
            CORSMiddleware,
            allow_origins=_origins or ["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Content-Disposition", "Server-Timing"],
        )
    ],
)
