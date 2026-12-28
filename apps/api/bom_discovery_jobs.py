"""Durable, checkpointed alternate discovery for saved BOM reports."""
from __future__ import annotations

import copy
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from apps.api.supply_refresh_jobs import MemoryQueue, request_key, LEASE_SECONDS
from integrations import supplier_telemetry as telemetry

LOG = logging.getLogger(__name__)
BATCH_SIZE = 25
MAX_DISCOVERY_ATTEMPTS = 3
_queue = None
_lock = threading.Lock()
_stop = threading.Event()
_worker = None

class PostgresQueue:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.ready = False
        self.lock = threading.Lock()

    @contextmanager
    def connection(self):
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row) as conn:
            yield conn

    def ensure(self):
        with self.lock:
            if self.ready:
                return
            with self.connection() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(1748293103)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_bom_discovery_jobs (
                    id text PRIMARY KEY, workspace text NOT NULL, request_key text NOT NULL,
                    analysis_id text NOT NULL, body jsonb NOT NULL, data jsonb NOT NULL DEFAULT '{}',
                    status text NOT NULL, owner text NOT NULL DEFAULT '',
                    lease_until timestamptz, available_at timestamptz NOT NULL DEFAULT now(),
                    created_at timestamptz NOT NULL DEFAULT now())""")
                conn.execute("ALTER TABLE cadivor_bom_discovery_jobs ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now()")
                conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS cadivor_bom_discovery_active
                    ON cadivor_bom_discovery_jobs(workspace, request_key)
                    WHERE status IN ('queued','running')""")
                conn.execute("""CREATE INDEX IF NOT EXISTS cadivor_bom_discovery_lookup
                    ON cadivor_bom_discovery_jobs(workspace, analysis_id, created_at DESC)""")
            self.ready = True

    @staticmethod
    def unpack(row):
        if not row:
            return None
        return {"id": row["id"], "workspace": row["workspace"], "key": row["request_key"],
                "body": row["body"], "data": row["data"], "status": row["status"],
                "owner": row["owner"], "created": row["created_at"].timestamp()}

    def enqueue(self, workspace: str, body: dict, *, delay_seconds: float = 0) -> dict:
        from psycopg.types.json import Jsonb
        self.ensure()
        key = request_key(body)
        with self.connection() as conn:
            row = conn.execute("""INSERT INTO cadivor_bom_discovery_jobs
                (id,workspace,request_key,analysis_id,body,status,available_at) VALUES (%s,%s,%s,%s,%s,'queued',clock_timestamp() + %s * interval '1 second')
                ON CONFLICT (workspace,request_key) WHERE status IN ('queued','running') DO NOTHING
                RETURNING *""", (str(uuid.uuid4()), workspace, key, body["analysis_id"], Jsonb(body), max(0, delay_seconds))).fetchone()
            if not row:
                row = conn.execute("""SELECT * FROM cadivor_bom_discovery_jobs WHERE workspace=%s
                    AND request_key=%s AND status IN ('queued','running')""", (workspace, key)).fetchone()
            return self.unpack(row)

    def get(self, job_id: str, workspace: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            return self.unpack(conn.execute("SELECT * FROM cadivor_bom_discovery_jobs WHERE id=%s AND workspace=%s",
                                            (job_id, workspace)).fetchone())

    def latest(self, workspace: str, analysis: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            return self.unpack(conn.execute("""SELECT * FROM cadivor_bom_discovery_jobs
                WHERE workspace=%s AND analysis_id=%s AND status IN ('queued','running')
                ORDER BY created_at DESC LIMIT 1""", (workspace, analysis)).fetchone())

    def claim(self, owner: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            row = conn.execute("""UPDATE cadivor_bom_discovery_jobs SET status='running', owner=%s,
                lease_until=clock_timestamp() + %s * interval '1 second' WHERE id=(
                  SELECT id FROM cadivor_bom_discovery_jobs WHERE
                  (status='queued' AND available_at <= clock_timestamp()) OR
                  (status='running' AND lease_until < clock_timestamp())
                  ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",
                (owner, LEASE_SECONDS)).fetchone()
            return self.unpack(row)

    def schedule(self, job_id: str, owner: str, data: dict, delay: float) -> bool:
        from psycopg.types.json import Jsonb
        with self.connection() as conn:
            result = conn.execute("""UPDATE cadivor_bom_discovery_jobs SET status='queued', data=%s,
                available_at=clock_timestamp() + %s * interval '1 second'
                WHERE id=%s AND owner=%s AND status='running'""", (Jsonb(data), delay, job_id, owner))
            return result.rowcount == 1

    def update(self, job_id: str, owner: str, data: dict | None = None, status: str = "running") -> bool:
        from psycopg.types.json import Jsonb
        with self.connection() as conn:
            result = conn.execute("""UPDATE cadivor_bom_discovery_jobs
                SET data=COALESCE(%s::jsonb,data), status=%s,
                lease_until=clock_timestamp() + %s * interval '1 second'
                WHERE id=%s AND owner=%s AND status='running'""",
                (Jsonb(data) if data is not None else None, status, LEASE_SECONDS, job_id, owner))
            return result.rowcount == 1


def get_queue():
    global _queue
    with _lock:
        if _queue is None:
            dsn = (os.getenv("CADIVOR_MIGRATION_DATABASE_URL") or "").strip()
            if not dsn and (os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_ID")):
                raise RuntimeError("BOM discovery requires the shared PostgreSQL store")
            _queue = PostgresQueue(dsn) if dsn else MemoryQueue()
        return _queue


def enqueue(workspace, analysis_id, tasks):
    return get_queue().enqueue(workspace, {"analysis_id": analysis_id, "tasks": tasks})


def _retryable_discovery(patch):
    """Only retry interrupted searches, never a completed search with no candidates."""
    status = str(patch.get("discovery_status") or patch.get("Alternate Search Status") or "").casefold()
    return any(term in status for term in (
        "unavailable", "time budget reached", "rate limited", "cooling down",
    ))


def _retry_delay(collector, attempts):
    """Honor shared provider backoff when an interrupted search is rescheduled."""
    delay = min(300, 30 * 2 ** max(0, attempts - 1))
    try:
        from integrations.supplier_request_manager import shared_state
        state = shared_state()
        for provider, stages in collector.snapshot().get("providers", {}).items():
            counts = stages.get("alternates") or {}
            if counts.get("locally_deferred") or counts.get("rate_limited"):
                delay = max(delay, state.cooldown(provider.casefold()))
    except Exception:
        LOG.warning("Could not read supplier cooldown for discovery retry", exc_info=True)
    return delay


def run_job(queue, job, owner, *, store=None, discover=None):
    """Checkpoint every batch. Saved row markers make a replay idempotent."""
    if job["body"].get("kind") == "primary_resume":
        from apps.api.bom_primary_recovery import run_primary
        return run_primary(queue, job, owner, store=store)
    from apps.api.workspace_store import get_store
    from apps.api.bom_discovery_identity import identity
    from apps.api.legacy_supplier_workflow import _part_analysis
    store = store or get_store()
    workspace = job["workspace"]
    analysis_id = job["body"]["analysis_id"]
    tasks = sorted(job["body"]["tasks"], key=lambda task: task["priority"])
    report = store.get_report(analysis_id, workspace_id=workspace)
    if not report:
        raise LookupError("Saved report not found")
    done = {
        identity(part) for part in report.get("parts", [])
        if part.get("alternate_discovery_state") == "checked"
    }
    collector = telemetry.SupplierTelemetry(report.get("supplier_pipeline"))
    data = dict(job.get("data") or {})
    attempts = dict(data.get("discovery_attempts") or {})
    interrupted = set()
    capacity_blocked = set()

    def metadata(status):
        return {"status": status, "total": len(tasks),
                "processed": sum(task["key"] in done for task in tasks),
                "supplier_pipeline": collector.snapshot()}

    def checkpoint(status="running"):
        data.update(stage="alternates", processed=sum(t["key"] in done for t in tasks),
                    total=len(tasks))
        if not queue.update(job["id"], owner, data, status):
            raise RuntimeError("BOM discovery lease lost")

    def search(task):
        with telemetry.capture_deferrals() as reasons:
            if discover:
                result = discover(task)
            else:
                result = _part_analysis(task["row"], part_data=task["part"],
                                        search_alternatives=True, discovery_budget_seconds=30)
        return result, bool(reasons)

    from integrations.supplier_capacity import workspace_scope
    with telemetry.collect(collector), workspace_scope(workspace, "background"):
        for priority in sorted({task["priority"] for task in tasks}):
            pending = [task for task in tasks if task["priority"] == priority and task["key"] not in done]
            for offset in range(0, len(pending), BATCH_SIZE):
                batch = pending[offset:offset + BATCH_SIZE]
                patches = {}
                with telemetry.stage("alternates"), ThreadPoolExecutor(max_workers=3) as pool:
                    futures = {telemetry.submit(pool, search, task): task for task in batch}
                    for future in as_completed(futures):
                        task = futures[future]
                        try:
                            result, deferred = future.result()
                            if deferred:
                                capacity_blocked.add(task["key"])
                            if not isinstance(result, dict) or not result:
                                raise ValueError("Alternate discovery returned no result")
                            patches[task["key"]] = result
                        except Exception:
                            LOG.exception("Alternate discovery failed for a BOM identity")
                            patches[task["key"]] = {
                                "Alternate Search Status": "Search unavailable; supplier coverage is incomplete",
                                "discovery_status": "Search unavailable; supplier coverage is incomplete",
                            }
                completed = {}
                for key, patch in patches.items():
                    if key in capacity_blocked:
                        interrupted.add(key)
                        continue
                    attempts[key] = int(attempts.get(key, 0)) + 1
                    if _retryable_discovery(patch) and attempts[key] < MAX_DISCOVERY_ATTEMPTS:
                        interrupted.add(key)
                    else:
                        completed[key] = patch
                done.update(completed)
                data["discovery_attempts"] = attempts
                store.patch_alternate_discovery(analysis_id, workspace_id=workspace,
                                                patches=completed, metadata=metadata("running"))
                checkpoint()
    if interrupted:
        delay = _retry_delay(collector, max(attempts.get(key, 0) for key in interrupted))
        if capacity_blocked:
            from apps.api.bom_primary_recovery import retry_delay
            delay = max(delay, retry_delay(collector, stage="alternates"))
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
        data.update(stage="alternates", retry_at=retry_at, discovery_attempts=attempts)
        waiting = {**metadata("waiting"), "retry_at": retry_at}
        store.patch_alternate_discovery(analysis_id, workspace_id=workspace, patches={}, metadata=waiting)
        if not queue.schedule(job["id"], owner, data, delay):
            raise RuntimeError("BOM discovery lease lost")
        return
    # A crash between report write and checkpoint replays only unmarked identities.
    report = store.get_report(analysis_id, workspace_id=workspace)
    partial = any(
        "unavailable" in str(part.get("discovery_status") or "").casefold()
        or "budget reached" in str(part.get("discovery_status") or "").casefold()
        or "rate limited" in str(part.get("discovery_status") or "").casefold()
        or "cooling down" in str(part.get("discovery_status") or "").casefold()
        for part in report.get("parts", []) if part.get("alternate_discovery_state") == "checked"
    )
    store.patch_alternate_discovery(analysis_id, workspace_id=workspace, patches={},
                                    metadata=metadata("partial" if partial else "complete"))
    data.pop("retry_at", None)
    checkpoint("succeeded")


def _loop():
    owner = str(uuid.uuid4())
    while not _stop.is_set():
        try:
            queue = get_queue()
            job = queue.claim(owner)
            if not job:
                _stop.wait(1)
                continue
            heartbeat_stop = threading.Event()

            def heartbeat():
                while not heartbeat_stop.wait(20):
                    try:
                        if not queue.update(job["id"], owner):
                            return
                    except Exception:
                        LOG.exception("BOM discovery heartbeat failed")

            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            try:
                run_job(queue, job, owner)
            except Exception as exc:
                LOG.exception("BOM discovery job failed: %s", job["id"])
                latest = queue.get(job["id"], job["workspace"]) or job
                attempts = int((latest.get("data") or {}).get("attempts") or 0) + 1
                data = {**(latest.get("data") or {}), "attempts": attempts}
                if attempts < 4:
                    queue.schedule(job["id"], owner, data, min(60, 5 * 2 ** attempts))
                else:
                    queue.update(job["id"], owner, data, "failed")
                    try:
                        from apps.api.workspace_store import get_store
                        if job["body"].get("kind") == "primary_resume":
                            get_store().patch_primary_recovery(job["body"]["analysis_id"],
                                workspace_id=job["workspace"], metadata={"status": "unavailable"})
                            continue
                        get_store().patch_alternate_discovery(job["body"]["analysis_id"],
                            workspace_id=job["workspace"], patches={},
                            metadata={"status": "unavailable", "total": len(job["body"]["tasks"]),
                                      "processed": data.get("processed", 0)})
                    except Exception:
                        LOG.exception("Could not mark discovery unavailable")
            finally:
                heartbeat_stop.set()
                thread.join(timeout=6)
        except Exception:
            LOG.exception("BOM discovery queue unavailable")
            _stop.wait(3)


def start_worker():
    global _worker
    with _lock:
        if _worker and _worker.is_alive():
            return
        _stop.clear()
        _worker = threading.Thread(target=_loop, name="bom-discovery-worker", daemon=True)
        _worker.start()


def stop_worker():
    _stop.set()
