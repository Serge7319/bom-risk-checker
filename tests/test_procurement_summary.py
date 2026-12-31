import os
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from urllib.parse import urlparse

import pytest

from apps.api.procurement_projection import _workspace_payload, _workspace_summary


def example():
    return {"ok": True, "analysis_id": "a", "parts": [{
        "mpn": "ABC", "manufacturer": "Maker", "quantity": 2, "lifecycle": "Active",
        "evidence_class": "live-authorized-supplier",
        "supplier_offers": [{"supplier": "Mouser", "currency": "USD", "unit_price": 3,
                             "stock": 10, "stock_verified": True, "price_verified": True,
                             "lead_time_weeks": 2, "lead_time_verified": True}],
        "evidence": {"large": "detail" * 1000},
    }]}


def test_summary_contains_totals_without_offer_evidence():
    summary = _workspace_summary(_workspace_payload(example()))
    assert summary["requires_full"] is False
    assert summary["plans"]["low-cost"] == {"ready": 1, "totals": {"USD": 6}, "suppliers": 1}
    assert summary["parts"][0]["offer"]["supplier"] == "Mouser"
    assert "supplier_offers" not in summary["parts"][0]
    assert "evidence" not in summary["parts"][0]
    assert _workspace_summary({"parts": []})["requires_full"] is True


@pytest.mark.skipif(not os.getenv("CADIVOR_TEST_BENTO_POSTGRES_URL"), reason="local PostgreSQL not configured")
def test_summary_context_is_scoped_and_invalidated():
    from apps.api.postgres_store import PostgresWorkspaceStore, close_workspace_pools
    from apps.api.procurement_projection import get_procurement_projection, procurement_summary_context

    url = os.environ["CADIVOR_TEST_BENTO_POSTGRES_URL"]
    parsed = urlparse(url)
    assert parsed.hostname == "127.0.0.1" and parsed.path == "/cadivor_test"
    store = PostgresWorkspaceStore(url)
    wid, aid = "summary-test-workspace", "summary-test-analysis"
    store.upsert_analysis_report({"id": aid, "filename": "test.csv", "total_parts": 1,
                                 "parts": [{"MPN": "ABC", "Quantity": 2}]},
                                workspace_id=wid, project_name="Summary", bom_name="BOM")
    try:
        with patch("apps.api.migration_tools._build_procurement_payload", return_value=example()) as build:
            get_procurement_projection(store, wid, aid, workspace=True)
            result = procurement_summary_context(store, wid, aid, production=True)
            assert result["summary"]["plans"]["low-cost"]["totals"] == {"USD": 6}
            assert result["requested_analysis_available"] is True
            with patch.object(store, "get_report_reference", side_effect=AssertionError("unexpected report read")):
                assert procurement_summary_context(store, wid, aid, production=True)["summary"] == result["summary"]
            # An existing summary from before the link flag was introduced
            # is checked once and then uses the same fast path.
            with store._connect() as conn:
                conn.execute("""UPDATE migration_procurement_projections
                    SET summary_payload=summary_payload - '_has_decision_links'
                    WHERE workspace_id=%s AND analysis_id=%s""", (wid, aid))
            with patch.object(store, "get_report_reference", wraps=store.get_report_reference) as reference:
                assert procurement_summary_context(store, wid, aid, production=True)["summary"] == result["summary"]
                assert reference.call_count == 1
                procurement_summary_context(store, wid, aid, production=True)
                assert reference.call_count == 1
            with store._connect() as conn:
                conn.execute("""UPDATE migration_procurement_projections
                    SET summary_payload=jsonb_set(summary_payload, '{_has_decision_links}', 'true')
                    WHERE workspace_id=%s AND analysis_id=%s""", (wid, aid))
            assert procurement_summary_context(store, wid, aid, production=True)["summary"]["requires_full"] is True
            other = procurement_summary_context(store, "another-workspace", aid, production=True)
            assert other["reports"] == [] and other["summary"] is None
            assert other["requested_analysis_available"] is False
            store.create_procurement_quote({"analysis_id": aid, "requested_mpn": "ABC",
                                            "requested_manufacturer": "Maker"}, workspace_id=wid)
            assert procurement_summary_context(store, wid, aid, production=True)["summary"]["requires_full"] is True
            assert build.call_count == 1
    finally:
        store.delete_analysis(aid, workspace_id=wid)
        close_workspace_pools()


def test_workspace_auth_transport_rejects_failures_and_does_not_retain_cookies():
    from apps.api import supabase_auth as auth
    from apps.api.sandbox_auth import AuthError
    session = Mock()
    session.request.return_value = Mock(status_code=401)
    with patch.object(auth, "_require_configured", return_value=("https://example.supabase.co", "public")), \
         patch.object(auth, "_AUTH_HTTP", Mock(session=session)):
        with pytest.raises(AuthError) as error:
            auth._workspace_auth_request("GET", "/auth/v1/user", "bad-token")
        assert error.value.status_code == 401
    assert session.cookies.clear.call_count == 2
    session.request.assert_called_once()
    assert session.request.call_args.kwargs["allow_redirects"] is False


def test_workspace_auth_requires_active_account_and_platform_state():
    from apps.api import supabase_auth as auth
    from apps.api.sandbox_auth import AuthError
    with patch.object(auth, "_workspace_auth_request", return_value=[{"account_status": "suspended", "maintenance_mode": False}]):
        with pytest.raises(AuthError) as error:
            auth._workspace_runtime_access("token")
        assert error.value.status_code == 403
    with patch.object(auth, "_workspace_auth_request", return_value=[{"account_status": "active"}]):
        with pytest.raises(AuthError):
            auth._workspace_runtime_access("token")
