"""Super-admin supplier health endpoints. Dashboard reads never contact suppliers."""
import logging

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from apps.api import supabase_auth
from integrations import supplier_health
from integrations.supplier_request_manager import shared_state

LOG = logging.getLogger(__name__)


def _response(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


def _is_super_admin(user_id):
    if not user_id:
        return False
    result = (supabase_auth._service_role_client().table("cadivor_platform_roles")
              .select("user_id").eq("user_id", str(user_id)).eq("role", "super_admin")
              .limit(1).execute())
    return bool(result.data)


def supplier_admin_routes(auth_context, use_supabase_auth, read_json):
    async def authorize(request):
        ctx, denied = await auth_context(request, enforce_maintenance=False)
        if denied or not ctx:
            return None, denied or _response({"detail": "Unauthorized"}, 401)
        if not use_supabase_auth() or ctx.get("platform_role") != "admin":
            return None, _response({"detail": "Super-admin access is required."}, 403)
        try:
            supabase_auth.require_admin_assurance(request.headers.get("authorization", "").removeprefix("Bearer ").strip())
            if not await run_in_threadpool(_is_super_admin, ctx.get("user_id")):
                return None, _response({"detail": "Super-admin access is required."}, 403)
        except supabase_auth.AuthError as exc:
            return None, _response({"detail": exc.detail}, exc.status_code)
        except Exception:  # noqa: BLE001
            LOG.exception("supplier_admin_authorization_failed")
            return None, _response({"detail": "Super-admin access could not be verified."}, 503)
        return ctx, None

    async def get_health(request):
        _, denied = await authorize(request)
        if denied:
            return denied
        try:
            data = await run_in_threadpool(lambda: supplier_health.snapshot(shared_state()))
        except Exception:  # noqa: BLE001
            LOG.exception("supplier_health_read_failed")
            return _response({"detail": "Supplier health is temporarily unavailable."}, 503)
        return _response({"ok": True, **data})

    async def update_cap(request):
        ctx, denied = await authorize(request)
        if denied:
            return denied
        body, bad = await read_json(request)
        if bad or body is None:
            return bad or _response({"detail": "Invalid JSON."}, 400)
        if "daily_cap" not in body:
            return _response({"detail": "Daily cap is required."}, 400)
        try:
            await run_in_threadpool(lambda: supplier_health.update_cap(
                shared_state(), request.path_params["provider"], body["daily_cap"], str(ctx["user_id"])))
        except ValueError as exc:
            return _response({"detail": str(exc)}, 400)
        except Exception:  # noqa: BLE001
            LOG.exception("supplier_health_cap_update_failed")
            return _response({"detail": "The daily cap could not be saved."}, 503)
        return _response({"ok": True})

    async def clear_cooldown(request):
        ctx, denied = await authorize(request)
        if denied:
            return denied
        body, bad = await read_json(request)
        if bad or body is None:
            return bad or _response({"detail": "Invalid JSON."}, 400)
        if body.get("confirmation") != "CLEAR LOCAL COOLDOWN":
            return _response({"detail": "Confirmation is required."}, 400)
        try:
            cleared = await run_in_threadpool(lambda: supplier_health.clear_local_cooldown(
                shared_state(), request.path_params["provider"], str(ctx["user_id"])))
        except ValueError as exc:
            return _response({"detail": str(exc)}, 400)
        except Exception:  # noqa: BLE001
            LOG.exception("supplier_health_cooldown_clear_failed")
            return _response({"detail": "The local cooldown could not be cleared."}, 503)
        return _response({"ok": True, "cleared": cleared})

    return [
        Route("/admin/supplier-health", get_health, methods=["GET"]),
        Route("/admin/supplier-health/{provider}/cap", update_cap, methods=["PUT"]),
        Route("/admin/supplier-health/{provider}/clear-local-cooldown", clear_cooldown, methods=["POST"]),
    ]
