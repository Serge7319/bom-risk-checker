from unittest.mock import Mock

from apps.api import home_assessments as home


def test_home_assessments_reuse_only_identical_scoped_evidence(monkeypatch):
    scorer = Mock(side_effect=lambda part: {"risk_score": part["value"]})
    monkeypatch.setattr(home, "calculate_risk", scorer)
    monkeypatch.setattr(home, "_CACHE", home.OrderedDict())
    clock = [100.0]
    monkeypatch.setattr(home, "monotonic", lambda: clock[0])
    first = home.home_report_assessments("ws-a", "report", [{"value": 1}])
    assert home.home_report_assessments("ws-a", "report", [{"value": 1}]) == first
    assert scorer.call_count == 1
    assert home.home_report_assessments("ws-a", "report", [{"value": 2}])[0]["risk_score"] == 2
    home.home_report_assessments("ws-b", "report", [{"value": 1}])
    assert scorer.call_count == 3
    clock[0] += home._TTL_SECONDS + 1
    home.home_report_assessments("ws-a", "report", [{"value": 1}])
    assert scorer.call_count == 4


def test_home_assessments_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(home, "calculate_risk", lambda part: part.copy())
    monkeypatch.setattr(home, "_CACHE", home.OrderedDict())
    monkeypatch.setattr(home, "_MAX_REPORTS", 2)
    monkeypatch.setattr(home, "_MAX_PARTS", 3)
    for report in range(5):
        home.home_report_assessments("ws", str(report), [{"value": report}])
    assert len(home._CACHE) == 2
    home.home_report_assessments("ws", "large", [{"value": 1}] * 4)
    assert len(home._CACHE) == 2
