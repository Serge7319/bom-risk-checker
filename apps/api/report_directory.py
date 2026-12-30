"""Workspace-scoped report directory and editable snapshot labels."""
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Any

from apps.api.report_visibility import customer_visible_analyses

SQL = (Path(__file__).parent / "schema" / "report_directory.sql").read_text().replace("/* REPORT_PRICING */", (Path(__file__).parent / "schema" / "report_pricing.sql").read_text().strip())


def _subtotal(report: dict, quotes: list[dict]) -> tuple[float | None, int, set[str]]:
    from apps.api.supply_refresh import snapshot_key

    def number(value):
        try:
            n = float(value)
            return n if isfinite(n) and n > 0 else None
        except (TypeError, ValueError, OverflowError):
            return None

    def timestamp(value):
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, OverflowError):
            return 0

    latest = {}
    for quote in sorted(quotes, key=lambda q: timestamp(q.get("created_at")), reverse=True):
        if quote.get("identity_status") != "exact_part" or quote.get("currency") != "USD":
            continue
        if quote.get("valid_until") and str(quote["valid_until"]) < date.today().isoformat():
            continue
        key = (str(quote.get("requested_mpn") or "").casefold(), str(quote.get("requested_manufacturer") or "").casefold())
        latest.setdefault(key, quote)
    total, priced, mpns = 0.0, 0, set()
    for part in report.get("parts") or []:
        if not isinstance(part, dict):
            continue
        mpn = str(part.get("mpn") or part.get("MPN") or part.get("Part Number") or "").strip()
        maker = str(part.get("manufacturer") or part.get("Manufacturer") or "").strip()
        if not mpn:
            continue
        mpns.add(mpn.upper())
        qty = number(part.get("quantity") or part.get("Quantity"))
        if not qty:
            continue
        quote = latest.get((mpn.casefold(), maker.casefold())) or {}
        live = (report.get("supply_risk_live_evidence") or {}).get(snapshot_key(mpn, maker)) or {}
        live_price = number(live.get("unit_price")) if live.get("supplier_data_verified") and live.get("currency") == "USD" else None
        quote_price = None
        if (number(quote.get("minimum_order_quantity")) or 1) <= qty:
            breaks = [(number(b.get("quantity")), number(b.get("unit_price"))) for b in quote.get("price_breaks") or [] if isinstance(b, dict)]
            applicable = [(q, v) for q, v in breaks if q and v and q <= qty]
            if applicable:
                quote_price = max(applicable)[1]
        if live_price and timestamp(report.get("supply_risk_live_evidence_updated_at")) > timestamp(quote.get("created_at")):
            quote_price = live_price
        base = number(part.get("unit_price") or part.get("Unit Price")) if str(part.get("unit_price_currency") or part.get("currency") or "").upper() == "USD" and part.get("unit_price_known") is not False else None
        price = quote_price or live_price or base
        if price:
            total += qty * price
            priced += 1
    return (total if priced else None), priced, mpns


def directory(*, store: Any, workspace_id: str, production: bool) -> list[dict]:
    if getattr(store, "backend", "") == "postgres":
        cached_sql = (Path(__file__).parent / "schema" / "report_directory_cached.sql").read_text()
        with store._connect() as conn:
            version = conn.execute(
                "SELECT generation FROM migration_report_directory_versions WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchone()
            generation = int(version["generation"]) if version else 0
            cached = conn.execute(cached_sql, {"workspace": workspace_id, "generation": generation}).fetchall()
            if all(row["cached_id"] is not None for row in cached):
                rows = [{k: v for k, v in row.items() if k != "cached_id"} for row in cached]
            else:
                # The first read after an evidence change builds the scalar projection.
                # A concurrent change advances the generation and invalidates this build.
                rows = conn.execute(SQL, {"workspace": workspace_id}).fetchall()
                with conn.cursor() as cursor:
                    cursor.executemany(
                        """INSERT INTO migration_report_directory_metrics
                        (workspace_id,generation,as_of,analysis_id,total_cost,priced_lines,
                         projected_lines,mpns,exportable,updated_at)
                        VALUES (%s,%s,current_date,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT DO NOTHING""",
                        [(workspace_id, generation, str(r["id"]), r["total_cost"], r["priced_lines"],
                          r["projected_lines"], r["mpns"], r["exportable"], r["updated_at"]) for r in rows],
                    )
                conn.execute(
                    "DELETE FROM migration_report_directory_metrics WHERE workspace_id=%s "
                    "AND (generation < %s OR as_of < current_date - 1)",
                    (workspace_id, generation),
                )
        result = []
        for row in rows:
            item = dict(row)
            for key in ("created_at", "updated_at", "revision_created_at"):
                if hasattr(item.get(key), "isoformat"):
                    item[key] = item[key].isoformat()
            result.append(item)
        return result

    # File-backed development stores do not have the indexed projection.
    rows = customer_visible_analyses(store.list_reports(workspace_id=workspace_id), production=production)
    projects = {str(p["id"]): p for p in store.list_projects(workspace_id=workspace_id)}
    boms = {str(b["id"]): b for p in projects.values() for b in p.get("boms", [])}
    result = []
    for row in rows:
        aid = str(row.get("id") or row.get("analysis_id") or "")
        report = store.get_report(aid, workspace_id=workspace_id) or {}
        parts = report.get("parts") or []
        quotes = store.list_procurement_quotes(workspace_id=workspace_id, analysis_id=aid)
        cost, priced, mpns = _subtotal(report, quotes)
        project = projects.get(str(row.get("project_id")), {})
        bom = boms.get(str(row.get("bom_id")), {})
        result.append({**row, "id": aid, "project_name": project.get("name") or row.get("project_name"),
                       "bom_name": bom.get("name") or row.get("bom_name"),
                       "display_name": report.get("display_name"), "total_cost": cost,
                       "priced_lines": priced, "projected_lines": len(parts), "exportable": bool(parts), "mpns": sorted(mpns)})
    return sorted(result, key=lambda r: (str(r.get("created_at") or ""), r["id"]), reverse=True)


def rename_snapshot(*, store: Any, workspace_id: str, analysis_id: str, name: str) -> dict | None:
    name = name.strip()
    if not name or len(name) > 160:
        raise ValueError("Report title must be between 1 and 160 characters.")
    return store.rename_report_display(analysis_id, workspace_id=workspace_id, name=name)
