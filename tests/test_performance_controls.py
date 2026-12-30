import queue
from unittest.mock import patch

import pytest

from apps.api import product_activity_queue as activity
from apps.api.report_preview import dashboard_preview


def event(**changes):
    return {"event": "page_view", "page": "/reports", "session_id": "a" * 36, **changes}


def test_activity_validates_whole_batch_and_scopes_identity():
    q = queue.Queue(maxsize=1)
    with patch.object(activity, "_queue", q):
        with pytest.raises(ValueError):
            activity.enqueue({"user_id": "u", "workspace_id": "w"}, [event(), event(event="invalid")])
        assert q.empty()
        assert activity.enqueue({"user_id": "u", "workspace_id": "w"}, [event(), event()]) == 1
        assert q.get_nowait()[:3] == ("u", "w", "page_view")


def test_preview_removes_raw_evidence_and_preserves_dashboard_fields():
    report = {"id": "r", "total_parts": 1, "parts": [{
        "MPN": "ABC", "Risk Level": "High", "raw_payload": {"secret": "large"},
        "evidence": {"evidence_class": "live-authorized-supplier",
                     "fields": {"price": {"current": True, "evidence_class": "live-authorized-supplier", "raw": "large"}}},
        "supplier_offers": [{"source": "Newark", "stock": 10, "raw_payload": "large"}],
    }], "raw_payload": "large"}
    preview = dashboard_preview(report)
    assert preview["dashboard_preview"]
    assert "raw_payload" not in preview
    part = preview["parts"][0]
    assert part["MPN"] == "ABC"
    assert part["supplier_offers"] == [{"source": "Newark", "stock": 10}]
    assert "raw" not in part["evidence"]["fields"]["price"]
    assert "raw_payload" in report["parts"][0]


def test_dashboard_preview_preserves_fixture_visibility():
    from apps.api.report_visibility import is_internal_test_fixture_analysis
    for flag in ("internal_test_fixture", "is_test_fixture"):
        assert is_internal_test_fixture_analysis(dashboard_preview({flag: True, "parts": []}))


def test_request_timing_context_is_scoped():
    from apps.api.request_timing import TIMINGS, add
    values = {}
    token = TIMINGS.set(values)
    try:
        add("db_sql", 0.012)
        add("db_sql", 0.008)
        assert values["db_sql"] == pytest.approx(20)
    finally:
        TIMINGS.reset(token)


def test_activity_auth_is_bounded_and_recent_batches_are_dropped():
    with patch.object(activity, "_recent", {}), patch.object(activity, "_inflight", set()):
        first = activity.begin_auth("Bearer one")
        assert first
        assert activity.begin_auth("Bearer one") is None
        second = activity.begin_auth("Bearer two")
        assert second
        assert activity.begin_auth("Bearer three") is None
        activity.end_auth(first, accepted=True)
        activity.end_auth(second, accepted=False)
        assert activity.begin_auth("Bearer one") is None
        retry = activity.begin_auth("Bearer two")
        assert retry
        activity.end_auth(retry, accepted=False)


def test_auth_shares_only_inflight_verification():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from apps.api import supabase_auth
    started, release = Event(), Event()
    calls = []
    def verify(token, **kwargs):
        calls.append(token)
        started.set()
        assert release.wait(3)
        return {"verified": True}
    with patch.object(supabase_auth, "_resolve_bearer_uncached", side_effect=verify):
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(supabase_auth.resolve_bearer, "test-token")
            assert started.wait(3)
            second = executor.submit(supabase_auth.resolve_bearer, "test-token")
            import time
            time.sleep(0.05)
            release.set()
            assert first.result() == second.result()
        assert len(calls) == 1
        supabase_auth.resolve_bearer("test-token")
        assert len(calls) == 2
