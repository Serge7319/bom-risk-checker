Warning: truncated output (original token count: 87999)
Total output lines: 8016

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
from datetime import datetime, timedelta, timezone
from functools import wraps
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

from apps.api import migration_tools  # noqa: E402
from apps.api.report_visibility import (
    customer_visible_analyses,
    customer_visible_projects,
    is_internal_test_fixture_analysis,
)  # noqa: E402
from apps.api.synthetic_analyze import (  # noqa: E402
    PersistenceVerifyError,
    analyze_upload,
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
from apps.api import supabase_auth  # noqa: E402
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
        return await run_in_threadpool(handler, *args, **kwargs)

    return wrapped


def _get_visible_report(analysis_id: str, *, workspace_id: str) -> dict[str, Any] | None:
    report = get_report(analysis_id, workspace_id=workspace_id)
    if report and is_production_runtime() and is_internal_test_fixture_analysis(report):
        return None
    return report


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
    return JSONResponse(data, status_code=status_code)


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


def _auth_context(
    request: Request, *, enforce_maintenance: bool = True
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
            ctx = supabase_auth.resolve_bearer(token)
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
    payload["entitlement_overrides"] = plan_limits.account_feature_overrides(
        str(payload.get("user_id") or "")
    )
    return payload, None



async def _auth_context_async(
    request: Request, *, enforce_maintenance: bool = True
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Resolve user/workspace auth without blocking concurrent API requests."""
    return await run_in_threadpool(
        _auth_context, request, enforce_maintenance=enforce_maintenance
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


async def auth_login(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"detail": "Invalid JSON"}, 400)
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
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


async def auth_signup(request: Request) -> JSONResponse:
    if not _use_supabase_auth() or not supabase_auth.signup_enabled():
        return _json({"detail": "Self-serve signup is not enabled"}, 503)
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
        email_n, workspace_n, captcha_token = supabase_auth.validate_signup_fields(
            str(body.get("email") or ""),
            str(body.get("password") or ""),
            str(body.get("workspace_name") or ""),
            captcha_token=str(body.get("captcha_token") or "") or None,
        )
    except AuthError as exc:
        return _json({"detail": exc.detail}, exc.status_code)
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
    if derived_from_analysis_id:
        source_report = _get_visible_report(
            derived_from_analysis_id, workspace_id=ctx["workspace_id"]
        )
        if not source_report:
            return _json({"detail": "Source BOM report not found"}, 404)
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
        if unique_part_count > 100:
            return _json(
                {
                    "code": "one_time_report_size_limit",
                    "detail": (
                        f"This BOM has {unique_part_count} unique components. "
                        "The existing one-time report covers up to 100."
                    ),
                    "limits": exc.limits,
                    "one_time_report": {"href": "/single-bom-report", "max_components": 100},
                },
                402,
            )
        try:
            purchase, purchase_status = one_time_report_service.request_action(
                access_token=request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
                action="reserve",
                payload={"analysis_id": analysis_id},
            )
        except one_time_report_service.OneTimeReportServiceError:
            purchase, purchase_status = {}, 503
        if purchase_status == 200 and purchase.get("ok") and purchase.get("order_id"):
            reserved_order_id = str(purchase["order_id"])
        else:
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
            progress_callback=progress_callback,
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
def reports_list(request: Request) -> JSONResponse:
    ctx, denied = _auth_context(request)
    if denied or not ctx:
        return denied or _json({"detail": "Unauthorized"}, 401)
    persistence = describe_persistence()
    try:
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
    except WorkspaceAccessEr…57999 tokens truncated…r _json({"detail": "Unauthorized"}, 401)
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
    result = monitoring_scheduler.run_live_analysis_refresh(
        ctx["workspace_id"], analysis_id, part_number=part_number
    )
    status = 200 if result.get("ok") else (404 if result.get("status") == "not_found" else 409)
    return _json(result, status)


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
    if _throttled(request, "password-reset", limit=5):
        return _json({"detail": "Too many requests. Try again shortly."}, 429)
    body, bad = await _read_json_object(request)
    if bad is not None or body is None:
        return bad or _json({"detail": "Invalid JSON"}, 400)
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


app = Starlette(
    routes=[
        Route("/health", health, methods=["GET"]),
        Route("/auth/config", auth_signup_config, methods=["GET"]),
        Route("/auth/signup", auth_signup, methods=["POST"]),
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
        Route("/boms/analyze", boms_analyze, methods=["POST"]),
        Route("/reports", reports_list, methods=["GET"]),
        Route("/report-presets", report_presets_get, methods=["GET"]),
        Route("/report-presets", report_presets_post, methods=["POST"]),
        Route("/report-presets/{preset_id}", report_preset_delete, methods=["DELETE"]),
        Route("/reports/{analysis_id}/export.csv", reports_csv_get, methods=["GET"]),
        Route("/reports/{analysis_id}/revisions", reports_revisions_get, methods=["GET"]),
        Route("/reports/{analysis_id}/build", reports_build_post, methods=["POST"]),
        Route("/reports/{analysis_id}/export/{file_format}", reports_export, methods=["GET"]),
        Route("/reports/{analysis_id}", reports_get, methods=["GET"]),
        Route("/reports/{analysis_id}", reports_delete, methods=["DELETE"]),
        Route("/projects", projects_list, methods=["GET"]),
        Route("/projects/{project_id}", projects_update, methods=["PATCH"]),
        Route("/projects/{project_id}", projects_delete, methods=["DELETE"]),
        Route("/boms/{bom_id}", boms_update, methods=["PATCH"]),
        Route("/boms/{bom_id}", boms_delete, methods=["DELETE"]),
        Route("/workspace/home", workspace_home, methods=["GET"]),
        Route("/workspace/priority-queue", workspace_priority_queue, methods=["GET"]),
        Route("/tools/monitoring", monitoring_get, methods=["GET"]),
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
        Route("/tools/supply-risk/export/{format}", supply_risk_export, methods=["POST"]),
        Route("/tools/supply-risk/scenarios", supply_risk_scenarios, methods=["GET", "POST"]),
        Route("/tools/portfolio", portfolio_get, methods=["GET"]),
        Route("/tools/portfolio/recalculate-health", portfolio_health_recalculate_post, methods=["POST"]),
        Route("/tools/detailed-risk", detailed_risk_get, methods=["GET"]),
        Route("/tools/supplier-lookup", supplier_lookup_post, methods=["POST"]),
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
        Route("/admin/marketing-analytics", marketing_analytics_admin_get, methods=["GET"]),
        Route("/admin/public-bom-audit-completions", public_bom_audit_completions_admin_get, methods=["GET"]),
        Route("/admin/platform-settings", admin_platform_settings_get, methods=["GET"]),
        Route("/admin/platform-settings/maintenance", admin_platform_maintenance_put, methods=["PUT"]),
        Route("/admin/platform-settings/planned-maintenance", admin_platform_planned_maintenance_put, methods=["PUT"]),
        Route("/admin/account-entitlements", account_entitlements_admin_get, methods=["GET"]),
        Route("/admin/account-entitlements", account_entitlements_admin_put, methods=["PUT"]),
        Route("/admin/users", admin_users_get, methods=["GET"]),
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
        Middleware(
            CORSMiddleware,
            allow_origins=_origins or ["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Content-Disposition"],
        )
    ],
)
