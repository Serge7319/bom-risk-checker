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
