"""Offline tests for exact Mouser batches and durable primary recovery."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading

import pytest

from integrations import mouser_client as mouser
from integrations import supplier_telemetry as telemetry
from integrations.supplier_request_manager import supplier_primary_query_only
from apps.api import bom_discovery_jobs as jobs, bom_primary_recovery as recovery
from apps.api import legacy_supplier_workflow as workflow, synthetic_analyze as analysis
from apps.api.workspace_store import WorkspaceStore, WorkspaceAccessError
from apps.api.supply_refresh_jobs import MemoryQueue


def test_exact_batch_matches_each_mpn_and_manufacturer(monkeypatch):
    calls = []
    monkeypatch.setattr(mouser, "get_secret", lambda *a, **kw: "test")
    def search(endpoint, payload, key):
        numbers = payload["SearchByPartRequest"]["mouserPartNumber"].split("|")
        calls.append(numbers)
        assert endpoint == "partnumber"
        # Reverse order and include a different manufacturer's conflicting MPN.
        rows = [{"ManufacturerPartNumber": n, "Manufacturer": "Maker"} for n in reversed(numbers)]
        rows.insert(0, {"ManufacturerPartNumber": numbers[0], "Manufacturer": "Wrong"})
        return rows, False
    monkeypatch.setattr(mouser, "_mouser_search_parts", search)
    monkeypatch.setattr(mouser, "normalize_mouser_part", lambda p: dict(p))
    batcher = mouser.MouserPrimaryBatcher()
    with ThreadPoolExecutor(max_workers=10) as pool:
        result = list(pool.map(lambda n: batcher.lookup(f"PART-{n}", "Maker"), range(10)))
    assert len(calls) == 1
    assert [p["ManufacturerPartNumber"] for p in result] == [f"PART-{i}" for i in range(10)]
    assert all(p["Manufacturer"] == "Maker" for p in result)


def test_batch_failure_reaches_every_waiter_without_single_retry(monkeypatch):
    monkeypatch.setattr(mouser, "get_secret", lambda *a, **kw: "test")
    monkeypatch.setattr(mouser, "_mouser_search_parts", lambda *a: ([], True))
    monkeypatch.setattr(mouser, "_search_mouser_single", lambda *a, **kw: pytest.fail("unexpected retry"))
    batcher = mouser.MouserPrimaryBatcher()
    def lookup(n):
        with pytest.raises(RuntimeError, match="batch search"):
            batcher.lookup(f"PART-{n}", "")
    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(lookup, range(10)))


def test_batch_limit_and_context_do_not_deadlock(monkeypatch):
    calls = []
    lock = threading.Lock()
    monkeypatch.setattr(mouser, "get_secret", lambda *a, **kw: "test")
    def search(endpoint, payload, key):
        numbers = payload["SearchByPartRequest"]["mouserPartNumber"].split("|")
        with lock:
            calls.append(numbers)
        return [{"ManufacturerPartNumber": n, "Manufacturer": "Maker"} for n in numbers], False
    monkeypatch.setattr(mouser, "_mouser_search_parts", search)
    monkeypatch.setattr(mouser, "normalize_mouser_part", lambda p: dict(p))
    batcher = mouser.MouserPrimaryBatcher()
    with ThreadPoolExecutor(max_workers=30) as pool:
        result = list(pool.map(lambda n: batcher.lookup(f"PART-{n}", "Maker"), range(60)))
    assert len(result) == 60
    assert all(1 <= len(batch) <= 10 for batch in calls)
    assert sorted(n for batch in calls for n in batch) == sorted(f"PART-{n}" for n in range(60))


def test_primary_recovery_rechecks_only_deferred_and_preserves_source(tmp_path, monkeypatch):
    store, queue = WorkspaceStore(tmp_path / "workspace.json"), MemoryQueue()
    monkeypatch.setattr(analysis, "get_store", lambda: store)
    monkeypatch.setattr(jobs, "_queue", queue)
    monkeypatch.setattr(workflow, "_needs_alternative_search", lambda *a, **kw: False)
    calls = []
    defer = [True]
    def lookup(row, **kwargs):
        mpn = row["mpn"]
        calls.append(mpn)
        if mpn == "PART-2" and defer[0]:
            telemetry.event("DigiKey", "locally_deferred")
        return {"mpn": mpn, "manufacturer_part_number": mpn, "manufacturer": "Maker",
                "bom_manufacturer": "Maker", "quantity": 1, "supplier_data_verified": True,
                "stock_data_complete": True, "stock_total": 10, "lifecycle_status": "Active",
                "source": "mock"}
    monkeypatch.setattr(workflow, "_part_data_for_row", lookup)
    report = analysis.analyze_upload(filename="test.csv",
        payload=b"MPN,Manufacturer,Quantity\nPART-1,Maker,1\nPART-2,Maker,1\nPART-3,Maker,1\n",
        workspace_id="ws", project_name="Project", bom_name="BOM", revision="A",
        analysis_mode="legacy-supplier")
    assert report["primary_recovery"]["pending_identities"] == 1
    assert sorted(calls) == ["PART-1", "PART-2", "PART-3"]
    # Advance the queue's scheduled availability without sleeping.
    for queued in queue.jobs.values():
        queued["available_at"] = 0
    job = queue.claim("worker")
    assert job["body"]["kind"] == "primary_resume"
    defer[0] = False
    jobs.run_job(queue, job, "worker", store=store)
    assert calls.count("PART-2") == 2
    assert calls.count("PART-1") == calls.count("PART-3") == 1
    source = store.get_report(report["id"], workspace_id="ws")
    assert source["primary_recovery"]["status"] == "complete"
    result = store.get_report(source["primary_recovery"]["report_id"], workspace_id="ws")
    assert result["derived_from_analysis_id"] == report["id"]
    assert result["revision"].startswith("A-recovery-")
    assert queue.get(job["id"], "ws")["status"] == "succeeded"
    with pytest.raises(WorkspaceAccessError):
        store.patch_primary_recovery(report["id"], workspace_id="other", metadata={})


def test_primary_recovery_waits_without_repeating_completed_rows(tmp_path, monkeypatch):
    store, queue = WorkspaceStore(tmp_path / "workspace.json"), MemoryQueue()
    monkeypatch.setattr(analysis, "get_store", lambda: store)
    monkeypatch.setattr(jobs, "_queue", queue)
    monkeypatch.setattr(workflow, "_needs_alternative_search", lambda *a, **kw: False)
    calls = []
    def lookup(row, **kwargs):
        mpn = row["mpn"]
        calls.append(mpn)
        if mpn == "PART-2":
            telemetry.event("DigiKey", "deferred_daily_budget")
            telemetry.event("DigiKey", "locally_deferred")
        return {"mpn": mpn, "manufacturer_part_number": mpn, "manufacturer": "Maker",
                "bom_manufacturer": "Maker", "stock_total": 10, "lifecycle_status": "Active",
                "supplier_data_verified": True}
    monkeypatch.setattr(workflow, "_part_data_for_row", lookup)
    monkeypatch.setattr(recovery, "retry_delay", lambda collector, **kw: 3600)
    report = analysis.analyze_upload(filename="test.csv",
        payload=b"MPN,Manufacturer,Quantity\nPART-1,Maker,1\nPART-2,Maker,1\n",
        workspace_id="ws", project_name="Project", bom_name="BOM", revision="A",
        analysis_mode="legacy-supplier")
    # Advance the queue's scheduled availability without sleeping.
    for queued in queue.jobs.values():
        queued["available_at"] = 0
    job = queue.claim("worker")
    jobs.run_job(queue, job, "worker", store=store)
    assert queue.get(job["id"], "ws")["status"] == "queued"
    assert queue.claim("another") is None
    assert calls.count("PART-1") == 1 and calls.count("PART-2") == 2
    assert store.get_report(report["id"], workspace_id="ws")["primary_recovery"]["status"] == "waiting"


def test_deferred_alternates_wait_without_consuming_attempts(tmp_path, monkeypatch):
    from apps.api.bom_discovery_identity import identity
    store, queue = WorkspaceStore(tmp_path / "workspace.json"), MemoryQueue()
    part = {"mpn": "PART-1", "bom_manufacturer": "Maker"}
    store.upsert_analysis_report({"id": "report", "parts": [part]}, workspace_id="ws")
    queue.enqueue("ws", {"analysis_id": "report", "tasks": [
        {"key": identity(part), "row": part, "part": part, "priority": 0}]})
    monkeypatch.setattr(recovery, "retry_delay", lambda collector, **kw: 3600)
    job = queue.claim("worker")
    def deferred(task):
        telemetry.event("Mouser", "locally_deferred")
        telemetry.event("Mouser", "deferred_daily_budget")
        return {"discovery_status": "Search unavailable"}
    jobs.run_job(queue, job, "worker", store=store, discover=deferred)
    saved = queue.get(job["id"], "ws")
    assert saved["status"] == "queued"
    assert not saved["data"]["discovery_attempts"]
    assert queue.claim("other") is None
    queue.jobs[job["id"]]["available_at"] = 0
    job = queue.claim("worker")
    jobs.run_job(queue, job, "worker", store=store,
                 discover=lambda task: {"discovery_status": "Candidates returned"})
    assert queue.get(job["id"], "ws")["status"] == "succeeded"


def test_postgres_recovered_revision_preserves_source_and_tenant(tmp_path):
    import os
    import uuid
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from apps.api.postgres_store import PostgresWorkspaceStore
    schema = "recovery_test_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as root:
        root.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            scoped_dsn = make_conninfo(dsn, options=f"-c search_path={schema}")
            store = PostgresWorkspaceStore(scoped_dsn)
            source = store.upsert_analysis_report({"id": "source", "parts": []},
                workspace_id="ws", project_name="P", bom_name="B", revision="A")
            store.upsert_analysis_report({"id": "recovered", "parts": []},
                workspace_id="ws", project_name="P", bom_name="B", revision="A-recovered", make_latest=False)
            store.patch_primary_recovery("source", workspace_id="ws",
                metadata={"status": "complete", "report_id": "recovered"})
            assert store.get_report("source", workspace_id="ws")["primary_recovery"]["report_id"] == "recovered"
            with pytest.raises(WorkspaceAccessError):
                store.patch_primary_recovery("source", workspace_id="other", metadata={})
            with psycopg.connect(scoped_dsn) as conn:
                assert conn.execute("SELECT latest_analysis_id FROM migration_boms WHERE id=%s",
                                    (source["bom_id"],)).fetchone()[0] == "source"
            queue = jobs.PostgresQueue(scoped_dsn)
            queue.enqueue("ws", {"analysis_id": "source", "kind": "primary_resume"}, delay_seconds=3600)
            assert queue.claim("worker") is None
        finally:
            root.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
