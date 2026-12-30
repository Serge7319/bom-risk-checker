"""Workspace-scoped portfolio rollup over indexed, saved report projections."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

_PRICING = (Path(__file__).parent / "schema" / "report_pricing.sql").read_text().strip()
# Only the latest visible analysis per project contributes to portfolio spend.
# Restrict JSON expansion and quote selection before computing prices.
_PRICING = (_PRICING
    .replace("WHERE r.workspace_id = %(workspace)s",
             "WHERE r.workspace_id = %(workspace)s AND r.id IN (SELECT id FROM latest)")
    .replace("WHERE workspace_id = %(workspace)s",
             "WHERE workspace_id = %(workspace)s AND analysis_id IN (SELECT id FROM latest)")
    .replace("WHERE p.workspace_id = %(workspace)s",
             "WHERE p.workspace_id = %(workspace)s AND p.analysis_id IN (SELECT id FROM latest)"))
_SQL = (Path(__file__).parent / "schema" / "portfolio_summary.sql").read_text().replace(
    "/* REPORT_PRICING */", _PRICING)


def portfolio_summary(*, workspace_id: str, store: Any, _include_parts: bool = False) -> dict:
    if getattr(store, "backend", "") == "postgres":
        wid = store._require_workspace(workspace_id)
        with store._connect() as conn:
            return {"ok": True, **conn.execute(_SQL, {"workspace": wid}).fetchone()["summary"]}
    # Local file-backed development has no SQL projection.
    from apps.api.report_visibility import customer_visible_analyses
    from apps.api.sandbox_auth import is_production_runtime
    analyses, lines = store.analyses_and_parts(workspace_id=workspace_id)
    analyses = customer_visible_analyses(analyses, production=is_production_runtime())
    analyses.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    latest = {}
    for row in analyses:
        latest.setdefault(str(row.get("project_id") or row.get("project_name") or row["id"]), row)
    ids = {str(r["id"]) for r in latest.values()}
    by_mpn: dict[str, list[dict]] = defaultdict(list)
    priced = 0
    total = 0.0
    line_count = 0
    for row in lines:
        if str(row.get("analysis_id")) not in ids:
            continue
        mpn = str(row.get("mpn") or row.get("MPN") or row.get("Part Number") or "").strip().upper()
        if not mpn or mpn in {"UNKNOWN", "N/A", "NAN"}:
            continue
        by_mpn[mpn].append(row)
        line_count += 1
        try:
            qty = float(row.get("quantity") or row.get("Quantity") or row.get("qty") or 0)
            price = float(row.get("unit_price") or row.get("Unit Price") or 0)
            if qty > 0 and price > 0 and str(row.get("unit_price_currency") or row.get("currency") or "").upper() == "USD":
                total += qty * price
                priced += 1
        except (TypeError, ValueError):
            pass
    from apps.api.report_directory import directory
    directory_rows = directory(store=store, workspace_id=workspace_id, production=is_production_runtime())
    current_rows = [r for r in directory_rows if str(r["id"]) in ids]
    total = sum(r.get("total_cost") or 0 for r in current_rows)
    priced = sum(r.get("priced_lines") or 0 for r in current_rows)
    projects_by_id = {str(r["id"]): r for r in latest.values()}
    def num(v):
        try:
            return float(v) if v is not None and str(v) != "" else None
        except (ValueError, TypeError):
            return None
    parts = []
    for mpn, rows in by_mpn.items():
        affected = {}
        for row in rows:
            aid = str(row["analysis_id"])
            a = projects_by_id[aid]
            pid = str(a.get("project_id") or a.get("project_name") or aid)
            affected[pid] = {"project_id": pid, "analysis_id": aid, "project": a.get("project_name") or "Unassigned project"}
        scores = [n for r in rows if (n := num(r.get("risk_score") or r.get("Risk Score"))) is not None]
        lifecycle = " ".join(str(r.get("lifecycle_status") or r.get("Lifecycle Status") or "").lower() for r in rows)
        obsolete = any(x in lifecycle for x in ("obsolete", "eol", "discontinued"))
        nrnd = any(x in lifecycle for x in ("nrnd", "not recommended"))
        active = not obsolete and not nrnd and all(str(r.get("lifecycle_status") or "").lower().startswith("active") for r in rows)
        def values(*keys):
            return [n for r in rows if (n := num(next((r[k] for k in keys if r.get(k) is not None), None))) is not None]
        stocks = values("stock", "stock_available", "total_market_stock")
        sources = values("supplier_count", "Supplier Sources")
        leads = values("lead_time_weeks", "Lead Time Weeks")
        parts.append({"mpn": mpn, "manufacturer": rows[0].get("manufacturer"), "projects": len(affected),
            "quantity": sum(num(r.get("quantity") or r.get("Quantity")) or 0 for r in rows),
            "risk_score": max(scores, default=None), "obsolete": obsolete, "nrnd": nrnd, "active": active,
            "stock": min(stocks, default=None), "sources": min(sources, default=None),
            "lead_weeks": max(leads, default=None), "affected": list(affected.values()),
            "datasheet_urls": sorted({str(r.get("datasheet_url") or r.get("Datasheet URL") or "") for r in rows} - {""})})
    shared = sorted((p for p in parts if p["projects"] >= 2), key=lambda p: (-(p["quantity"] or 0), -p["projects"], p["mpn"]))
    def project(row):
        return {**row, "project": row.get("project_label") or row.get("project_name") or "Unassigned project"}
    return {**({"_parts": parts} if _include_parts else {}), "ok": True, "projects": [project(r) for r in latest.values()], "history": [project(r) for r in analyses], "shared": shared,
        "blockers": [p for p in shared if p["obsolete"] or (p["risk_score"] or 0) >= 60][:3],
        "spend": {"total": total if priced else None, "priced": priced, "lines": line_count},
        "metrics": {"unique_parts": len(parts), "assessed": sum(p["risk_score"] is not None for p in parts),
            "high": sum((p["risk_score"] or 0) >= 60 for p in parts),
            "medium": sum(30 <= (p["risk_score"] or 0) < 60 for p in parts),
            "low": sum(p["risk_score"] is not None and p["risk_score"] < 30 for p in parts),
            "active": sum(p["active"] for p in parts), "nrnd": sum(p["nrnd"] and not p["obsolete"] for p in parts),
            "obsolete": sum(p["obsolete"] for p in parts),
            "lifecycle_unknown": sum(not (p["active"] or p["nrnd"] or p["obsolete"]) for p in parts),
            "zero_stock": None, "single_source": None, "worst_lead": None},
        "decisions": {}, "alerts": {}, "monitoring": {}}


def _pooling_evidence_sql() -> str:
    """Compare saved, same-supplier USD tiers for separate and pooled project quantities."""
    return """(
      WITH quantities AS (
        SELECT analysis_id, sum(quantity) AS qty FROM lines
        WHERE mpn = page.mpn AND lower(coalesce(manufacturer,'')) = lower(coalesce(page.manufacturer,''))
        GROUP BY analysis_id HAVING sum(quantity) > 0
      ), offers AS (
        SELECT DISTINCT ON (lower(q.payload->>'supplier')) q.payload,
          q.payload->>'supplier' AS supplier,
          coalesce(cadivor_portfolio_number(q.payload->>'minimum_order_quantity'), 1) AS moq
        FROM migration_procurement_quotes q JOIN latest l ON l.id = q.analysis_id
        WHERE q.workspace_id = %(workspace)s AND upper(q.requested_mpn) = page.mpn
          AND lower(q.requested_manufacturer) = lower(coalesce(page.manufacturer,''))
          AND q.payload->>'identity_status' = 'exact_part' AND q.payload->>'currency' = 'USD'
          AND coalesce(q.payload->>'supplier','') <> ''
          AND (coalesce(q.payload->>'valid_until','') = '' OR q.payload->>'valid_until' >= to_char(current_date,'YYYY-MM-DD'))
        ORDER BY lower(q.payload->>'supplier'), q.created_at DESC, q.id DESC
      ), tiers AS (
        SELECT o.supplier, o.moq, cadivor_portfolio_number(b->>'quantity') AS qty,
          cadivor_portfolio_number(b->>'unit_price') AS price
        FROM offers o CROSS JOIN LATERAL jsonb_array_elements(
          CASE WHEN jsonb_typeof(o.payload->'price_breaks') = 'array'
            THEN o.payload->'price_breaks' ELSE '[]'::jsonb END) b
      ), costs AS (
        SELECT t.supplier, t.moq, sum(q.qty * t.price) AS separate_cost, count(*) AS covered
        FROM quantities q CROSS JOIN LATERAL (
          SELECT DISTINCT ON (supplier) supplier, moq, price FROM tiers
          WHERE qty <= q.qty AND price > 0 AND q.qty >= moq
          ORDER BY supplier, qty DESC
        ) t GROUP BY t.supplier, t.moq
      ), pooled AS (
        SELECT DISTINCT ON (supplier) supplier, price, moq FROM tiers
        WHERE qty <= page.quantity AND price > 0 AND page.quantity >= moq
        ORDER BY supplier, qty DESC
      )
      SELECT jsonb_build_object('supplier', c.supplier, 'currency', 'USD',
        'separate_cost', c.separate_cost, 'pooled_cost', p.price * page.quantity,
        'savings', c.separate_cost - p.price * page.quantity)
      FROM costs c JOIN pooled p ON p.supplier = c.supplier AND p.moq = c.moq
      WHERE c.covered = (SELECT count(*) FROM quantities) AND c.covered >= 2
        AND page.quantity = (SELECT sum(qty) FROM quantities)
        AND c.separate_cost > p.price * page.quantity
      ORDER BY c.separate_cost - p.price * page.quantity DESC LIMIT 1
    )"""


def portfolio_details(*, workspace_id: str, store: Any, kind: str, offset: int = 0) -> dict:
    if kind not in {"risk", "lifecycle", "sourcing", "shared", "decisions", "alerts"}:
        raise ValueError("Unsupported portfolio detail")
    offset = max(0, min(int(offset), 1_000_000))
    if getattr(store, "backend", "") != "postgres":
        if kind in {"decisions", "alerts"}:
            return {"rows": [], "has_more": False}
        parts = portfolio_summary(workspace_id=workspace_id, store=store, _include_parts=True)["_parts"]
        predicates = {
            "risk": lambda p: (p["risk_score"] or 0) >= 30,
            "lifecycle": lambda p: p["obsolete"] or p["nrnd"],
            "sourcing": lambda p: p["stock"] == 0 or p["sources"] == 1 or (p["lead_weeks"] or 0) > 12,
            "shared": lambda p: p["projects"] >= 2,
        }
        rows = [p for p in parts if predicates[kind](p)]
        order = {"risk": lambda p: -(p["risk_score"] or 0),
                 "lifecycle": lambda p: (not p["obsolete"], -(p["risk_score"] or 0)),
                 "sourcing": lambda p: -(p["lead_weeks"] if p["lead_weeks"] is not None else -1),
                 "shared": lambda p: -(p["quantity"] or 0)}
        rows.sort(key=order[kind])
        return {"rows": rows[offset:offset + 100], "has_more": len(rows) > offset + 100}
    wid = store._require_workspace(workspace_id)
    # Share the same latest-project selection as the summary.
    prefix = _SQL.split(", metrics AS (", 1)[0]
    filters = {
        "risk": ("risk_score >= 30", "risk_score DESC NULLS LAST, mpn"),
        "lifecycle": ("obsolete OR nrnd", "obsolete DESC, risk_score DESC NULLS LAST, mpn"),
        "sourcing": ("stock = 0 OR sources = 1 OR lead_weeks > 12", "lead_weeks DESC NULLS LAST, risk_score DESC NULLS LAST, mpn"),
        "shared": ("projects >= 2", "quantity DESC NULLS LAST, projects DESC, mpn"),
    }
    if kind in filters:
        condition, ordering = filters[kind]
        pooling = _pooling_evidence_sql() if kind == "shared" else "NULL::jsonb"
        query = prefix + f""", page AS (
          SELECT * FROM parts WHERE ({condition})
          ORDER BY {ordering} LIMIT 101 OFFSET %(offset)s
        ) SELECT to_jsonb(page) || jsonb_build_object(
          'pooling_opportunity', {pooling},
          'lifecycle_status', CASE WHEN obsolete THEN 'Obsolete / EOL' WHEN nrnd THEN 'NRND'
            WHEN active THEN 'Active' ELSE 'Unverified' END,
          'datasheet_urls', coalesce((
            SELECT jsonb_agg(DISTINCT url) FROM (
              SELECT coalesce(nullif(r.payload->'parts'->(p.line_no::int - 1)->>'datasheet_url',''),
                nullif(r.payload->'parts'->(p.line_no::int - 1)->>'Datasheet URL','')) AS url
              FROM lines p JOIN migration_reports r ON r.id = p.analysis_id AND r.workspace_id = %(workspace)s
              WHERE p.mpn = page.mpn
            ) links WHERE url ~ '^https?://'
          ), '[]'::jsonb)) AS item FROM page ORDER BY {ordering}"""
    else:
        table = "migration_decision_records" if kind == "decisions" else "migration_monitoring_alerts"
        query = prefix + f""" SELECT jsonb_build_object('id', d.id, 'analysis_id', d.analysis_id,
          'project', l.project, 'created_at', d.created_at, 'payload', d.payload) AS item
          FROM {table} d JOIN latest l ON l.id = d.analysis_id
          WHERE d.workspace_id = %(workspace)s ORDER BY d.created_at DESC, d.id
          LIMIT 101 OFFSET %(offset)s"""
    with store._connect() as conn:
        rows = conn.execute(query, {"workspace": wid, "offset": offset}).fetchall()
    return {"rows": [r["item"] for r in rows[:100]], "has_more": len(rows) > 100}
