"""Workspace-scoped, resumable supply refresh queue.

Production workers coordinate through the existing Railway PostgreSQL store.
The in-memory implementation is for local development and isolated tests.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any

LOG = logging.getLogger(__name__)
LEASE_SECONDS = 120
BATCH_SIZE = 50
DISCOVERY_LIMIT = 50


def identity(part: dict) -> str:
    from apps.api.supply_refresh import snapshot_key
    return snapshot_key(str(part.get("mpn") or ""), str(part.get("manufacturer") or ""))


def request_key(body: dict) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


class MemoryQueue:
    def __init__(self):
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}

    def enqueue(self, workspace: str, body: dict, *, delay_seconds: float = 0) -> dict:
        with self.lock:
            key = request_key(body)
            for job in self.jobs.values():
                if job["workspace"] == workspace and job["key"] == key and job["status"] in {"queued", "running"}:
                    return copy.deepcopy(job)
            job = {"id": str(uuid.uuid4()), "workspace": workspace, "key": key, "body": body,
                   "status": "queued", "data": {}, "created": time.time(), "owner": "", "lease": 0,
                   "available_at": time.time() + max(0, delay_seconds)}
            self.jobs[job["id"]] = copy.deepcopy(job)
            return copy.deepcopy(job)

    def get(self, job_id: str, workspace: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            return copy.deepcopy(job) if job and job["workspace"] == workspace else None

    def latest(self, workspace: str, analysis: str) -> dict | None:
        with self.lock:
            jobs = [j for j in self.jobs.values() if j["workspace"] == workspace
                    and j["body"].get("analysis_id") == analysis and j["status"] in {"queued", "running"}]
            return copy.deepcopy(max(jobs, key=lambda j: j["created"])) if jobs else None

    def claim(self, owner: str) -> dict | None:
        with self.lock:
            for job in sorted(self.jobs.values(), key=lambda j: j["created"]):
                if (job["status"] == "queued" and job.get("available_at", 0) <= time.time()) or (job["status"] == "running" and job["lease"] < time.time()):
                    job.update(status="running", owner=owner, lease=time.time() + LEASE_SECONDS)
                    return copy.deepcopy(job)
        return None

    def schedule(self, job_id: str, owner: str, data: dict, delay: float) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["owner"] != owner or job["status"] != "running":
                return False
            job.update(status="queued", data=copy.deepcopy(data), available_at=time.time() + delay)
            return True

    def update(self, job_id: str, owner: str, data: dict | None = None, status: str = "running") -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["owner"] != owner or job["status"] != "running":
                return False
            if data is not None:
                job["data"] = copy.deepcopy(data)
            job.update(status=status, lease=time.time() + LEASE_SECONDS)
            return True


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
                conn.execute("SELECT pg_advisory_xact_lock(1748293102)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supply_refresh_jobs (
                    id text PRIMARY KEY, workspace text NOT NULL, request_key text NOT NULL,
                    analysis_id text NOT NULL, body jsonb NOT NULL, data jsonb NOT NULL DEFAULT '{}',
                    status text NOT NULL, owner text NOT NULL DEFAULT '',
                    lease_until timestamptz, available_at timestamptz NOT NULL DEFAULT now(),
                    created_at timestamptz NOT NULL DEFAULT now())""")
                conn.execute("ALTER TABLE cadivor_supply_refresh_jobs ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now()")
                conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS cadivor_supply_refresh_active
                    ON cadivor_supply_refresh_jobs(workspace, request_key)
                    WHERE status IN ('queued','running')""")
                conn.execute("""CREATE INDEX IF NOT EXISTS cadivor_supply_refresh_lookup
                    ON cadivor_supply_refresh_jobs(workspace, analysis_id, created_at DESC)""")
            self.ready = True

    @staticmethod
    def unpack(row):
        if not row:
            return None
        return {"id": row["id"], "workspace": row["workspace"], "key": row["request_key"],
                "body": row["body"], "data": row["data"], "status": row["status"],
                "owner": row["owner"], "created": row["created_at"].timestamp()}

    def enqueue(self, workspace: str, body: dict) -> dict:
        from psycopg.types.json import Jsonb
        self.ensure()
        key = request_key(body)
        with self.connection() as conn:
            row = conn.execute("""INSERT INTO cadivor_supply_refresh_jobs
                (id,workspace,request_key,analysis_id,body,status) VALUES (%s,%s,%s,%s,%s,'queued')
                ON CONFLICT (workspace,request_key) WHERE status IN ('queued','running') DO NOTHING
                RETURNING *""", (str(uuid.uuid4()), workspace, key, body["analysis_id"], Jsonb(body))).fetchone()
            if not row:
                row = conn.execute("""SELECT * FROM cadivor_supply_refresh_jobs WHERE workspace=%s
                    AND request_key=%s AND status IN ('queued','running')""", (workspace, key)).fetchone()
            return self.unpack(row)

    def get(self, job_id: str, workspace: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            return self.unpack(conn.execute("SELECT * FROM cadivor_supply_refresh_jobs WHERE id=%s AND workspace=%s",
                                            (job_id, workspace)).fetchone())

    def latest(self, workspace: str, analysis: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            return self.unpack(conn.execute("""SELECT * FROM cadivor_supply_refresh_jobs
                WHERE workspace=%s AND analysis_id=%s AND status IN ('queued','running')
                ORDER BY created_at DESC LIMIT 1""", (workspace, analysis)).fetchone())

    def claim(self, owner: str) -> dict | None:
        self.ensure()
        with self.connection() as conn:
            row = conn.execute("""UPDATE cadivor_supply_refresh_jobs SET status='running', owner=%s,
                lease_until=clock_timestamp() + %s * interval '1 second' WHERE id=(
                  SELECT id FROM cadivor_supply_refresh_jobs WHERE
                  (status='queued' AND available_at <= clock_timestamp()) OR
                  (status='running' AND lease_until < clock_timestamp())
                  ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",
                (owner, LEASE_SECONDS)).fetchone()
            return self.unpack(row)

    def schedule(self, job_id: str, owner: str, data: dict, delay: float) -> bool:
        from psycopg.types.json import Jsonb
        with self.connection() as conn:
            result = conn.execute("""UPDATE cadivor_supply_refresh_jobs SET status='queued', data=%s,
                available_at=clock_timestamp() + %s * interval '1 second'
                WHERE id=%s AND owner=%s AND status='running'""", (Jsonb(data), delay, job_id, owner))
            return result.rowcount == 1

    def update(self, job_id: str, owner: str, data: dict | None = None, status: str = "running") -> bool:
        from psycopg.types.json import Jsonb
        with self.connection() as conn:
            result = conn.execute("""UPDATE cadivor_supply_refresh_jobs
                SET data=COALESCE(%s::jsonb,data), status=%s,
                lease_until=clock_timestamp() + %s * interval '1 second'
                WHERE id=%s AND owner=%s AND status='running'""",
                (Jsonb(data) if data is not None else None, status, LEASE_SECONDS, job_id, owner))
            return result.rowcount == 1


