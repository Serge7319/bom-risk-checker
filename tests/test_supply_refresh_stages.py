"""Exercise refresh stage routing without supplier or database calls."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.api import main, legacy_supplier_workflow as workflow
from apps.api.supply_refresh import snapshot_key


@pytest.fixture
def refresh(monkeypatch):
    saved = {}
    async def auth(_):
        return {"workspace_id": "workspace"}, None
    monkeypatch.setattr(main, "_auth_context_async", auth)
    monkeypatch.setattr(main, "_get_visible_report", lambda *a, **kw: {
        "parts": [{"MPN": "ABC", "Manufacturer": "Maker", "Quantity": 1}],
        "supply_risk_live_evidence": saved.copy(),
    })
    monkeypatch.setattr(workflow, "production_analysis_enabled", lambda: True)
    monkeypatch.setattr(workflow, "configured_supplier_count", lambda: 3)
    lookup = Mock(return_value={"stock_total": 0, "supplier_data_verified": True, "lifecycle_status": "Active"})
    analysis = Mock(return_value={"discovery_status": "Candidates returned", "alternate_candidates": []})
    monkeypatch.setattr(workflow, "_part_data_for_row", lookup)
    monkeypatch.setattr(workflow, "_part_analysis", analysis)
    def save(_, *, workspace_id, evidence_by_part):
        saved.update(evidence_by_part)
        return saved.copy()
    monkeypatch.setattr(main, "get_store", lambda: SimpleNamespace(save_supply_risk_live_evidence=save))
    def run(stage):
        async def payload():
            return {"analysis_id": "report", "stage": stage,
                    "parts": [{"mpn": "ABC", "manufacturer": "Maker", "required_units": 10}]}
        response = asyncio.run(main.supply_risk_refresh_post(SimpleNamespace(json=payload)))
        return response.status_code, json.loads(response.body)
    return run, saved, lookup, analysis


def test_stages_reuse_exact_evidence(refresh):
    run, saved, lookup, analysis = refresh
    status, exact = run("exact")
    assert status == 200 and exact["parts"][0]["needs_alternates"]
    assert "_discovery_context" not in exact["parts"][0]
    assert "_discovery_context" in saved[snapshot_key("ABC", "Maker")]
    assert lookup.call_count == 1 and not analysis.called
    status, result = run("mitigations")
    assert status == 200 and lookup.call_count == 1
    assert analysis.call_args.kwargs["reuse_original_data"] is True
    assert analysis.call_args.kwargs["discovery_budget_seconds"] == 4
    assert result["timings"]["stage1_exact_ms"] == 0
    assert result["parts"][0]["discovery_status"] == "Candidates returned"
    assert result["parts"][0]["stock_total"] == 0


def test_missing_snapshot_never_requeries_exact(refresh):
    run, _, lookup, analysis = refresh
    status, result = run("mitigations")
    assert status == 200
    assert result["parts"][0]["discovery_status"] == "exact_snapshot_missing_or_stale"
    assert not lookup.called and not analysis.called


def test_both_stages_lookup_once(refresh):
    run, _, lookup, analysis = refresh
    status, result = run("both")
    assert status == 200 and lookup.call_count == 1 and analysis.call_count == 1
    assert result["parts"][0]["needs_alternates"]


def test_pipeline_discovers_blockers_before_all_exact_lookups_finish(refresh, monkeypatch):
    import threading
    _, saved, lookup, analysis = refresh
    discovery_started = threading.Event()
    parts = [{"mpn": f"P{i}", "manufacturer": "Maker", "required_units": 10} for i in range(12)]
    monkeypatch.setattr(main, "_get_visible_report", lambda *a, **kw: {
        "parts": [{"MPN": p["mpn"], "Manufacturer": "Maker"} for p in parts],
        "supply_risk_live_evidence": saved.copy(),
    })

    def exact(row, **kwargs):
        if row["mpn"] == "P11":
            assert discovery_started.wait(3), "discovery did not overlap exact lookups"
        return {"stock_total": 0, "supplier_data_verified": True, "lifecycle_status": "Active"}

    def discover(*args, **kwargs):
        discovery_started.set()
        return {"discovery_status": "Candidates returned", "alternate_candidates": []}

    monkeypatch.setattr(workflow, "_part_data_for_row", exact)
    monkeypatch.setattr(workflow, "_part_analysis", discover)
    updates = []
    response = asyncio.run(main.execute_supply_risk_refresh(
        {"analysis_id": "report", "stage": "exact", "parts": parts, "pipeline_discovery": True},
        {"workspace_id": "workspace"}, updates.append,
    ))
    result = json.loads(response.body)
    assert response.status_code == 200
    assert len(result["parts"]) == 12
    assert all(p["pipeline_discovery_completed"] for p in result["parts"])
    assert all(p["discovery_status"] == "Candidates returned" for p in result["parts"])
    assert len(updates) == 24


def test_no_discovery_when_stock_covers_target(refresh):
    run, _, lookup, analysis = refresh
    lookup.return_value["all_supplier_results"] = [{
        "source": "DigiKey", "provider_status": "ok", "manufacturer_part_number": "ABC",
        "manufacturer": "Maker", "stock_total": 100, "lead_time_weeks": 4,
    }]
    run("exact")
    status, result = run("mitigations")
    assert status == 200 and not result["parts"][0]["needs_alternates"]
    assert lookup.call_count == 1 and not analysis.called


def test_aggregate_only_stock_does_not_skip_discovery(refresh):
    run, _, lookup, analysis = refresh
    lookup.return_value["stock_total"] = 100
    _, exact = run("exact")
    assert exact["parts"][0]["readiness"]["reasons"] == ["stock_unverified"]
    run("mitigations")
    assert analysis.called


def test_exact_refresh_preserves_discovery_history_and_original_evidence_time(refresh):
    run, saved, _, _ = refresh
    run("exact")
    run("mitigations")
    key = snapshot_key("ABC", "Maker")
    attempted = saved[key]["discovery_attempted_at"]
    saved[key]["alternates"] = [{"mpn": "ALT", "retrieved_at": "2026-01-01T00:00:00Z"}]
    _, result = run("exact")
    part = result["parts"][0]
    assert part["discovery_attempted_at"] == attempted
    assert part["alternates"][0]["retrieved_at"] == "2026-01-01T00:00:00Z"


def test_background_job_api_executes_and_scopes_results(refresh, monkeypatch):
    from starlette.testclient import TestClient
    from apps.api import supply_refresh_jobs as jobs

    _, saved, lookup, analysis = refresh
    queue = jobs.MemoryQueue()
    monkeypatch.setattr(jobs, "_queue", queue)
    client = TestClient(main.app)
    response = client.post("/tools/supply-risk/refresh-jobs", json={
        "analysis_id": "report",
        "parts": [{"mpn": "ABC", "manufacturer": "Maker", "required_units": 10}],
    })
    assert response.status_code == 202
    job_id = response.json()["job"]["job_id"]
    assert not lookup.called  # Enqueue does not wait on suppliers.
    job = queue.claim("worker")
    jobs.run_job(queue, job, "worker", main.supply_refresh_worker_execute)
    result = client.get(f"/tools/supply-risk/refresh-jobs/{job_id}").json()["job"]
    assert result["status"] == "succeeded"
    assert result["parts"][0]["needs_alternates"]
    assert "_discovery_context" not in result["parts"][0]
    assert saved and lookup.called and analysis.called

    async def other_workspace(_):
        return {"workspace_id": "another-workspace"}, None
    monkeypatch.setattr(main, "_auth_context_async", other_workspace)
    assert client.get(f"/tools/supply-risk/refresh-jobs/{job_id}").status_code == 404


def test_bulk_pipeline_budget_returns_unverified_rows_without_supplier_calls(refresh, monkeypatch):
    from apps.api import supply_refresh
    _, saved, lookup, analysis = refresh
    parts = [{"mpn": f"P{i}", "manufacturer": "Maker", "required_units": 10} for i in range(12)]
    monkeypatch.setattr(supply_refresh, "EXACT_BATCH_BUDGET_SECONDS", 0)
    monkeypatch.setattr(main, "_get_visible_report", lambda *a, **kw: {
        "parts": [{"MPN": p["mpn"], "Manufacturer": "Maker"} for p in parts],
        "supply_risk_live_evidence": saved.copy(),
    })
    updates = []
    response = asyncio.run(main.execute_supply_risk_refresh(
        {"analysis_id": "report", "stage": "exact", "parts": parts, "pipeline_discovery": True},
        {"workspace_id": "workspace"}, updates.append,
    ))
    result = json.loads(response.body)
    assert response.status_code == 200
    assert len(result["parts"]) == 12 and len(updates) == 12
    assert all(not p["stock_verified"] and p["discovery_status"] == "exact_time_budget_reached"
               for p in result["parts"])
    assert not lookup.called and not analysis.called
