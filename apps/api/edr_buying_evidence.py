"""Refresh supplier evidence for workspace-scoped approved EDR candidates."""
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def refresh_approved_evidence(
    records: list[dict[str, Any]],
    lookup: Callable[[str, str], dict[str, Any]],
    public_evidence: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    tasks = []
    checks = {"manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"}
    for record in records:
        if record.get("decision") != "approve_alternate" or not checks.issubset(record.get("validation_checks") or []):
            continue
        record_id = str(record.get("id") or record.get("decision_id") or "")
        if not record_id or not record.get("reviewer"):
            continue
        snapshot = record.get("comparison_snapshot") or {}
        entries = (snapshot.get("candidate_snapshots") or []) if isinstance(snapshot, dict) else []
        selected = (record.get("decision_candidate_mpns") or []) if record.get("decision_candidate_scope") == "all_selected" else [record.get("part_b")]
        for mpn in selected:
            if not isinstance(mpn, str) or not mpn.strip():
                continue
            entry = next((e for e in entries if isinstance(e, dict) and str(e.get("part_b") or "").casefold() == mpn.casefold()), {})
            maker = str(entry.get("manufacturer_b") or (record.get("manufacturer_b") if not entry else "") or "").strip()
            if maker:
                tasks.append((record_id, mpn.strip(), maker))

    def fetch(task):
        record_id, mpn, maker = task
        try:
            part = lookup(mpn, maker)
            actual_mpn = str(part.get("manufacturer_part_number") or part.get("mpn") or "").strip()
            actual_maker = str(part.get("manufacturer") or "").strip()
            if (not part.get("supplier_data_verified") or part.get("lifecycle_conflict")
                or actual_mpn.casefold() != mpn.casefold() or actual_maker.casefold() != maker.casefold()):
                return None
            return record_id, mpn.upper(), public_evidence(part)
        except Exception:  # One unavailable supplier lookup must not hide other approvals.
            return None

    result: dict[str, dict[str, Any]] = {}
    if tasks:
        with ThreadPoolExecutor(max_workers=min(5, len(tasks))) as executor:
            for item in executor.map(fetch, tasks):
                if item:
                    record_id, mpn, evidence = item
                    result.setdefault(record_id, {})[mpn] = evidence
    return result
