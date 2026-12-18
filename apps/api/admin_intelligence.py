"""Super-admin activity inspection across workspace Postgres and Supabase audits."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from apps.api import supabase_auth, workspace_store
from apps.api.json_safe import json_safe

LOG = logging.getLogger(__name__)
CLIENT_EVENTS = {"page_view", "page_duration", "feature_opened"}
KNOWN_PAGES = {
    "/", "/free-audit", "/public-bom-audit", "/signup", "/login", "/bom-analyzer",
    "/monitoring", "/find-replacement", "/reports", "/ask-cadivor", "/compare-parts",
    "/datasheet-qa", "/procurement", "/design-impact", "/cost-optimization", "/supply-risk",
    "/portfolio-intelligence", "/apis", "/settings", "/single-bom-report", "/priority-queue",
    "/engineering-intelligence", "/evidence-review", "/admin/users", "/admin/platform",
    "/admin/entitlements", "/admin/marketing-analytics",
}


def safe_page(page: str) -> str:
    if page in KNOWN_PAGES:
        return page
    for prefix in ("/reports/", "/decision-approval/", "/decision-share/", "/audit-share/"):
        if page.startswith(prefix):
            return prefix + "_id"
    return "/_other"


def csv_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def acquisition_source(identity: dict[str, Any], audits: list[dict[str, Any]]) -> str:
    if identity.get("source"):
        return str(identity["source"])[:80]
    utm = identity.get("utm") or {}
    if isinstance(utm, dict) and utm.get("utm_source"):
        return str(utm["utm_source"])[:80]
    def timestamp(value: Any) -> float:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            return float("inf")
    signup = timestamp(identity.get("signup_at"))
    if signup != float("inf") and any(timestamp(a.get("created_at")) <= signup for a in audits):
        return "Free Audit Unlock"
    return "Google" if identity.get("provider") == "google" else "Direct Trial"


def authorize(token: str, action: str, target: str | None = None) -> None:
    if supabase_auth._rpc(token, "cadivor_super_admin_authorize", {
        "action_name": action, "target_id": target,
    }) is not True:
        raise supabase_auth.AuthError("Super-admin access is required.", 403)


def _connection():
    store = workspace_store.get_store()
    if getattr(store, "backend", "") != "postgres":
        raise RuntimeError("Activity history requires the durable workspace database.")
    return store._connect()


def record(ctx: dict[str, Any], event: str, *, page: str = "", session: str = "",
           duration: int = 0, metadata: dict[str, Any] | None = None) -> None:
    """Record server-derived identity. Telemetry failures must not break a user workflow."""
    try:
        from psycopg.types.json import Jsonb
        with _connection() as conn:
            conn.execute(
                "INSERT INTO migration_user_product_events "
                "(user_id,workspace_id,event_type,page,session_id,duration_ms,metadata) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (str(ctx["user_id"]), str(ctx.get("workspace_id") or ""), event,
                 page or None, session or None, max(0, min(duration, 1800000)),
                 Jsonb(metadata or {})),
            )
    except Exception:  # noqa: BLE001
        LOG.exception("product_activity_record_failed")


def client_event(ctx: dict[str, Any], body: dict[str, Any]) -> None:
    event = str(body.get("event") or "")
    page = str(body.get("page") or "")
    session = str(body.get("session_id") or "")
    if event not in CLIENT_EVENTS or not re.fullmatch(r"/[A-Za-z0-9/_-]{0,159}", page):
        raise ValueError("Invalid activity event.")
    if not re.fullmatch(r"[a-f0-9-]{36}", session):
        raise ValueError("Invalid activity session.")
    try:
        duration = int(body.get("duration_ms") or 0) if event == "page_duration" else 0
    except (ValueError, TypeError):
        raise ValueError("Invalid activity duration.") from None
    record(ctx, event, page=safe_page(page), session=session, duration=duration)


def _free_history(email: str) -> list[dict[str, Any]]:
    client = supabase_auth._service_role_client()
    rows = []
    offset = 0
    while True:
        batch = (client.table("cadivor_public_bom_leads")
                 .select("report_id,created_at,completed_at,row_count,high_risk_count,source,qa_mode,filename")
                 .eq("work_email", email.lower()).order("created_at", desc=True)
                 .range(offset, offset + 499).execute().data or [])
        rows.extend(batch)
        if len(batch) < 500:
            break
        offset += 500
    retained = {}
    for start in range(0, len(rows), 100):
        ids = [str(row["report_id"]) for row in rows[start:start + 100]]
        reports = (client.table("cadivor_public_bom_stress_tests")
                   .select("id,filename,full_enriched_at").in_("id", ids).execute().data or [])
        retained.update({str(row["id"]): row for row in reports})
    return [{
        "kind": "free_audit", "id": str(row["report_id"]),
        "project_name": row.get("filename"),
        "filename": row.get("filename"),
        "total_parts": row.get("row_count"), "created_at": row.get("created_at"),
        "health_score": None, "high_risk_count": row.get("high_risk_count"),
        "available": str(row["report_id"]) in retained,
        "completed_at": row.get("completed_at"), "source": row.get("source"),
    } for row in rows if not row.get("qa_mode") and row.get("completed_at")]


def _identity(user_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    client = supabase_auth._service_role_client()
    response = client.auth.admin.get_user_by_id(user_id)
    user = response.user
    if not user or str(user.id) != user_id or not user.email:
        raise KeyError("Account not found.")
    profile = (client.table("users").select("id,email,role,plan,trial_ends_at")
               .eq("id", user_id).limit(1).execute().data or [])
    data = dict(profile[0]) if profile else {"id": user_id, "email": user.email}
    meta = user.user_metadata or {}
    app_meta = user.app_metadata or {}
    attribution = meta.get("cadivor_marketing_attribution") or {}
    stored = (client.table("cadivor_signup_attribution").select("source,utm")
              .eq("user_id", user_id).limit(1).execute().data or [])
    if stored:
        attribution = stored[0].get("utm") or attribution
    return data, {"email": user.email.lower(), "provider": app_meta.get("provider"),
                  "signup_at": json_safe(user.created_at),
                  "last_sign_in_at": json_safe(getattr(user, "last_sign_in_at", None)),
                  "source": stored[0].get("source") if stored else None,
                  "utm": attribution if isinstance(attribution, dict) else {}}


def _workspace_history(user_id: str) -> dict[str, Any]:
    # New uploads have explicit actor attribution. Legacy single-member workspaces
    # can be associated with their sole member. Shared legacy records remain unassigned.
    owned = """
      SELECT a.* FROM migration_analyses a WHERE
        EXISTS (SELECT 1 FROM migration_user_product_events e
          WHERE e.user_id = %s AND e.event_type = 'bom_uploaded'
            AND e.workspace_id = a.workspace_id AND e.metadata->>'analysis_id' = a.id)
        OR (
          EXISTS (SELECT 1 FROM migration_workspace_members m
            WHERE m.workspace_id = a.workspace_id AND m.user_id = %s AND m.role = 'owner')
          AND (SELECT count(*) FROM migration_workspace_members m
            WHERE m.workspace_id = a.workspace_id) = 1
          AND NOT EXISTS (SELECT 1 FROM migration_user_product_events e
            WHERE e.event_type = 'bom_uploaded' AND e.workspace_id = a.workspace_id
              AND e.metadata->>'analysis_id' = a.id)
        )
    """
    with _connection() as conn:
        boms = conn.execute(
            "WITH owned AS (" + owned + ") SELECT id,workspace_id,project_name,filename,"
            "total_parts,created_at,health_score,high_risk_count FROM owned ORDER BY created_at DESC",
            (user_id, user_id)).fetchall()
        decisions = conn.execute(
            "SELECT id,workspace_id,analysis_id,created_at,payload->>'decision' AS decision,"
            "payload->>'part_a' AS part_a,payload AS record FROM migration_decision_records "
            "WHERE payload->>'created_by' = %s ORDER BY created_at DESC", (user_id,)).fetchall()
        events = conn.execute(
            "SELECT id,event_type,page,session_id,duration_ms,metadata,created_at "
            "FROM migration_user_product_events WHERE user_id = %s ORDER BY created_at DESC, id DESC",
            (user_id,)).fetchall()
        credits = conn.execute(
            "SELECT coalesce(sum(used_credits),0) AS total FROM migration_ai_credit_usage WHERE user_id=%s",
            (user_id,)).fetchone()["total"]
    return {"boms": [dict(b, kind="bom", available=True) for b in boms],
            "decisions": decisions, "events": events, "credits": int(credits)}


def _latest_activity_timestamp(values: list[Any]) -> str | None:
    candidates = []
    for value in values:
        if not value:
            continue
        try:
            parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            candidates.append((parsed, json_safe(value)))
        except (ValueError, TypeError):
            continue
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def history(user_id: str) -> dict[str, Any]:
    profile, identity = _identity(user_id)
    free = _free_history(identity["email"])
    data = _workspace_history(user_id)
    events = data["events"]
    timeline = events + [{
        "id": "free-" + b["id"], "event_type": "free_audit_requested", "page": "/free-audit",
        "session_id": None, "duration_ms": 0, "metadata": {"parts": b.get("total_parts")},
        "created_at": b.get("created_at"),
    } for b in free]
    timeline.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    source = acquisition_source(identity, free)
    plan = profile.get("plan") or "Free Audit Only"
    return json_safe({
        "overview": {**profile, "email": identity["email"],
            "company_domain": identity["email"].split("@")[-1], "source": source,
            "utm": identity["utm"], "plan": plan,
            "last_active_at": _latest_activity_timestamp(
                [event.get("created_at") for event in events]
                + [profile.get("last_active_at"), identity.get("last_sign_in_at")]
            ),
            "credits": data["credits"],
            "supplier_lookups": sum(e["event_type"] == "supplier_lookup" for e in events)},
        "boms": data["boms"] + free, "decisions": data["decisions"],
        "events": timeline,
        "counts": {"boms": len(data["boms"]), "free_audits": len(free),
            "parts": sum(int(b.get("total_parts") or 0) for b in data["boms"] + free),
            "exports": sum(e["event_type"] == "report_exported" for e in events),
            "checkout": any(e["event_type"] == "checkout_started" for e in events)},
    })


def inspect_report(user_id: str, kind: str, report_id: str) -> dict[str, Any] | None:
    profile, identity = _identity(user_id)
    if kind == "free_audit":
        if not any(r["id"] == report_id for r in _free_history(identity["email"])):
            return None
        rows = (supabase_auth._service_role_client().table("cadivor_public_bom_stress_tests")
                .select("id,filename,row_count,results,created_at,full_enriched_at")
                .eq("id", report_id).eq("work_email", identity["email"]).limit(1).execute().data or [])
        return rows[0] if rows else None
    if kind != "bom":
        return None
    for row in _workspace_history(user_id)["boms"]:
        if row["id"] == report_id:
            return workspace_store.get_store().get_report(report_id, workspace_id=row["workspace_id"])
    return None


def lead_rows(users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate the authorized export in batches across both databases."""
    if not users:
        return []
    client = supabase_auth._service_role_client()
    identities: dict[str, dict[str, Any]] = {}
    leads: dict[str, list[dict[str, Any]]] = {}
    for start in range(0, len(users), 100):
        ids = [str(u["id"]) for u in users[start:start + 100]]
        batch = client.rpc("cadivor_lead_identities", {"ids": ids}).execute().data or []
        identities.update({str(row["id"]): row for row in batch})
        emails = [row["email"] for row in batch if row.get("email")]
        if not emails:
            continue
        offset = 0
        while True:
            rows = (client.table("cadivor_public_bom_leads")
                    .select("work_email,row_count,created_at,completed_at,qa_mode")
                    .in_("work_email", emails).not_.is_("completed_at", "null")
                    .range(offset, offset + 499).execute().data or [])
            for row in rows:
                if not row.get("qa_mode"):
                    leads.setdefault(str(row["work_email"]).lower(), []).append(row)
            if len(rows) < 500:
                break
            offset += 500
    ids = [str(u["id"]) for u in users]
    with _connection() as conn:
        totals = conn.execute("""
          WITH requested AS (SELECT unnest(%s::text[]) AS uid),
          owned AS (
            SELECT r.uid, a.id, a.total_parts FROM requested r JOIN migration_analyses a ON
              EXISTS (SELECT 1 FROM migration_user_product_events e
                WHERE e.user_id=r.uid AND e.event_type='bom_uploaded'
                  AND e.workspace_id=a.workspace_id AND e.metadata->>'analysis_id'=a.id)
              OR (EXISTS (SELECT 1 FROM migration_workspace_members m
                  WHERE m.user_id=r.uid AND m.workspace_id=a.workspace_id AND m.role='owner')
                AND (SELECT count(*) FROM migration_workspace_members m
                  WHERE m.workspace_id=a.workspace_id)=1
                AND NOT EXISTS (SELECT 1 FROM migration_user_product_events e
                  WHERE e.event_type='bom_uploaded' AND e.workspace_id=a.workspace_id
                    AND e.metadata->>'analysis_id'=a.id))
          ), bom_totals AS (
            SELECT uid, count(*) AS boms, coalesce(sum(total_parts),0) AS parts FROM owned GROUP BY uid
          ), activity AS (
            SELECT user_id, max(created_at) AS last_active,
              count(*) FILTER (WHERE event_type='report_exported') AS exports,
              bool_or(event_type='checkout_started') AS checkout
            FROM migration_user_product_events WHERE user_id = ANY(%s::text[]) GROUP BY user_id
          )
          SELECT r.uid, b.boms, b.parts, a.last_active, a.exports, a.checkout
          FROM requested r LEFT JOIN bom_totals b ON b.uid=r.uid
          LEFT JOIN activity a ON a.user_id=r.uid
        """, (ids, ids)).fetchall()
    by_user = {row["uid"]: row for row in totals}
    result = []
    for user in users:
        uid = str(user["id"])
        identity = identities.get(uid) or {}
        email = str(identity.get("email") or user.get("email") or "").lower()
        if not email:
            continue
        activity = by_user.get(uid) or {}
        audits = leads.get(email, [])
        utm = identity.get("utm") or {}
        source = acquisition_source(identity, audits)
        plan = str(user.get("plan") or "")
        result.append({
            "Email": email, "Company Domain": email.partition("@")[2],
            "Role": user.get("role"),
            "Plan Tier": "Trial" if plan == "Trial" else
                "Free Audit Only" if plan in {"", "Free", "Subscription inactive", "Free Audit Only"} else
                "Paid" if plan in {"Starter", "Professional", "Business", "Enterprise"} else plan,
            "Account Status": user.get("account_status"), "Signup Date": user.get("signup_at"),
            "Last Active": _latest_activity_timestamp([
                activity.get("last_active"), user.get("last_active_at"),
                identity.get("last_sign_in_at"), user.get("last_sign_in_at"),
            ]),
            "Acquisition Source / UTM": " | ".join([source] + [
                f"{k}={str(v)[:80]}" for k, v in sorted(utm.items()) if k.startswith("utm_")]),
            "Total BOMs Analyzed": int(activity.get("boms") or 0), "Free Audits Run": len(audits),
            "Total Parts Checked": int(activity.get("parts") or 0) + sum(int(a.get("row_count") or 0) for a in audits),
            "Reports Exported": int(activity.get("exports") or 0),
            "Checkout Started (Yes/No)": "Yes" if activity.get("checkout") else "No",
        })
    return result
