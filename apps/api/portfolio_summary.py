"""Workspace-scoped portfolio rollup over indexed, saved report projections."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

_SQL = (Path(__file__).parent / "schema" / "portfolio_summary.sql").read_text().replace("/* REPORT_PRICING */", (Path(__file__).parent / "schema" / "report_pricing.sql").read_text().strip())


def portfolio_summary(*, workspace_id: str, store: Any) -> dict:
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
        parts.append({"mpn": mpn, "manufacturer": rows[0].get("manufacturer"), "projects": len(affected),
            "quantity": sum(num(r.get("quantity") or r.get("Quantity")) or 0 for r in rows),
            "risk_score": max(scores, default=None), "obsolete": obsolete, "nrnd": nrnd, "active": active,
            "stock": None, "sources": None, "lead_weeks": None, "affected": list(affected.values())})
    shared = sorted((p for p in parts if p["projects"] >= 2), key=lambda p: -p["projects"])
    def project(row):
        return {**row, "project": row.get("project_label") or row.get("project_name") or "Unassigned project"}
    return {"ok": True, "projects": [project(r) for r in latest.values()], "history": [project(r) for r in analyses], "shared": shared,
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


def portfolio_details(*, workspace_id: str, store: Any, kind: str, offset: int = 0) -> dict:
    if kind not in {"risk", "lifecycle", "sourcing", "decisions", "alerts"}:
        raise ValueError("Unsupported portfolio detail")
    offset = max(0, min(int(offset), 1_000_000))
    if getattr(store, "backend", "") != "postgres":
        return {"rows": [], "has_more": False}
    wid = store._require_workspace(workspace_id)
    # Share the same latest-project selection as the summary.
    prefix = _SQL.split(", metrics AS (", 1)[0]
    filters = {
        "risk": "risk_score IS NOT NULL OR obsolete",
        "lifecycle": "obsolete OR nrnd OR NOT active",
        "sourcing": "stock = 0 OR sources = 1 OR lead_weeks IS NOT NULL",
    }
    if kind in filters:
        query = prefix + """, page AS (
          SELECT * FROM parts WHERE (""" + filters[kind] + """)
          ORDER BY risk_score DESC NULLS LAST, mpn LIMIT 101 OFFSET %(offset)s
        ) SELECT to_jsonb(page) AS item FROM page"""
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
