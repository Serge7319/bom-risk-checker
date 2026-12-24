"""Select the current analysis for each watched project/BOM and its revision history."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _timestamp(value: Any) -> float:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def grouped_watch_analyses(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one run per revision, marking only the newest revision as current.

    Revision creation time determines order. For legacy rows without it, the
    first analysis time for that revision is the available fallback. Choosing
    the latest run within each revision also handles reruns of older revisions.
    """
    groups: dict[tuple[str, str, str], dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        aid = str(row.get("analysis_id") or row.get("id") or "").strip()
        if not aid:
            continue
        project = _key(row.get("project_label") or row.get("project_name")) or str(row.get("project_id") or aid)
        bom = _key(row.get("bom_name") or row.get("filename")) or str(row.get("bom_id") or aid)
        revision = _key(row.get("revision")) or str(row.get("revision_id") or "")
        groups.setdefault((str(row.get("workspace_id") or ""), project, bom), {}).setdefault(revision, []).append(row)

    result = []
    for revisions in groups.values():
        ranked = []
        for runs in revisions.values():
            revision_time = max((_timestamp(r.get("revision_created_at")) for r in runs), default=0)
            if not revision_time:
                revision_time = min((_timestamp(r.get("created_at")) for r in runs
                                     if _timestamp(r.get("created_at"))), default=0)
            latest_run = max(runs, key=lambda r: (_timestamp(r.get("created_at")),
                                                 str(r.get("analysis_id") or r.get("id") or "")))
            ranked.append((revision_time, latest_run))
        ranked.sort(key=lambda pair: (pair[0], _timestamp(pair[1].get("created_at")),
                                      str(pair[1].get("analysis_id") or pair[1].get("id") or "")), reverse=True)
        for index, (_, row) in enumerate(ranked):
            result.append({**row, "is_current": index == 0})
    return result