_queue = None
_queue_lock = threading.Lock()
_stop = threading.Event()
_worker = None


def get_queue():
    global _queue
    with _queue_lock:
        if _queue is None:
            dsn = os.getenv("CADIVOR_MIGRATION_DATABASE_URL", "").strip()
            if not dsn and (os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_ID")):
                raise RuntimeError("Supply refresh jobs require the shared PostgreSQL store.")
            _queue = PostgresQueue(dsn) if dsn else MemoryQueue()
        return _queue


def public_job(job: dict | None) -> dict | None:
    if not job:
        return None
    from apps.api.supply_refresh import public_evidence
    data = job.get("data") or {}
    return {"job_id": job["id"], "status": job["status"], "analysis_id": job["body"]["analysis_id"],
            "stage": data.get("stage", "exact"), "processed": data.get("processed", 0),
            "total": data.get("total", len(job["body"]["parts"])),
            "parts": [public_evidence(item) for item in (data.get("parts") or {}).values()],
            "timings": data.get("timings", {}), "message": data.get("message", ""),
            "error": data.get("error", ""), "deferred": data.get("deferred", 0),
            "request_parts": job["body"]["parts"], "retry_at": data.get("retry_at"),
            "provider_cooldowns": data.get("provider_cooldowns", {})}


def run_job(queue, job, owner, execute, finalize=None):
    """Checkpoint each batch; replay at most one batch after a worker restart."""
    data = copy.deepcopy(job.get("data") or {})
    body = job["body"]
    parts = data.get("retry_parts") or body["parts"]
    ctx = {"workspace_id": job["workspace"]}
    results = data.setdefault("parts", {})
    timings = data.setdefault("timings", {"stage1_exact_ms": 0, "stage2_mitigation_ms": 0})

    last_checkpoint = 0.0

    def checkpoint(status="running"):
        # Include queue time, persistence and any scheduled retries in the
        # user-visible elapsed time. Stage timings alone exclude this work.
        created = job.get("created")
        if isinstance(created, (int, float)):
            timings["elapsed_ms"] = max(0, round((time.time() - created) * 1000))
        if not queue.update(job["id"], owner, data, status):
            raise RuntimeError("Refresh job lease lost")

    for stage in ("exact", "mitigations"):
        if stage == "exact":
            work = parts
        else:
            candidates = [p for p in parts if (results.get(identity(p)) or {}).get("needs_alternates")
                          and not (results.get(identity(p)) or {}).get("pipeline_discovery_completed")]
            # Most constrained lines first; no catalog search for healthy stock.
            def priority(p):
                result = results.get(identity(p)) or {}
                stock = result.get("stock_total")
                try:
                    capacity = float(stock) / max(1, int(p.get("required_units") or 1))
                except (ValueError, TypeError, OverflowError):
                    capacity = -1
                return (capacity, identity(p))
            def discovery_priority(p):
                from datetime import datetime
                stamp = (results.get(identity(p)) or {}).get("discovery_attempted_at") or ""
                try:
                    attempted = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
                except (ValueError, TypeError, OverflowError):
                    attempted = 0
                return (attempted, *priority(p))
            candidates.sort(key=discovery_priority)
            if "mitigation_work" not in data:
                data["mitigation_work"] = candidates[:DISCOVERY_LIMIT]
            work = data["mitigation_work"]
            budget_deferred = sum(
                1 for p in parts
                if (results.get(identity(p)) or {}).get("discovery_status") == "time_budget_reached"
            )
            data["deferred"] = max(0, len(candidates) - len(work)) + budget_deferred
        if data.get("finished_" + stage):
            continue
        start = int(data.get("offset", 0)) if data.get("stage") == stage else 0
        data.update(stage=stage, processed=start, total=len(work), offset=start)
        checkpoint()
        for offset in range(start, len(work), BATCH_SIZE):
            batch = work[offset:offset + BATCH_SIZE]
            started = time.monotonic()
            completed_keys = set()
            def on_part(item):
                nonlocal last_checkpoint
                key = identity(item)
                results[key] = {**results.get(key, {}), **item}
                completed_keys.add(key)
                data.update(processed=min(len(work), offset + len(completed_keys)),
                            message=f"{stage}: {min(len(work), offset + len(completed_keys))} / {len(work)} parts")
                # Publish rows promptly without rewriting the full job for every part.
                now = time.monotonic()
                if len(completed_keys) == 1 or now - last_checkpoint >= 0.5:
                    checkpoint()
                    last_checkpoint = now
            pipeline = stage == "exact" and len(batch) > 10
            payload_body = {"analysis_id": body["analysis_id"], "stage": stage, "parts": batch}
            if pipeline:
                payload_body["pipeline_discovery"] = True
            response = asyncio.run(execute(payload_body, ctx, on_part))
            payload = json.loads(response.body)
            if response.status_code >= 400:
                raise RuntimeError(str(payload.get("detail") or "Supplier refresh failed"))
            if payload.get("live_lookup_enabled") is False:
                raise RuntimeError(str(payload.get("gap") or "Live supplier lookup unavailable"))
            for item in payload.get("parts") or []:
                results[identity(item)] = {**results.get(identity(item), {}), **item}
            timing_key = "stage1_exact_ms" if stage == "exact" else "stage2_mitigation_ms"
            if pipeline and isinstance(payload.get("timings"), dict):
                for key in ("stage1_exact_ms", "stage2_mitigation_ms"):
                    timings[key] += int(payload["timings"].get(key) or 0)
            else:
                timings[timing_key] += round((time.monotonic() - started) * 1000)
            done = min(offset + len(batch), len(work))
            data.update(processed=done, offset=done, message=f"{stage}: {done} / {len(work)} parts")
            checkpoint()
        data["finished_" + stage] = True
        checkpoint()
    # Retry only unresolved throttled lines once, after the shared provider
    # cooldown. Other results remain usable while the job is queued.
    if not data.get("retry_attempt"):
        retry_parts = []
        providers = set()
        for part in parts:
            result = results.get(identity(part)) or {}
            if result.get("stock_verified") and not result.get("needs_alternates"):
                continue
            for diagnostic in result.get("supplier_diagnostics") or []:
                if diagnostic.get("reason") == "rate_limited":
                    providers.add(str(diagnostic.get("supplier") or "").casefold())
                    if part not in retry_parts:
                        retry_parts.append(part)
        if providers:
            from integrations.supplier_request_manager import shared_state
            try:
                state = shared_state()
                data["provider_cooldowns"] = {p: max(1, round(state.cooldown(p))) for p in providers if p}
            except Exception:
                data["provider_cooldowns"] = {}
        if retry_parts:
            from datetime import datetime, timedelta, timezone
            from integrations.supplier_request_manager import shared_state
            try:
                delay = max([1.0] + [shared_state().cooldown(provider) for provider in providers])
            except Exception:
                delay = 60.0
            retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
            data.update(retry_parts=retry_parts, retry_attempt=1, stage="exact", offset=0,
                        processed=0, total=len(retry_parts), retry_at=retry_at,
                        message="Partial results ready; throttled lines queued for retry.")
            data.pop("finished_exact", None)
            data.pop("finished_mitigations", None)
            data.pop("mitigation_work", None)
            if not queue.schedule(job["id"], owner, data, delay):
                raise RuntimeError("Refresh job lease lost")
            return
    if finalize:
        finalize(body["analysis_id"], workspace_id=job["workspace"])
    data.pop("retry_at", None)
    data.update(stage="complete", message="Supplier refresh complete.")
    checkpoint("succeeded")


def _worker_loop(execute):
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
                        LOG.exception("Supply refresh heartbeat failed")

            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            try:
                from apps.api.synthetic_analyze import recalculate_report_health
                run_job(queue, job, owner, execute, finalize=recalculate_report_health)
            except Exception as exc:
                LOG.exception("Supply refresh job failed: %s", job["id"])
                latest = queue.get(job["id"], job["workspace"]) or job
                queue.update(job["id"], owner, {**(latest.get("data") or {}), "error": str(exc)[:240]}, "failed")
            finally:
                heartbeat_stop.set()
                thread.join(timeout=6)
        except Exception:
            LOG.exception("Supply refresh queue unavailable")
            _stop.wait(3)


def start_worker(execute):
    global _worker
    if _worker and _worker.is_alive():
        return
    _stop.clear()
    _worker = threading.Thread(target=_worker_loop, args=(execute,), name="supply-refresh-worker", daemon=True)
    _worker.start()


def stop_worker():
    _stop.set()
