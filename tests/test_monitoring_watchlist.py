from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from apps.api import monitoring_scheduler, monitoring_store
from apps.api.monitoring_watchlist import grouped_watch_analyses
from apps.api.workspace_store import WorkspaceStore


def row(aid, revision, created, revision_created=None, **extra):
    return {
        "workspace_id": "w", "analysis_id": aid, "project_name": "SPY-8",
        "bom_name": "PDU", "revision": revision, "created_at": created,
        "revision_created_at": revision_created, "total_parts": 10, **extra,
    }


class MonitoringWatchlistTests(TestCase):
    def test_current_revision_deduplicates_reruns_and_keeps_history(self):
        rows = [
            row("e1", "E", "2026-12-01", "2026-12-01"),
            row("e2", "E", "2026-12-05", "2026-12-01"),
            row("d1", "D", "2026-11-01", "2026-11-01"),
            row("d-rerun", "D", "2026-12-20", "2026-11-01"),
            row("other", "E", "2026-12-02", "2026-12-02", bom_name="Controller"),
            row("other-ws", "E", "2026-12-02", "2026-12-02", workspace_id="other"),
        ]
        selected = grouped_watch_analyses(rows)
        self.assertEqual({r["analysis_id"] for r in selected if r["is_current"]}, {"e2", "other", "other-ws"})
        self.assertEqual({r["analysis_id"] for r in selected if not r["is_current"]}, {"d-rerun"})

    def test_legacy_revision_order_uses_first_run_not_late_rerun(self):
        selected = grouped_watch_analyses([
            row("old", "D", "2026-11-01"), row("rerun", "D", "2026-12-20"),
            row("new", "E", "2026-12-01"),
        ])
        self.assertEqual([r["analysis_id"] for r in selected if r["is_current"]], ["new"])

    def test_scheduler_deduplicates_before_applying_unwatch_and_capacity(self):
        scopes = [row("old", "D", "2026-11-01", "2026-11-01"),
                  row("e1", "E", "2026-12-01", "2026-12-01"),
                  row("e2", "E", "2026-12-02", "2026-12-01")]
        class Store:
            def list_monitoring_analyses(self):
                return scopes
        with patch.object(monitoring_scheduler, "get_store", return_value=Store()), \
             patch.object(monitoring_store, "list_user_preferences", return_value=[{"workspace_id": "w"}]), \
             patch.object(monitoring_store, "unwatched_analysis_ids", return_value=set()) as excluded, \
             patch.object(monitoring_store, "get_workspace_monitoring_capacity", return_value=10):
            self.assertEqual(monitoring_scheduler.run_scheduled_cycle(dry_run=True)["analysis_count"], 1)
            excluded.return_value = {"e2"}
            self.assertEqual(monitoring_scheduler.run_scheduled_cycle(dry_run=True)["analysis_count"], 0)

    def test_last_checked_uses_full_live_checks_only(self):
        history = [
            {"analysis_id": "a", "mode": "live-authorized-supplier", "scope": "analysis", "ran_at": "2026-12-20"},
            {"analysis_id": "a", "mode": "live-authorized-supplier", "scope": "part", "ran_at": "2026-12-22"},
            {"analysis_id": "b", "mode": "synthetic-preview", "scope": "analysis", "ran_at": "2026-12-22"},
        ]
        with patch.object(monitoring_store, "_use_postgres", return_value=False), \
             patch.object(monitoring_store, "_load_state", return_value={"workspaces": {"w": {"refresh_history": history}}}):
            self.assertEqual(monitoring_store.last_analysis_refreshes("w"), {"a": "2026-12-20"})

    def test_file_store_supplies_matching_revision_metadata(self):
        with TemporaryDirectory() as temp:
            store = WorkspaceStore(Path(temp) / "workspace.json")
            for aid, rev in [("d", "D"), ("e1", "E"), ("e2", "E")]:
                store.upsert_analysis_report({"id": aid, "total_parts": 10}, workspace_id="w",
                                             project_name="SPY-8", bom_name="PDU", revision=rev)
            reports = store.list_reports(workspace_id="w")
            scopes = store.list_monitoring_analyses()
            self.assertTrue(all(r["project_label"] == "SPY-8" and r["revision_created_at"] for r in reports))
            self.assertEqual({r["analysis_id"] for r in grouped_watch_analyses(scopes) if r["is_current"]}, {"e2"})
