"""In-memory, workspace-scoped progress snapshots for active BOM analyses."""
from __future__ import annotations

import math
import threading
import time
from typing import Any

_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_MAX_JOBS = 500
_TTL_SECONDS = 60 * 60 * 3


def create_job(job_id: str, workspace_id: str, *, status_message: str = "Preparing the BOM for analysis.") -> None:
    now = time.monotonic()
    with _LOCK:
        _purge_expired(now)
        _JOBS[job_id] = {
            "job_id": job_id,
            "workspace_id": workspace_id,
            "status": "running",
            "stage": "normalizing",
            "processed": 0,
            "total": 0,
            "active_count": 0,
            "percent": 0,
            "status_message": status_message,
            "eta_seconds": None,
            "report_url": None,
            "created_at": now,
            "updated_at": now,
            "stage_started_at": now,
            "stage_processed_start": 0,
        }
        while len(_JOBS) > _MAX_JOBS:
            oldest = min(_JOBS, key=lambda key: _JOBS[key]["updated_at"])
            _JOBS.pop(oldest, None)


def update_job(
    job_id: str,
    workspace_id: str,
    *,
    stage: str,
    processed: int,
    total: int,
    status_message: str,
    active_count: int = 0,
) -> None:
    now = time.monotonic()
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["workspace_id"] != workspace_id or job["status"] != "running":
            return
        safe_total = max(0, int(total))
        requested_processed = min(safe_total, max(0, int(processed))) if safe_total else 0
        safe_processed = max(
            requested_processed,
            min(safe_total, int(job.get("processed") or 0)),
        ) if safe_total else 0
        stage_order = {"normalizing": 0, "suppliers": 1, "finalizing": 2, "complete": 3}
        current_stage = str(job.get("stage") or "normalizing")
        if stage_order.get(stage, 0) < stage_order.get(current_stage, 0):
            return
        if stage == "normalizing":
            percent = 3 if safe_total else 1
        elif stage == "suppliers":
            fraction = safe_processed / safe_total if safe_total else 0
            percent = 5 + round(fraction * 84)
        elif stage == "finalizing":
            percent = 95
        else:
            percent = int(job.get("percent") or 0)
        percent = max(int(job.get("percent") or 0), min(99, percent))
        if stage != job.get("stage"):
            job["stage_started_at"] = now
            job["stage_processed_start"] = safe_processed
        elapsed = max(0.25, now - float(job.get("stage_started_at") or now))
        completed_in_stage = max(0, safe_processed - int(job.get("stage_processed_start") or 0))
        eta_seconds = None
        if stage == "suppliers" and completed_in_stage > 0 and safe_total > safe_processed:
            parts_per_second = completed_in_stage / elapsed
            eta_seconds = max(1, math.ceil((safe_total - safe_processed) / parts_per_second))
        job.update({
            "stage": stage,
            "processed": safe_processed,
            "total": safe_total,
            "percent": percent,
            "status_message": status_message[:240],
            "active_count": max(0, int(active_count)),
            "eta_seconds": eta_seconds,
            "updated_at": now,
        })


def complete_job(
    job_id: str,
    workspace_id: str,
    *,
    report_url: str,
    total: int,
    result: dict[str, Any] | None = None,
) -> None:
    now = time.monotonic()
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["workspace_id"] != workspace_id:
            return
        safe_total = max(0, int(total))
        job.update({
            "status": "succeeded",
            "stage": "complete",
            "processed": safe_total,
            "total": safe_total,
            "percent": 100,
            "status_message": "Analysis complete. The saved report is ready.",
            "eta_seconds": 0,
            "report_url": report_url,
            "result": dict(result) if isinstance(result, dict) else None,
            "updated_at": now,
        })


def fail_job(
    job_id: str,
    workspace_id: str,
    *,
    status_message: str,
    error_payload: dict[str, Any] | None = None,
    error_status: int | None = None,
) -> None:
    now = time.monotonic()
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["workspace_id"] != workspace_id:
            return
        job.update({
            "status": "failed",
            "status_message": status_message[:240] or "BOM analysis failed.",
            "eta_seconds": None,
            "error_payload": dict(error_payload) if isinstance(error_payload, dict) else None,
            "error_status": int(error_status) if error_status is not None else None,
            "updated_at": now,
        })


def get_job(job_id: str, workspace_id: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _LOCK:
        _purge_expired(now)
        job = _JOBS.get(job_id)
        if not job or job["workspace_id"] != workspace_id:
            return None
        return {key: value for key, value in job.items() if key not in {"workspace_id", "created_at", "updated_at", "stage_started_at", "stage_processed_start"}}


def _purge_expired(now: float) -> None:
    expired = [
        job_id
        for job_id, job in _JOBS.items()
        if now - float(job["updated_at"]) > _TTL_SECONDS
    ]
    for job_id in expired:
        _JOBS.pop(job_id, None)


def record_job_row(job_id: str, workspace_id: str, row: dict[str, Any]) -> None:
    """Publish a completed monitoring row to the scoped progress snapshot."""
    part = str(row.get("part_number") or "").strip()
    if not part:
        return
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["workspace_id"] != workspace_id or job["status"] != "running":
            return
        rows = job.setdefault("rows", {})
        rows[part] = {key: row.get(key) for key in
                      ("part_number", "status", "supplier", "stock", "lifecycle_status", "retrieved_at")}
        job["updated_at"] = time.monotonic()
