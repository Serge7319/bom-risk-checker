from unittest.mock import Mock, patch

from apps.api.postgres_store import PostgresWorkspaceStore
from apps.api.synthetic_analyze import assess_saved_report, current_priority_items
from src.risk_engine import calculate_risk


def test_reused_risk_assessments_match_home_results():
    parts = [
        {"mpn": "A", "lifecycle_status": "Obsolete"},
        {"mpn": "B", "lifecycle_status": "Active", "quantity": 2},
    ]
    report = {"parts": parts}
    assessments = [calculate_risk(part) for part in parts]
    assert assess_saved_report(report, assessments=assessments) == assess_saved_report(report)
    assert current_priority_items(report, assessments=assessments) == current_priority_items(report)
    assert current_priority_items(report, assessments=assessments, limit=1) == current_priority_items(report)[:1]
    assert assess_saved_report(report, assessments=[]) == assess_saved_report(report)


def test_home_snapshot_is_workspace_scoped_and_keeps_empty_projects():
    store = object.__new__(PostgresWorkspaceStore)
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        {"kind": "summary", "payload": {"id": "a1", "filename": "bom.csv"}},
        {"kind": "parts", "payload": {"id": "a1", "parts": [{"mpn": "A"}]}},
        {"kind": "project", "payload": {"project_id": "p1", "bom_id": "b1", "latest_analysis_id": "a1"}},
        {"kind": "project", "payload": {"project_id": "p2", "bom_id": None, "latest_analysis_id": None}},
    ]
    context = Mock()
    context.__enter__ = Mock(return_value=conn)
    context.__exit__ = Mock(return_value=False)
    with patch.object(store, "_connect", return_value=context):
        reports, parts, projects = store.home_dashboard_snapshot(workspace_id="workspace-a")
    sql, args = conn.execute.call_args.args
    assert "p.workspace_id = %s" in sql and "b.workspace_id = p.workspace_id" in sql
    assert args == ("workspace-a", "workspace-a", "workspace-a")
    assert reports[0]["analysis_id"] == "a1"
    assert parts[0]["analysis_id"] == "a1" and parts[0]["workspace_id"] == "workspace-a"
    assert projects[0]["boms"] == [{"id": "b1", "latest_analysis_id": "a1"}]
    assert projects[1]["boms"] == []
