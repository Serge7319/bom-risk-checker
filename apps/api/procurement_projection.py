"""Persisted Procurement Advisor results over saved, workspace-scoped evidence.

The database generation covers report and quote changes. Time boundaries cover
supplier evidence that can change classification without a database write.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from apps.api.evidence_contract import _CURRENT_FIELD_MAX_AGE_SECONDS
from apps.api.legacy_supplier_workflow import configured_supplier_count
from apps.api.report_visibility import is_internal_test_fixture_analysis
from apps.api.request_timing import add as add_timing
from apps.api.sandbox_auth import is_production_runtime

LOG = logging.getLogger(__name__)
# Bump when the output contract, scoring, or evidence policy changes.
VERSION = 2

# The workspace table and offer drawer use these fields. Detailed evidence
# remains available from the full Procurement endpoint and the saved report.
_WORKSPACE_PART_FIELDS = frozenset({
    "mpn", "MPN", "manufacturer", "Manufacturer", "description", "category",
    "quantity", "quantity_per_parent", "lifecycle", "lifecycle_status",
    "lifecycle_conflict", "risk_level", "recommendation", "supplier",
    "lead_time_weeks", "price_source", "evidence_class",
})
_WORKSPACE_OFFER_FIELDS = frozenset({
    "supplier", "distributor", "source", "offered_mpn", "mpn", "part_number",
    "offered_manufacturer", "manufacturer", "currency", "product_url",
    "retrieved_at", "stock", "region", "quote_reference", "unit_price",
    "minimum_order_quantity", "pack_quantity", "lead_time_weeks", "evidence_class",
    "is_current", "price_verified", "stock_verified", "lead_time_verified",
    "price_break_quantity", "valid_until",
})


def procurement_workspace_view(projection: dict | None) -> dict | None:
    """Keep the workspace response small while preserving buying and drawer inputs."""
    if projection is None:
        return None
    result = dict(projection)
    parts = []
    for part in projection.get("parts") or []:
        if not isinstance(part, dict):
            continue
        compact = {key: value for key, value in part.items()
                   if key in _WORKSPACE_PART_FIELDS and value is not None}
        offers = []
        for offer in part.get("supplier_offers") or []:
            if not isinstance(offer, dict):
                continue
            item = {key: value for key, value in offer.items()
                    if key in _WORKSPACE_OFFER_FIELDS and value is not None and value != ""}
            if isinstance(offer.get("price_breaks"), list) and offer["price_breaks"]:
                item["price_breaks"] = [
                    {key: tier[key] for key in ("quantity", "unit_price") if key in tier}
                    for tier in offer["price_breaks"] if isinstance(tier, dict)
                ]
            offers.append(item)
        compact["supplier_offers"] = offers
        parts.append(compact)
    result["parts"] = parts
    return result


def _workspace_payload(projection: dict) -> dict:
    from apps.api.procurement_planning import catalog_default_plans

    compact = procurement_workspace_view(projection)
    if compact and compact.get("ok"):
        compact["default_catalog_plans"] = catalog_default_plans(compact.get("parts") or [])
    return compact


def _workspace_summary(workspace: dict) -> dict:
    """Small initial view. Quotes and engineering decisions are handled by the full view."""
    from apps.api.procurement_planning import _options

    plans = workspace.get("default_catalog_plans")
    parts = workspace.get("parts") or []
    if not isinstance(plans, dict) or any(
        not isinstance(plans.get(strategy), list) or len(plans[strategy]) != len(parts)
        for strategy in ("low-cost", "fastest", "resilient")
    ):
        return {"requires_full": True}
    summaries = {}
    rows = []
    options = [_options(part) for part in parts]
    for strategy, selections in plans.items():
        totals, suppliers = {}, set()
        ready = 0
        for selected in selections:
            if not isinstance(selected, dict):
                continue
            currency = selected["currency"]
            totals[currency] = totals.get(currency, 0) + selected["extendedPrice"]
            suppliers.add(selected["supplier"].casefold())
            ready += 1
        summaries[strategy] = {"ready": ready, "totals": totals, "suppliers": len(suppliers)}
    for i, part in enumerate(parts):
        selected = plans["low-cost"][i]
        offer = None
        if isinstance(selected, dict):
            index = selected.get("index")
            if not isinstance(index, int) or not 0 <= index < len(options[i]):
                return {"requires_full": True}
            offer = options[i][index]
        rows.append({
            "mpn": part.get("mpn") or part.get("MPN"),
            "manufacturer": part.get("manufacturer") or part.get("Manufacturer"),
            "category": part.get("category"), "quantity": part.get("quantity"),
            "lifecycle": part.get("lifecycle") or part.get("lifecycle_status"),
            "risk_level": part.get("risk_level"),
            "offer": ({k: offer.get(k) for k in ("supplier", "currency", "extendedPrice",
                       "purchaseQuantity", "stock", "leadTimeWeeks")} if offer else None),
        })
    return {
        "requires_full": False, "analysis_id": workspace.get("analysis_id"),
        "project_name": workspace.get("project_name"), "bom_name": workspace.get("bom_name"),
        "filename": workspace.get("filename"), "revision": workspace.get("revision"),
        "gap": workspace.get("gap"), "plans": summaries, "parts": rows,
    }


def get_procurement_summary(store, workspace_id: str, analysis_id: str) -> dict:
    """Read the small cached view, filling older cache entries without changing their generation."""
    wid = store._require_workspace(workspace_id)
    key = _cache_key()
    with store._connect() as conn:
        row = conn.execute(
            """SELECT p.summary_payload,
                      CASE WHEN p.summary_payload IS NULL THEN p.workspace_payload END AS workspace_payload,
                      p.generation
               FROM migration_procurement_projections p
               JOIN migration_procurement_projection_versions v
                 ON v.workspace_id=p.workspace_id AND v.analysis_id=p.analysis_id
                AND v.generation=p.generation
               WHERE p.workspace_id=%s AND p.analysis_id=%s AND p.cache_key=%s
                 AND p.valid_until > NOW()""", (wid, analysis_id, key),
        ).fetchone()
    if row and row["summary_payload"] is not None:
        return _decode(row["summary_payload"])
    if row and row["workspace_payload"] is not None:
        summary = _workspace_summary(_decode(row["workspace_payload"]))
        with store._connect() as conn:
            conn.execute(
                """UPDATE migration_procurement_projections SET summary_payload=%s::jsonb
                   WHERE workspace_id=%s AND analysis_id=%s AND generation=%s AND cache_key=%s
                     AND valid_until > NOW() AND summary_payload IS NULL""",
                (json.dumps(summary, allow_nan=False), wid, analysis_id, row["generation"], key),
            )
        return summary
    workspace = get_procurement_projection(store, wid, analysis_id, workspace=True)
    return _workspace_summary(workspace) if workspace.get("ok") else {"requires_full": True}


def procurement_summary_context(store, workspace_id: str, requested: str, *, production: bool) -> dict:
    """Read selector, authorization-scoped overlay presence and warm summary together."""
    wid = store._require_workspace(workspace_id)
    with store._connect() as conn:
        row = conn.execute(
            """WITH visible AS (
                 SELECT a.id, coalesce(p.name, a.project_name) AS project_name,
                        coalesce(b.name, a.bom_name, a.filename) AS bom_name,
                        a.revision, a.created_at
                 FROM migration_analyses a
                 LEFT JOIN migration_projects p ON p.id=a.project_id AND p.workspace_id=a.workspace_id
                 LEFT JOIN migration_boms b ON b.id=a.bom_id AND b.workspace_id=a.workspace_id
                 LEFT JOIN migration_portfolio_snapshots s ON s.analysis_id=a.id AND s.workspace_id=a.workspace_id
                 WHERE a.workspace_id=%s AND (NOT %s OR NOT coalesce(s.internal_fixture, false))
               ), chosen AS (
                 SELECT id FROM visible ORDER BY (id=%s) DESC, created_at DESC, id DESC LIMIT 1
               )
               SELECT coalesce((SELECT jsonb_agg(jsonb_build_object(
                   'id', id, 'project_name', project_name, 'bom_name', bom_name, 'revision', revision
                 ) ORDER BY created_at DESC, id DESC) FROM visible), '[]'::jsonb) AS reports,
                 (SELECT id FROM chosen) AS selected,
                 EXISTS(SELECT 1 FROM migration_procurement_quotes q, chosen c
                   WHERE q.workspace_id=%s AND q.analysis_id=c.id) OR
                 EXISTS(SELECT 1 FROM migration_decision_records d, chosen c
                   WHERE d.workspace_id=%s AND d.analysis_id=c.id) AS has_overlays,
                 (SELECT jsonb_build_object('payload', p.summary_payload, 'generation', p.generation)
                    FROM migration_procurement_projections p
                    JOIN migration_procurement_projection_versions v
                      ON v.workspace_id=p.workspace_id AND v.analysis_id=p.analysis_id AND v.generation=p.generation
                    JOIN chosen c ON c.id=p.analysis_id
                   WHERE p.workspace_id=%s AND p.cache_key=%s AND p.valid_until > NOW()) AS summary""",
            (wid, production, requested, wid, wid, wid, _cache_key()),
        ).fetchone()
    reports = row["reports"]
    selected = row["selected"] or ""
    cached = row["summary"] or {}
    summary = cached.get("payload")
    if selected and row["has_overlays"]:
        summary = {"requires_full": True}
    elif selected and summary is None:
        summary = get_procurement_summary(store, wid, selected)
    if selected and summary and not summary.get("requires_full"):
        links = summary.get("_has_decision_links")
        if links is None:
            # Older projections need one report reference read. Future requests
            # use the generation-scoped flag without decompressing report JSON.
            reference = store.get_report_reference(selected, workspace_id=wid)
            if reference is None or cached.get("generation") is None:
                summary = {"requires_full": True}
            else:
                links = bool(reference.get("used_decision_ids") or reference.get("applied_decision_ids"))
                with store._connect() as conn:
                    updated = conn.execute(
                        """UPDATE migration_procurement_projections p
                           SET summary_payload=jsonb_set(p.summary_payload, '{_has_decision_links}', %s::jsonb)
                           WHERE p.workspace_id=%s AND p.analysis_id=%s AND p.generation=%s
                             AND p.summary_payload IS NOT NULL
                             AND EXISTS(SELECT 1 FROM migration_procurement_projection_versions v
                               WHERE v.workspace_id=p.workspace_id AND v.analysis_id=p.analysis_id
                                 AND v.generation=p.generation)""",
                        (json.dumps(links), wid, selected, cached["generation"]),
                    ).rowcount
                if not updated:
                    summary = {"requires_full": True}
        if links:
            summary = {"requires_full": True}
        elif summary:
            summary = {k: v for k, v in summary.items() if k != "_has_decision_links"}
    return {"reports": reports, "analysis_id": selected,
            "requested_analysis_available": not requested or any(r["id"] == requested for r in reports),
            "summary": summary}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cache_key() -> str:
    # The number of configured suppliers affects the response's mode and gap.
    return f"{VERSION}:{int(is_production_runtime())}:{configured_supplier_count()}"


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def evidence_deadline(report: dict, *, now: datetime) -> datetime:
    """Find the earliest possible evidence transition, including future readings.

    Examine nested offers and stock/lifecycle observations as well as row-level
    timestamps. The conservative set of limits follows the evidence contract.
    """
    deadline = datetime(9999, 1, 1, tzinfo=timezone.utc)
    limits = set(_CURRENT_FIELD_MAX_AGE_SECONDS.values())
    pending: list[Any] = [report.get("parts") or [], report.get("supply_risk_live_evidence") or {}]
    seen: set[datetime] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, (dict, list, tuple)):
                    pending.append(item)
                elif isinstance(item, str) and isinstance(key, str) and (
                    "offer" in key.casefold() or "evidence" in key.casefold()
                ) and item.lstrip().startswith(("[", "{")):
                    try:
                        pending.append(json.loads(item))
                    except (ValueError, TypeError):
                        pass
                elif isinstance(key, str) and (
                    key.casefold().replace(" ", "_").endswith("retrieved_at")
                    or key.casefold().replace(" ", "_") in {
                        "sourcing_updated_at", "updated_at", "timestamp", "observed_at"
                    }
                ):
                    stamp = _timestamp(item)
                    if stamp is not None:
                        seen.add(stamp)
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
    for stamp in seen:
        if stamp > now:
            deadline = min(deadline, stamp)
        for limit in limits:
            # Price and stock selection can use fractional seconds, so expire
            # at the earliest boundary even when another rule rounds down.
            try:
                boundary = stamp + timedelta(seconds=limit)
            except OverflowError:
                continue
            if now < boundary:
                deadline = min(deadline, boundary)
    return deadline


def _decode(value: Any) -> dict:
    return json.loads(value) if isinstance(value, str) else dict(value)


def _source(store, workspace_id: str, analysis_id: str) -> dict | None:
    # Read the payload and its generation in the same database snapshot.
    with store._connect() as conn:
        row = conn.execute(
            """SELECT r.payload, v.generation FROM migration_reports r
               JOIN migration_procurement_projection_versions v
                 ON v.workspace_id=r.workspace_id AND v.analysis_id=r.id
               WHERE r.workspace_id=%s AND r.id=%s""",
            (workspace_id, analysis_id),
        ).fetchone()
        if row is None:
            # Preserve the store's access-denied behavior for another workspace.
            store._report_exists(conn, analysis_id, workspace_id)
    return {"report": _decode(row["payload"]), "generation": row["generation"]} if row else None


def _cached(store, workspace_id: str, analysis_id: str, key: str, *, workspace: bool = False) -> dict | None:
    column = "workspace_payload" if workspace else "payload"
    with store._connect() as conn:
        row = conn.execute(
            f"""SELECT p.{column} AS payload FROM migration_procurement_projections p
               JOIN migration_procurement_projection_versions v
                 ON v.workspace_id=p.workspace_id AND v.analysis_id=p.analysis_id
                AND v.generation=p.generation
               WHERE p.workspace_id=%s AND p.analysis_id=%s
                 AND p.cache_key=%s AND p.valid_until > NOW()""",
            (workspace_id, analysis_id, key),
        ).fetchone()
    if not row or row["payload"] is None:
        return None
    payload = _decode(row["payload"])
    if not workspace:
        _refresh_age_labels(payload, now=_now())
    return payload


def _refresh_age_labels(payload: dict, *, now: datetime) -> None:
    """Keep the displayed age of cached evidence accurate between transitions."""
    for part in payload.get("parts") or []:
        fields = ((part.get("evidence") or {}).get("fields") or {}) if isinstance(part, dict) else {}
        for field in fields.values() if isinstance(fields, dict) else ():
            if not isinstance(field, dict) or "age_seconds" not in field:
                continue
            stamp = _timestamp(field.get("retrieved_at"))
            if stamp is None or stamp > now:
                continue
            age = int((now - stamp).total_seconds())
            field["age_seconds"] = age
            gap = field.get("gap")
            if isinstance(gap, str) and field.get("freshness") == "stale":
                hours = age // 3600
                label = f"{hours} hours" if hours < 48 else f"{age // 86400} days"
                field["gap"] = re.sub(
                    r"Supplier snapshot is \d+ (?:hours|days) old;",
                    f"Supplier snapshot is {label} old;", gap,
                )


def _save(store, workspace_id: str, analysis_id: str, generation: int, key: str,
          deadline: datetime, payload: dict, *, report: dict | None = None) -> bool:
    from apps.api.json_safe import json_safe

    encoded = json.dumps(json_safe(payload), allow_nan=False)
    workspace = _workspace_payload(payload)
    workspace_encoded = json.dumps(json_safe(workspace), allow_nan=False)
    summary = _workspace_summary(workspace)
    if report is not None:
        summary["_has_decision_links"] = bool(report.get("used_decision_ids") or report.get("applied_decision_ids"))
    summary_encoded = json.dumps(json_safe(summary), allow_nan=False)
    with store._connect() as conn:
        result = conn.execute(
            """INSERT INTO migration_procurement_projections
                 (workspace_id, analysis_id, generation, cache_key, valid_until, payload, workspace_payload, summary_payload)
               SELECT %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb
               FROM migration_procurement_projection_versions v
               WHERE v.workspace_id=%s AND v.analysis_id=%s AND v.generation=%s
                 AND %s > NOW()
               ON CONFLICT (workspace_id, analysis_id) DO UPDATE SET
                 generation=EXCLUDED.generation, cache_key=EXCLUDED.cache_key,
                 valid_until=EXCLUDED.valid_until, payload=EXCLUDED.payload,
                 workspace_payload=EXCLUDED.workspace_payload, summary_payload=EXCLUDED.summary_payload, built_at=NOW()
               WHERE migration_procurement_projections.generation <= EXCLUDED.generation""",
            (workspace_id, analysis_id, generation, key, deadline, encoded, workspace_encoded, summary_encoded,
             workspace_id, analysis_id, generation, deadline),
        )
        return result.rowcount > 0


def _build(store, workspace_id: str, analysis_id: str, key: str) -> dict | None:
    from apps.api.migration_tools import _build_procurement_payload, _procurement_not_found

    source = _source(store, workspace_id, analysis_id)
    if source is None:
        return None
    report = source["report"]
    started = _now()
    deadline = evidence_deadline(report, now=started)
    build_started = time.perf_counter()
    try:
        if is_production_runtime() and is_internal_test_fixture_analysis(report):
            payload = _procurement_not_found(analysis_id)
        else:
            payload = _build_procurement_payload(report)
    finally:
        elapsed = time.perf_counter() - build_started
        add_timing("procurement_build", elapsed)
        add_timing("compute", elapsed)
    if not _save(store, workspace_id, analysis_id, source["generation"], key, deadline, payload, report=report):
        return None
    return payload


def get_procurement_projection(store, workspace_id: str, analysis_id: str, *, workspace: bool = False) -> dict:
    """Fast path reads only the projection. A cold or expired entry is rebuilt."""
    from apps.api.migration_tools import _procurement_not_found

    wid = store._require_workspace(workspace_id)
    key = _cache_key()
    read_started = time.perf_counter()
    try:
        cached = _cached(store, wid, analysis_id, key, workspace=workspace)
    finally:
        add_timing("procurement_cache_read", time.perf_counter() - read_started)
    if cached is not None:
        add_timing("procurement_cache_hit", 0)
        return cached
    add_timing("procurement_cache_miss", 0)
    # A concurrent evidence update or expiry can invalidate a build. Retry
    # against the new snapshot once, then return a fresh uncached result.
    for _ in range(2):
        built = _build(store, wid, analysis_id, key)
        if built is not None:
            return _workspace_payload(built) if workspace else built
    source = _source(store, wid, analysis_id)
    if source is None or (is_production_runtime() and is_internal_test_fixture_analysis(source["report"])):
        return _procurement_not_found(analysis_id)
    from apps.api.migration_tools import _build_procurement_payload
    payload = _build_procurement_payload(source["report"])
    return _workspace_payload(payload) if workspace else payload


def rebuild_one(store) -> bool:
    """Lease at most one missing or expired projection across all API replicas."""
    key = _cache_key()
    token = str(uuid.uuid4())
    with store._connect() as conn:
        row = conn.execute(
            """WITH candidate AS (
                 SELECT v.workspace_id, v.analysis_id
                 FROM migration_procurement_projection_versions v
                 LEFT JOIN migration_procurement_projections p
                   ON p.workspace_id=v.workspace_id AND p.analysis_id=v.analysis_id
                 WHERE (v.lease_until IS NULL OR v.lease_until < NOW())
                   AND (v.retry_after IS NULL OR v.retry_after < NOW())
                   AND (p.analysis_id IS NULL OR p.generation<>v.generation
                        OR p.cache_key<>%s OR p.valid_until <= NOW())
                 ORDER BY v.last_attempt_at NULLS FIRST, v.workspace_id, v.analysis_id
                 FOR UPDATE OF v SKIP LOCKED LIMIT 1
               )
               UPDATE migration_procurement_projection_versions v
               SET lease_token=%s, lease_until=NOW()+INTERVAL '2 minutes', last_attempt_at=NOW()
               FROM candidate c
               WHERE v.workspace_id=c.workspace_id AND v.analysis_id=c.analysis_id
               RETURNING v.workspace_id, v.analysis_id""", (key, token),
        ).fetchone()
    if not row:
        return False
    wid, aid = row["workspace_id"], row["analysis_id"]
    failed = False
    try:
        _build(store, wid, aid, key)
    except Exception:
        failed = True
        LOG.exception("Procurement projection rebuild failed for analysis %s", aid)
    finally:
        with store._connect() as conn:
            conn.execute(
                """UPDATE migration_procurement_projection_versions
                   SET lease_token=NULL, lease_until=NULL,
                       retry_after=CASE WHEN %s THEN NOW()+INTERVAL '1 minute' ELSE NULL END
                   WHERE workspace_id=%s AND analysis_id=%s AND lease_token=%s""",
                (failed, wid, aid, token),
            )
    return True

