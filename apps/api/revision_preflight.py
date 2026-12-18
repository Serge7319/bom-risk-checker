"""Check revision labels before starting supplier analysis."""
from __future__ import annotations

import re
from typing import Any

from src.saved_bom_project import DEFAULT_WORKSPACE_PROJECT, split_project_and_bom


def next_revision(current: str, labels: list[str]) -> str:
    used = {str(label).strip().casefold() for label in labels}
    base = current.strip()
    if not base:
        candidate = "A"
        if candidate.casefold() not in used:
            return candidate
        base = candidate
    match = re.fullmatch(r"(rev(?:ision)?\.?\s+)?([a-z]|\d+)", base, re.IGNORECASE)
    if match:
        prefix, value = match.groups()
        prefix = prefix or ""
        if value.isdigit():
            candidate = prefix + str(int(value) + 1)
        elif value.upper() != "Z":
            candidate = prefix + chr(ord(value.upper()) + 1)
        else:
            candidate = ""
        if candidate and len(candidate) <= 80 and candidate.casefold() not in used:
            return candidate
    suffix_match = re.fullmatch(r"(.+)\.(\d+)", base)
    stem, number = (suffix_match.group(1), int(suffix_match.group(2)) + 1) if suffix_match else (base, 1)
    def numbered_label(value: int) -> str:
        suffix = f".{value}"
        return stem[:80 - len(suffix)] + suffix

    candidate = numbered_label(number)
    while candidate.casefold() in used:
        number += 1
        candidate = numbered_label(number)
    return candidate


def revision_check(store: Any, workspace_id: str, project: str, bom: str, revision: str) -> dict[str, Any]:
    if hasattr(store, "list_revision_labels"):
        labels = store.list_revision_labels(workspace_id=workspace_id, project=project.strip(), bom=bom.strip())
        exists = revision.strip().casefold() in {label.strip().casefold() for label in labels}
        return {"available": not exists, "suggested_revision": next_revision(revision, labels)}
    labels = []
    for row in store.list_reports(workspace_id=workspace_id):
        parsed_project, parsed_bom = split_project_and_bom(row)
        row_project = str(row.get("project_label") or parsed_project or DEFAULT_WORKSPACE_PROJECT).strip()
        row_bom = str(row.get("bom_name") or parsed_bom).strip()
        if row_project == project.strip() and row_bom == bom.strip():
            labels.append(str(row.get("revision") or "").strip())
    exists = revision.strip().casefold() in {label.casefold() for label in labels}
    return {
        "available": not exists,
        "suggested_revision": next_revision(revision, labels),
    }


def conflict_detail(revision: str, suggestion: str) -> str:
    return f"Revision '{revision}' already exists for this BOM. Please use '{suggestion}' or enter a unique name."


def is_revision_unique_violation(exc: Exception) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        diag = getattr(current, "diag", None)
        name = str(getattr(diag, "constraint_name", "") or "")
        if name in {
            "bom_analyses_project_name_bom_name_revision_label_key",
            "migration_revisions_ws_bom_rev_uidx",
        }:
            return True
        current = current.__cause__ or current.__context__
    return False
