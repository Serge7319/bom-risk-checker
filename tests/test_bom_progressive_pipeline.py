"""Offline checks for deduplication, progressive reports and restart safety."""
import io
import json
import os
from types import SimpleNamespace

import pandas as pd
import pytest

from apps.api import bom_discovery_jobs as jobs
from apps.api import legacy_supplier_workflow as workflow
from apps.api import synthetic_analyze as analysis
from apps.api.bom_discovery_identity import identity, priority
from apps.api.workspace_store import WorkspaceStore, WorkspaceAccessError
from integrations import supplier_request_manager as requests_manager
from integrations import supplier_telemetry as telemetry
from apps.api.supply_refresh_jobs import MemoryQueue


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.delenv("CADIVOR_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    requests_manager.clear_local_cache()
    monkeypatch.setattr(requests_manager.LocalState, "reserve", lambda *args: 0.0)
    dsn = os.getenv("CADIVOR_TEST_PIPELINE_POSTGRES_URL")
    if dsn:
        from apps.api.postgres_store import PostgresWorkspaceStore
        store = PostgresWorkspaceStore(dsn)
        queue = jobs.PostgresQueue(dsn)
    else:
        store = WorkspaceStore(tmp_path / "workspace.json")
        queue = MemoryQueue()
    monkeypatch.setattr(analysis, "get_store", lambda: store)
    monkeypatch.setattr(jobs, "_queue", queue)
    return store, queue


def test_identity_does_not_merge_brands_or_ordering_codes():
    assert identity({"mpn": "ABC-12", "manufacturer": "Texas Instruments"}) == identity(
        {"mpn": "abc-12", "manufacturer": "Texas Instruments Inc."})
    assert identity({"mpn": "ABC-12", "manufacturer": "TI"}) != identity(
        {"mpn": "ABC12", "manufacturer": "TI"})
    assert identity({"mpn": "ABC", "manufacturer": "TI"}) != identity(
        {"mpn": "ABC", "manufacturer": "Murata"})


def test_telemetry_counts_actual_requests_cache_and_429(local):
    collector = telemetry.SupplierTelemetry()
    calls = []
    def request():
        calls.append(1)
        return SimpleNamespace(status_code=429, headers={"Retry-After": "1"})
    with telemetry.collect(collector), telemetry.stage("primary"):
        with __import__("concurrent.futures", fromlist=["ThreadPoolExecutor"]).ThreadPoolExecutor(2) as pool:
            def lookup():
                return requests_manager.cached_supplier_lookup(
                    "Mouser", "ABC", "Maker",
                    lambda: requests_manager.supplier_http_request("Mouser", request), lambda _: False)
            telemetry.submit(pool, lookup).result()
            telemetry.submit(pool, lookup).result()
        requests_manager.cached_supplier_lookup("DigiKey", "ABC", "Maker",
            lambda: {"stock": 1}, lambda _: True)
        requests_manager.cached_supplier_lookup("DigiKey", "ABC", "Maker",
            lambda: pytest.fail("cache missed"), lambda _: True)
    data = collector.snapshot()
    assert len(calls) == 2
    assert data["providers"]["Mouser"]["primary"]["http_requests"] == 2
    assert data["providers"]["Mouser"]["primary"]["rate_limited"] == 2
    assert data["providers"]["DigiKey"]["primary"]["cache_hit"] == 1
    assert data["stage_ms"]["primary"] >= 0


@pytest.mark.parametrize("size", [300, 600, 1000])
def test_mocked_large_bom_saved_before_discovery_and_resumes(size, local, monkeypatch):
    store, queue = local
    calls = []
    def lookup(row):
        mpn = row["mpn"]
        calls.append(mpn)
        n = int(mpn.split("-")[-1])
        return {"mpn": mpn, "manufacturer_part_number": mpn, "manufacturer": "Maker",
                "bom_manufacturer": "Maker", "supplier_manufacturer": "Maker",
                "quantity": row.get("quantity"), "supplier_data_verified": True,
                "stock_data_complete": True, "stock_total": 100,
                "lifecycle_status": "Obsolete" if n % 3 == 0 else "Active",
                "source": "mock", "test_flag": n % 3 != 2}
    monkeypatch.setattr(workflow, "_part_data_for_row", lookup)
    monkeypatch.setattr(workflow, "_needs_alternative_search", lambda p, **kw: p["test_flag"])
    monkeypatch.setattr(workflow, "discovery_priority",
                        lambda p, **kw: 0 if p["lifecycle_status"] == "Obsolete" else 1)
    # Duplicate ordering codes preserve line quantities and are checked once.
    rows = [f"TEST-{i},Maker,{i % 5 + 1}" for i in range(size - 10)]
    rows += [f"TEST-{i},Maker,20" for i in range(10)]
    payload = ("MPN,Manufacturer,Quantity\n" + "\n".join(rows)).encode()
    discovered = []
    def discover(task):
        discovered.append((task["key"], task["priority"]))
        return {"Alternate Search Status": "No candidate returned; search coverage is incomplete",
                "discovery_status": "No candidate returned; search coverage is incomplete",
                "alternate_candidates": []}
    report = analysis.analyze_upload(filename="test.csv", payload=payload, workspace_id="ws",
        analysis_mode="legacy-supplier", project_name=f"P-{size}", bom_name="B", revision="A")
    assert report["persisted"]
    assert len(calls) == len(set(calls)) == size - 10
    assert not discovered
    assert report["alternate_discovery"]["status"] == "pending"
    assert store.get_report(report["id"], workspace_id="ws")
    job = queue.claim("worker")
    assert job
    jobs.run_job(queue, job, "worker", store=store, discover=discover)
    final = store.get_report(report["id"], workspace_id="ws")
    assert final["alternate_discovery"]["status"] == "complete"
    assert final["alternate_discovery"]["processed"] == len(discovered)
    assert len({key for key, _ in discovered}) == len(discovered)
    assert queue.get(job["id"], "ws")["status"] == "succeeded"
    # A checkpoint replay uses the saved row markers and makes no repeated searches.
    before = len(discovered)
    jobs.enqueue("ws", report["id"], job["body"]["tasks"])
    replay = queue.claim("worker")
    jobs.run_job(queue, replay, "worker", store=store, discover=discover)
    assert len(discovered) == before
    try:
        foreign = store.get_alternate_discovery_status(report["id"], workspace_id="other")
    except WorkspaceAccessError:
        foreign = None
    assert foreign is None


def test_priority_and_interrupted_batch_recovery(local, monkeypatch):
    store, queue = local
    monkeypatch.setattr(jobs, "BATCH_SIZE", 10)
    parts = [{"mpn": f"P-{i}", "bom_manufacturer": "Maker"} for i in range(14)]
    report = {"id": "analysis", "parts": parts, "alternate_discovery": {"status": "pending"}}
    store.upsert_analysis_report(report, workspace_id="ws", project_name="P", bom_name="B", revision="A")
    tasks = [{"key": identity(p), "row": p, "part": p, "priority": 0 if i < 12 else 1}
             for i, p in enumerate(parts)]
    jobs.enqueue("ws", "analysis", tasks)
    job = queue.claim("worker")
    seen = []
    def discover(task):
        seen.append(task["key"])
        return {"discovery_status": "Candidates returned"}
    original = queue.update
    def fail_checkpoint(*args, **kwargs):
        raise RuntimeError("simulated process loss after report write")
    monkeypatch.setattr(queue, "update", fail_checkpoint)
    with pytest.raises(RuntimeError):
        jobs.run_job(queue, job, "worker", store=store, discover=discover)
    assert len(seen) == 10
    monkeypatch.setattr(queue, "update", original)
    jobs.run_job(queue, job, "worker", store=store, discover=discover)
    assert len(seen) == len(set(seen)) == 14
    assert priority({"lifecycle_status": "Obsolete"}) == 0


@pytest.mark.parametrize("recovers", [True, False])
def test_interrupted_discovery_retries_only_unfinished_parts(local, monkeypatch, recovers):
    store, _ = local
    queue = MemoryQueue()
    parts = [{"mpn": f"P-{i}", "bom_manufacturer": "Maker"} for i in range(2)]
    store.upsert_analysis_report(
        {"id": "retry-report", "parts": parts}, workspace_id="ws",
        project_name="P", bom_name="B", revision="A",
    )
    tasks = [{"key": identity(p), "row": p, "part": p, "priority": 0} for p in parts]
    queue.enqueue("ws", {"analysis_id": "retry-report", "tasks": tasks})
    calls = []

    def discover(task):
        calls.append(task["key"])
        if task["key"] == tasks[1]["key"] and (not recovers or calls.count(task["key"]) == 1):
            return {"discovery_status": "Search unavailable; supplier coverage is incomplete"}
        return {"discovery_status": "Candidates returned"}

    for attempt in range(jobs.MAX_DISCOVERY_ATTEMPTS):
        job = queue.claim("worker")
        assert job
        jobs.run_job(queue, job, "worker", store=store, discover=discover)
        current = queue.get(job["id"], "ws")
        if current["status"] == "succeeded":
            break
        assert current["status"] == "queued"
        assert store.get_report("retry-report", workspace_id="ws")["alternate_discovery"]["status"] == "waiting"
        assert queue.claim("worker") is None
        # Advance the in-memory queue's scheduled time without sleeping.
        queue.jobs[job["id"]]["available_at"] = 0
    assert current["status"] == "succeeded"
    assert calls.count(tasks[0]["key"]) == 1
    assert calls.count(tasks[1]["key"]) == (2 if recovers else jobs.MAX_DISCOVERY_ATTEMPTS)
    report = store.get_report("retry-report", workspace_id="ws")
    assert report["alternate_discovery"]["status"] == ("complete" if recovers else "partial")


def test_discovery_retry_respects_supplier_cooldown(monkeypatch):
    from integrations import supplier_request_manager
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("alternates"):
        telemetry.event("DigiKey", "locally_deferred")
    monkeypatch.setattr(supplier_request_manager, "shared_state",
                        lambda: SimpleNamespace(cooldown=lambda provider: 7200 if provider == "digikey" else 0))
    assert jobs._retry_delay(collector, 1) == 7200
