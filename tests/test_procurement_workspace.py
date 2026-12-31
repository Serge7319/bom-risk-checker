"""The Procurement workspace response is scoped once and never trusts a client workspace."""
import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.api import main
from apps.api.request_timing import RequestTimingMiddleware, record_sql


def test_workspace_bundle_authorizes_once_and_selects_only_visible_ids(monkeypatch):
    auth = Mock(return_value=({"workspace_id": "verified-workspace"}, None))
    store = Mock(backend="postgres")
    store.read_session.return_value = nullcontext()
    store.list_procurement_analyses.return_value = [{"id": "a"}, {"id": "b"}]
    store.list_procurement_quotes.return_value = [{"id": "quote"}]
    store.list_decision_records.return_value = [{"id": "decision"}]
    monkeypatch.setattr(main, "_get_visible_report_reference", lambda *a, **kw: {})
    projection = Mock(return_value={"ok": True, "analysis_id": "b", "parts": [{"mpn": "ABC"}]})
    monkeypatch.setattr(main, "_auth_context", auth)
    monkeypatch.setattr(main, "get_store", lambda: store)
    monkeypatch.setattr(main.migration_tools, "procurement_payload", projection)
    request = SimpleNamespace(query_params={"analysis_id": "b", "workspace_id": "untrusted"})
    response = main.procurement_workspace_get.__wrapped__(request)
    body = json.loads(response.body)
    assert response.headers["cache-control"] == "private, no-store"
    assert body["analysis_id"] == "b" and body["procurement"]["parts"] == [{"mpn": "ABC"}]
    assert body["quotes"] == [{"id": "quote"}] and body["records"] == [{"id": "decision"}]
    store.list_procurement_quotes.assert_called_once_with(workspace_id="verified-workspace", analysis_id="b")
    store.list_decision_records.assert_called_once_with(workspace_id="verified-workspace", analysis_id="b")
    auth.assert_called_once_with(request, skip_entitlements=True, workspace_read_only=True)
    store.list_procurement_analyses.assert_called_once_with(workspace_id="verified-workspace", production=main.is_production_runtime())
    projection.assert_called_once_with(workspace_id="verified-workspace", analysis_id="b", workspace_view=True)

    projection.reset_mock()
    request.query_params["analysis_id"] = "other-workspace"
    body = json.loads(main.procurement_workspace_get.__wrapped__(request).body)
    assert body["requested_analysis_available"] is False
    assert body["analysis_id"] == "a"
    projection.assert_called_once_with(workspace_id="verified-workspace", analysis_id="a", workspace_view=True)


def test_workspace_bundle_denied_and_empty(monkeypatch):
    denied = main._json({"detail": "Unauthorized"}, 401)
    monkeypatch.setattr(main, "_auth_context", lambda *a, **kw: (None, denied))
    store = Mock(backend="postgres")
    monkeypatch.setattr(main, "get_store", lambda: store)
    request = SimpleNamespace(query_params={})
    assert main.procurement_workspace_get.__wrapped__(request) is denied
    store.list_procurement_analyses.assert_not_called()

    monkeypatch.setattr(main, "_auth_context", lambda *a, **kw: ({"workspace_id": "w"}, None))
    store.read_session.return_value = nullcontext()
    store.list_procurement_analyses.return_value = []
    projection = Mock()
    monkeypatch.setattr(main.migration_tools, "procurement_payload", projection)
    body = json.loads(main.procurement_workspace_get.__wrapped__(request).body)
    assert body["analysis_id"] == "" and body["procurement"] is None
    projection.assert_not_called()


def test_workspace_bundle_carries_only_scoped_revision_evidence(monkeypatch):
    store = Mock(backend="postgres")
    store.read_session.return_value = nullcontext()
    store.list_procurement_analyses.return_value = [{"id": "selected"}]
    store.list_procurement_quotes.return_value = []
    store.list_decision_records.return_value = [{"id": "current"}]
    report = {"id": "selected", "used_decision_ids": ["ancestor"]}
    monkeypatch.setattr(main, "_auth_context", lambda *a, **kw: ({"workspace_id": "verified"}, None))
    monkeypatch.setattr(main, "get_store", lambda: store)
    monkeypatch.setattr(main.migration_tools, "procurement_payload", lambda **kw: {"ok": True})
    reference = Mock(return_value=report)
    full_report = Mock(return_value=report)
    carried = Mock(return_value=[{"id": "carried"}])
    monkeypatch.setattr(main, "_get_visible_report_reference", reference)
    monkeypatch.setattr(main, "_get_visible_report", full_report)
    monkeypatch.setattr(main, "_carried_avl_for_report", carried)
    response = main.procurement_workspace_get.__wrapped__(SimpleNamespace(query_params={"workspace_id": "other"}))
    assert json.loads(response.body)["records"] == [{"id": "current"}, {"id": "carried"}]
    reference.assert_called_once_with("selected", workspace_id="verified")
    full_report.assert_called_once_with("selected", workspace_id="verified")
    carried.assert_called_once_with(report, "verified")


def test_workspace_view_preserves_buying_inputs_and_drops_detail():
    from apps.api.procurement_projection import procurement_workspace_view

    offer = {"supplier": "Mouser", "offered_mpn": "ABC", "stock": 50, "stock_verified": True,
             "price_breaks": [{"quantity": 1, "unit_price": 2, "currency": "USD"}], "raw": "large"}
    source = {"analysis_id": "a", "parts": [{"mpn": "ABC", "manufacturer": "Maker", "quantity": 2,
              "evidence_class": "live-authorized-supplier", "evidence": {"fields": {"large": True}},
              "stock_evidence": [1], "supplier_offers": [offer]}]}
    result = procurement_workspace_view(source)
    part = result["parts"][0]
    assert "evidence" not in part and "stock_evidence" not in part
    assert part["quantity"] == 2 and part["supplier_offers"][0]["stock_verified"] is True
    assert part["supplier_offers"][0]["price_breaks"] == [{"quantity": 1, "unit_price": 2}]
    assert "raw" not in part["supplier_offers"][0]
    assert "evidence" in source["parts"][0] and "raw" in offer


def test_sql_round_trips_are_bounded_and_do_not_expose_sql():
    from starlette.responses import JSONResponse
    from apps.api.request_timing import MAX_SQL_SAMPLES

    sent = []
    async def app(scope, receive, send):
        for _ in range(MAX_SQL_SAMPLES + 2):
            record_sql(0.012, "SELECT secret FROM private WHERE token='sensitive'")
        record_sql(0.003, "unexpected sensitive text")
        await JSONResponse({"ok": True})(scope, receive, send)

    async def send(message):
        sent.append(message)

    asyncio.run(RequestTimingMiddleware(app)({"type": "http", "method": "GET"}, None, send))
    header = dict(sent[0]["headers"])[b"server-timing"].decode()
    assert 'db_queries;desc="35"' in header
    assert 'sql_01;dur=12.0;desc="SELECT"' in header
    assert 'sql_samples_omitted;desc="3"' in header
    assert "secret" not in header and "sensitive" not in header
    assert 'db_query_ms;dur=411.0' in header
