import asyncio
import json
from datetime import datetime, timezone

import pytest
from starlette.responses import JSONResponse

from apps.api.supply_refresh_jobs import MemoryQueue, identity, public_job, run_job


def part(mpn="ABC"):
    return {"mpn": mpn, "manufacturer": "Maker", "required_units": 100, "lead_time_horizon_weeks": 0}


def test_workspace_scoped_dedup_and_lease_recovery():
    queue = MemoryQueue()
    body = {"analysis_id": "bom", "parts": [part()]}
    job = queue.enqueue("one", body)
    assert queue.enqueue("one", body)["id"] == job["id"]
    assert queue.enqueue("two", body)["id"] != job["id"]
    assert queue.get(job["id"], "two") is None
    claimed = queue.claim("worker-1")
    assert claimed["id"] == job["id"]
    assert not queue.update(job["id"], "wrong", {})
    queue.jobs[job["id"]]["lease"] = 0
    recovered = queue.claim("worker-2")
    assert recovered["id"] == job["id"]
    assert not queue.update(job["id"], "worker-1", {})


def test_progress_stages_and_partial_results():
    queue = MemoryQueue()
    body = {"analysis_id": "bom", "parts": [part("A"), part("B"), part("C"), part("D")]}
    queue.enqueue("workspace", body)
    job = queue.claim("worker")
    calls, progress = [], []

    async def execute(payload, ctx, on_part):
        assert ctx == {"workspace_id": "workspace"}
        calls.append((payload["stage"], [p["mpn"] for p in payload["parts"]]))
        results = []
        for p in payload["parts"]:
            item = {**p, "stock_verified": True, "needs_alternates": p["mpn"] == "B",
                    "stock_total": 0 if p["mpn"] == "B" else 200}
            if payload["stage"] == "mitigations":
                item["alternates"] = [{"mpn": "ALT", "stock": 200}]
            on_part(item)
            progress.append(public_job(queue.get(job["id"], "workspace")))
            results.append(item)
        return JSONResponse({"parts": results, "live_lookup_enabled": True})

    run_job(queue, job, "worker", execute)
    final = public_job(queue.get(job["id"], "workspace"))
    assert calls == [("exact", ["A", "B", "C", "D"]), ("mitigations", ["B"])]
    assert progress[0]["status"] == "running" and progress[0]["processed"] == 1
    assert final["status"] == "succeeded" and len(final["parts"]) == 4
    assert next(p for p in final["parts"] if p["mpn"] == "B")["alternates"][0]["mpn"] == "ALT"
    assert "_discovery_context" not in json.dumps(final)


def test_total_elapsed_includes_queue_wait():
    import time
    queue = MemoryQueue()
    queued = queue.enqueue("workspace", {"analysis_id": "bom", "parts": [part()]})
    queue.jobs[queued["id"]]["created"] = time.time() - 5
    job = queue.claim("worker")

    async def execute(payload, ctx, on_part):
        return JSONResponse({"parts": [{**part(), "stock_verified": True, "needs_alternates": False}]})

    run_job(queue, job, "worker", execute)
    final = public_job(queue.get(job["id"], "workspace"))
    assert final["status"] == "succeeded"
    assert final["timings"]["elapsed_ms"] >= 5000


