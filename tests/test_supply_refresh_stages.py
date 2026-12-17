"""Exercise refresh stage routing without supplier or database calls."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.api import main, legacy_supplier_workflow as workflow


@pytest.mark.parametrize("stage,stock,search", [
    ("exact", 0, False), ("mitigations", 0, True),
    ("mitigations", 100, False), ("both", 0, True),
])
def test_refresh_stage_routes_discovery(monkeypatch, stage, stock, search):
    async def auth(_):
        return {"workspace_id": "workspace"}, None
    monkeypatch.setattr(main, "_auth_context_async", auth)
    monkeypatch.setattr(main, "_get_visible_report", lambda *a, **kw: {
        "parts": [{"MPN": "ABC", "Manufacturer": "Maker", "Quantity": 1}]
    })
    monkeypatch.setattr(workflow, "production_analysis_enabled", lambda: True)
    monkeypatch.setattr(workflow, "configured_supplier_count", lambda: 3)
    monkeypatch.setattr(workflow, "_part_data_for_row", lambda *a, **kw: {
        "stock_total": stock, "supplier_data_verified": True, "lifecycle_status": "Active",
    })
    analysis = Mock(return_value={})
    monkeypatch.setattr(workflow, "_part_analysis", analysis)
    store = SimpleNamespace(save_supply_risk_live_evidence=Mock(return_value={}))
    monkeypatch.setattr(main, "get_store", lambda: store)
    async def payload():
        return {"analysis_id": "report", "stage": stage,
                "parts": [{"mpn": "ABC", "manufacturer": "Maker", "required_units": 10}]}
    response = asyncio.run(main.supply_risk_refresh_post(SimpleNamespace(json=payload)))
    assert response.status_code == 200
    data = json.loads(response.body)
    assert data["parts"][0]["needs_alternates"] is (stock < 10)
    assert analysis.call_args.kwargs["search_alternatives"] is search
    store.save_supply_risk_live_evidence.assert_called_once()
