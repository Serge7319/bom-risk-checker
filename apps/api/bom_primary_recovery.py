"""Resume locally deferred primary checks in a new, derived report revision.

The original report stays intact. Checkpoints retain the normalized input and
already obtained evidence, so completed identities are never fetched again.
"""
from datetime import datetime, timedelta, timezone
import logging
import uuid

import pandas as pd

from integrations import supplier_telemetry as telemetry
from integrations.supplier_capacity import workspace_scope

LOG = logging.getLogger(__name__)


def enqueue_primary(workspace, analysis_id, snapshot, *, project_name=None, bom_name=None, revision=None, pipeline=None):
    from apps.api.bom_discovery_jobs import get_queue
    delay = retry_delay(telemetry.SupplierTelemetry(pipeline)) if pipeline else 0
    return get_queue().enqueue(workspace, {
        "kind": "primary_resume", "analysis_id": analysis_id, "snapshot": snapshot,
        "project_name": project_name, "bom_name": bom_name, "revision": revision,
    }, delay_seconds=delay)


def retry_delay(collector, *, stage="primary"):
    """Wait for real cooldowns or the next UTC budget day before retrying."""
    from integrations.supplier_request_manager import shared_state
    now = datetime.now(timezone.utc)
    delay = 60.0
    state = shared_state()
    for provider, stages in collector.snapshot().get("providers", {}).items():
        counts = stages.get(stage) or {}
        if counts.get("deferred_daily_budget"):
            midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            delay = max(delay, (midnight - now).total_seconds() + 30)
        if counts.get("locally_deferred") or counts.get("lookup_local_queue"):
            delay = max(delay, state.cooldown(provider.casefold()) + 5)
            if counts.get("deferred_provider_quota"):
                if hasattr(state, "query_connection"):
                    with state.query_connection() as conn:
                        row = conn.execute("""SELECT reset_at FROM cadivor_supplier_headers
                            WHERE provider=%s""", (provider.casefold(),)).fetchone()
                    reset = row[0] if row and row[0] and row[0] > now else now + timedelta(hours=24)
                    delay = max(delay, (reset - now).total_seconds() + 30)
    return delay


def run_primary(queue, job, owner, *, store=None):
    from apps.api import bom_discovery_jobs
    from apps.api.synthetic_analyze import analyze_dataframe
    from apps.api.workspace_store import get_store
    from apps.api.json_safe import json_safe

    store = store or get_store()
    body, workspace = job["body"], job["workspace"]
    source_id = body["analysis_id"]
    source = store.get_report(source_id, workspace_id=workspace)
    if not source:
        raise LookupError("Source report is not saved yet")
    result_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "cadivor-primary-recovery:" + job["id"]))
    existing = store.get_report(result_id, workspace_id=workspace)
    if existing:
        store.patch_primary_recovery(source_id, workspace_id=workspace,
            metadata={"status": "complete", "report_id": result_id})
        if not queue.update(job["id"], owner, status="succeeded"):
            raise RuntimeError("Primary recovery lease lost")
        return

    data = dict(job.get("data") or {})
    snapshot = data.get("snapshot") or body["snapshot"]
    collector = telemetry.SupplierTelemetry()
    deferred, alternates = [], []
    with workspace_scope(workspace, "background"), telemetry.collect(collector), telemetry.stage("primary"):
        report = analyze_dataframe(pd.DataFrame(snapshot["rows"]), analysis_mode="legacy-supplier",
            analysis_id=result_id, deferred_work=alternates, resume_work=deferred, resume_snapshot=snapshot)
    if deferred:
        updated = json_safe(deferred[0])
        delay = retry_delay(collector)
        data.update(snapshot=updated, telemetry=collector.snapshot())
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
        store.patch_primary_recovery(source_id, workspace_id=workspace,
            metadata={"status": "waiting", "pending_identities": len(updated["deferred"]), "retry_at": retry_at})
        if not queue.schedule(job["id"], owner, data, delay):
            raise RuntimeError("Primary recovery lease lost")
        return

    report.update(filename=source.get("filename") or "bom.csv", workspace_id=workspace,
        derived_from_analysis_id=source_id, supplier_pipeline=collector.snapshot(),
        primary_recovery={"status": "complete", "source_report_id": source_id})
    if "intake" in source:
        report["intake"] = source["intake"]
    for old, new in zip(source.get("parts") or [], report.get("parts") or []):
        if "source_rows" in old:
            new["source_rows"] = old["source_rows"]
    if alternates:
        report["alternate_discovery"] = {"status": "pending", "total": len(alternates), "processed": 0}
        bom_discovery_jobs.enqueue(workspace, result_id, json_safe(alternates))
    store.upsert_analysis_report(json_safe(report), workspace_id=workspace,
        project_name=body.get("project_name"), bom_name=body.get("bom_name"),
        revision=f"{body.get('revision') or 'A'}-recovery-{job['id']}", make_latest=False)
    store.patch_primary_recovery(source_id, workspace_id=workspace,
        metadata={"status": "complete", "report_id": result_id})
    if not queue.update(job["id"], owner, status="succeeded"):
        raise RuntimeError("Primary recovery lease lost")