def test_throttled_lines_retry_once_without_blocking_other_results(monkeypatch):
    from integrations import supplier_request_manager as pacing
    monkeypatch.setattr(pacing, "shared_state", lambda: type("State", (), {"cooldown": lambda self, provider: 90})())
    queue = MemoryQueue()
    queue.enqueue("workspace", {"analysis_id": "bom", "parts": [part("A"), part("B")]})
    job = queue.claim("worker")

    async def execute(payload, ctx, on_part):
        results = []
        for p in payload["parts"]:
            item = {**p, "stock_verified": p["mpn"] == "B", "needs_alternates": False,
                    "supplier_diagnostics": [{"supplier": "DigiKey", "reason": "rate_limited"}] if p["mpn"] == "A" else []}
            on_part(item)
            results.append(item)
        return JSONResponse({"parts": results})

    run_job(queue, job, "worker", execute)
    waiting = queue.get(job["id"], "workspace")
    assert waiting["status"] == "queued" and waiting["data"]["retry_at"]
    assert [p["mpn"] for p in waiting["data"]["retry_parts"]] == ["A"]
    assert queue.claim("other") is None
    queue.jobs[job["id"]]["available_at"] = 0
    retry = queue.claim("other")
    run_job(queue, retry, "other", execute)
    final = queue.get(job["id"], "workspace")
    assert final["status"] == "succeeded" and len(final["data"]["parts"]) == 2


def test_postgres_queue_claim_respects_scheduled_retry_and_workspace():
    import os
    import uuid
    from apps.api.supply_refresh_jobs import PostgresQueue
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    queue = PostgresQueue(dsn)
    workspace = "test-" + str(uuid.uuid4())
    try:
        job = queue.enqueue(workspace, {"analysis_id": "bom", "parts": [part()]})
        assert queue.get(job["id"], "different") is None
        # Other test jobs may share the queue, so claim this specific test row
        # through a guarded lease before exercising scheduling.
        with queue.connection() as conn:
            conn.execute("UPDATE cadivor_supply_refresh_jobs SET status='running', owner='test' WHERE id=%s", (job["id"],))
        assert queue.schedule(job["id"], "test", {"retry_at": "later"}, 300)
        assert queue.claim("other") is None
        with queue.connection() as conn:
            conn.execute("UPDATE cadivor_supply_refresh_jobs SET available_at=now() WHERE id=%s", (job["id"],))
        claimed = queue.claim("other")
        assert claimed["id"] == job["id"]
        assert not queue.update(job["id"], "test", {})
        assert queue.update(job["id"], "other", {}, "succeeded")
    finally:
        with queue.connection() as conn:
            conn.execute("DELETE FROM cadivor_supply_refresh_jobs WHERE workspace=%s", (workspace,))


def test_bulk_exact_results_stream_before_completion():
    queue = MemoryQueue()
    parts = [part(f"MPN-{i}") for i in range(50)]
    queue.enqueue("workspace", {"analysis_id": "bom", "parts": parts})
    job = queue.claim("worker")
    seen = []

    async def execute(payload, ctx, on_part):
        assert payload["stage"] == "exact"
        rows = []
        for p in payload["parts"]:
            row = {**p, "stock_verified": True, "needs_alternates": False}
            on_part(row)
            rows.append(row)
            if len(rows) == 1:
                seen.append(public_job(queue.get(job["id"], "workspace")))
        return JSONResponse({"parts": rows, "live_lookup_enabled": True})

    run_job(queue, job, "worker", execute)
    assert seen[0]["processed"] == 1
    assert len(public_job(queue.get(job["id"], "workspace"))["parts"]) == 50


def test_pipeline_does_not_repeat_completed_discovery():
    queue = MemoryQueue()
    parts = [part(f"MPN-{i}") for i in range(12)]
    queue.enqueue("workspace", {"analysis_id": "bom", "parts": parts})
    job = queue.claim("worker")
    calls = []

    async def execute(payload, ctx, on_part):
        calls.append(payload)
        rows = [{**p, "needs_alternates": True, "pipeline_discovery_completed": True} for p in payload["parts"]]
        for row in rows:
            on_part(row)
        return JSONResponse({"parts": rows, "timings": {"stage1_exact_ms": 500, "stage2_mitigation_ms": 300}})

    run_job(queue, job, "worker", execute)
    result = public_job(queue.get(job["id"], "workspace"))
    assert len(calls) == 1 and calls[0]["pipeline_discovery"]
    assert result["status"] == "succeeded"
    assert result["timings"]["stage1_exact_ms"] == 500
