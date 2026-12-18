"""Read-only, provenance-preserving AVL views for revision-linked approvals."""
from typing import Any

CHECKS = {"manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"}


def _key(value: Any) -> str:
    return str(value or "").strip().casefold()


def _part_mpn(part: dict) -> str:
    return _key(part.get("MPN") or part.get("mpn") or part.get("Manufacturer Part Number"))


def _part_maker(part: dict) -> str:
    return _key(part.get("Manufacturer") or part.get("manufacturer") or part.get("BOM Manufacturer"))


def carried_avl_records(report: dict, ancestor_ids: set[str], records: list[dict]) -> list[dict]:
    """Project approved siblings onto the selected primary, retaining the original EDR.

    These are sourcing views, never new signed decisions. Only decisions explicitly
    linked by the saved revision and scoped to an ancestor can supply backups.
    """
    analysis_id = str(report.get("analysis_id") or report.get("id") or "")
    linked = set(report.get("used_decision_ids") or []) | set(report.get("applied_decision_ids") or [])
    parts = [p for p in report.get("parts", []) if isinstance(p, dict)]
    present = {_part_mpn(p): p for p in parts if _part_mpn(p)}
    result = []
    if not analysis_id or not linked:
        return result
    for record in records:
        rid = str(record.get("id") or record.get("decision_id") or "")
        source_id = str(record.get("analysis_id") or "")
        if (not rid or rid not in linked or source_id not in ancestor_ids
                or record.get("decision") != "approve_alternate"
                or record.get("decision_candidate_scope") != "all_selected"
                or not str(record.get("reviewer") or "").strip()
                or not CHECKS.issubset(record.get("validation_checks") or [])):
            continue
        # A later disposition for the source part supersedes this approval.
        # Missing timestamps make ordering ambiguous, so do not carry it.
        peers = [r for r in records if r is not record and str(r.get("analysis_id") or "") == source_id
                 and _key(r.get("part_a")) == _key(record.get("part_a"))]
        created = str(record.get("created_at") or "")
        if peers and (not created or any(not r.get("created_at") or str(r["created_at"]) >= created for r in peers)):
            continue
        snapshot = record.get("comparison_snapshot") or {}
        entries = snapshot.get("candidate_snapshots") or []
        by_mpn = {_key(e.get("part_b")): e for e in entries if isinstance(e, dict) and _key(e.get("part_b"))}
        selected = list(dict.fromkeys(_key(m) for m in record.get("decision_candidate_mpns") or [] if _key(m)))
        original = _key(record.get("part_a"))
        installed = [m for m in selected if m in present]
        if original in present or len(installed) != 1 or len(selected) < 2:
            continue
        primary = installed[0]
        primary_entry = by_mpn.get(primary, {})
        maker = str(primary_entry.get("manufacturer_b") or "").strip()
        if not maker or (_part_maker(present[primary]) and _part_maker(present[primary]) != _key(maker)):
            continue
        backups = [by_mpn[m] for m in selected if m != primary and m in by_mpn
                   and str(by_mpn[m].get("manufacturer_b") or "").strip()]
        if not backups:
            continue
        first = backups[0]
        result.append({
            **record, "analysis_id": analysis_id, "revision": report.get("revision"),
            "part_a": primary_entry["part_b"], "manufacturer_a": maker,
            "part_b": first["part_b"], "manufacturer_b": first["manufacturer_b"],
            "decision_candidate_scope": "all_selected" if len(backups) > 1 else "primary",
            "decision_candidate_mpns": [e["part_b"] for e in backups],
            "comparison_snapshot": {**snapshot, "candidate_snapshots": backups,
                                    "supplier_evidence": first.get("supplier_evidence")},
            "carried_avl_backup": True, "source_analysis_id": source_id, "source_decision_id": rid,
        })
    return result


def approved_alternates_metadata(report: dict, ancestor_ids: set[str], records: list[dict]) -> list[dict]:
    """Persist references to approved backups without creating new sign-offs."""
    metadata = []
    for carried in carried_avl_records(report, ancestor_ids, records):
        for entry in (carried.get("comparison_snapshot") or {}).get("candidate_snapshots") or []:
            if not isinstance(entry, dict):
                continue
            metadata.append({
                "primary_mpn": carried["part_a"],
                "alternate_mpn": entry["part_b"],
                "manufacturer": entry["manufacturer_b"],
                "source_analysis_id": carried["source_analysis_id"],
                "source_decision_id": carried["source_decision_id"],
                "status": "approved",
            })
    return metadata
