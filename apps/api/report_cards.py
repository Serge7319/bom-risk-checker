"""Read compact report assessments without loading component payloads.

Older or expired assessments are rebuilt outside the request. A missing
assessment is never represented as a healthy score.
"""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time

from apps.api.bento_summary import summary_is_current

LOG = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="report-assessment")
_lock = threading.Lock()
_pending: set[str] = set()


def _schedule(store, workspace_id: str, ids: list[str]) -> None:
    # Bound both the queue and the number of reports rebuilt per request.
    with _lock:
        if workspace_id in _pending or len(_pending) >= 2:
            return
        _pending.add(workspace_id)

    def rebuild():
        try:
            for analysis_id in ids[:50]:
                try:
                    store.get_bento_summary(analysis_id, workspace_id=workspace_id)
                except Exception:
                    LOG.exception("report assessment rebuild failed")
                time.sleep(0.25)
        finally:
            with _lock:
                _pending.discard(workspace_id)

    try:
        _executor.submit(rebuild)
    except RuntimeError:
        with _lock:
            _pending.discard(workspace_id)


def list_report_cards(store, workspace_id: str) -> list[dict]:
    rows = store.list_reports(workspace_id=workspace_id, include_assessment=True)
    missing = []
    for row in rows:
        assessment = row.pop("_report_assessment", None)
        state = row.pop("_summary_state", {}) or {}
        if isinstance(assessment, dict) and summary_is_current({"bento_summary": state}):
            row.update(assessment)
        else:
            missing.append(str(row["id"]))
            row.update(
                health_score=None, health_status="Needs verification",
                high_risk_count=None, medium_risk_count=None, low_risk_count=None,
                needs_verification_count=None, assessment_pending=True,
                summary_message="Evidence assessment is being refreshed.",
            )
    if missing:
        _schedule(store, workspace_id, missing)
    return rows
