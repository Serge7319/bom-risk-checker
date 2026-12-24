from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

import apps.api.main as api_main
from apps.api import monitoring_scheduler, monitoring_store
from apps.api.main import app
from apps.api.sandbox_auth import reset_auth_store_for_tests
from apps.api.team_store import reset_team_store_for_tests
from apps.api.workspace_store import get_store, reset_store_for_tests
from tests.fixtures.sandbox_auth_accounts import SANDBOX_SEED_USERS, SMOKE_EMAIL, SMOKE_PASSWORD


class MonitoringLiveSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ)
        os.environ.update({
            "CADIVOR_SANDBOX_AUTH_SECRET": "test-sandbox-auth-secret-key",
            "CADIVOR_ALLOW_EPHEMERAL_FILE_STORE": "1",
            "CADIVOR_ALLOW_SANDBOX_JWT": "1",
        })
        for name in (
            "CADIVOR_MIGRATION_DATABASE_URL", "RAILWAY_ENVIRONMENT",
            "CADIVOR_FORCE_PRODUCTION_AUTH", "CADIVOR_MONITORING_EMAIL_ENABLED",
            "CADIVOR_MONITORING_SCHEDULER_ENABLED", "CADIVOR_MONITORING_CRON_TOKEN",
            "CADIVOR_MONITORING_SCHEDULE_ATTACHED",
            "CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED",
        ):
            os.environ.pop(name, None)
        root = Path(self.temp.name)
        reset_store_for_tests(root / "workspace.json")
        reset_auth_store_for_tests(root / "auth.json", accounts=SANDBOX_SEED_USERS)
        reset_team_store_for_tests(root / "team.json")
        monitoring_store.reset_monitoring_store_for_tests()
        monitoring_store.reset_email_sink_for_tests()
        api_main._THROTTLE.clear()
        self.client = TestClient(app)
        login = self.client.post("/auth/login", json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.token = login.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}
        me = self.client.get("/auth/me", headers=self.headers)
        self.assertEqual(me.status_code, 200, me.text)
        self.workspace_id = me.json()["workspace_id"]
        self.user_id = me.json()["user_id"]

    def tearDown(self):
        self.client.close()
        os.environ.clear()
        os.environ.update(self.env)
        self.temp.cleanup()

    def _analysis(self, *, mpn="ABC123", manufacturer="", stock=100, price=1.0):
        report = {
            "id": "analysis-monitor-test",
            "mode": "synthetic-preview",
            "total_parts": 1,
            "parts": [{
                "MPN": mpn,
                "Manufacturer": manufacturer,
                "Stock": stock,
                "Unit Price": price,
                "Lifecycle": "Active",
            }],
        }
        get_store().upsert_analysis_report(report, workspace_id=self.workspace_id)
        return report["id"]

    def test_live_refresh_reports_progress_and_bounds_parallel_lookups(self):
        import threading
        import time

        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        report = {
            "id": "parallel-monitor-test",
            "parts": [{"MPN": f"TEST{i:02d}"} for i in range(12)] + [{"MPN": "TEST00"}],
        }
        get_store().upsert_analysis_report(report, workspace_id=self.workspace_id)
        lock = threading.Lock()
        active = 0
        peak = 0
        progress = []

        def lookup(_mpn):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return {}

        result = monitoring_scheduler.run_live_analysis_refresh(
            self.workspace_id, report["id"], supplier_lookup=lookup,
            on_progress=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(result["supplier_calls"], 12)
        self.assertGreater(peak, 1)
        self.assertLessEqual(peak, 12)
        self.assertEqual(progress, [(i, 12) for i in range(13)])
        self.assertEqual(len(result["failed_parts"]), 12)

    def test_live_refresh_job_is_workspace_scoped(self):
        from apps.api import bom_analysis_jobs

        analysis_id = self._analysis()
        with patch.object(monitoring_scheduler, "run_live_analysis_refresh", return_value={
            "ok": True, "supplier_calls": 1, "updated_parts": 0, "alerts": [],
        }):
            response = self.client.post(
                "/tools/monitoring/live-refresh-jobs", headers=self.headers,
                json={"analysis_id": analysis_id},
            )
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["job_id"]
        status = self.client.get("/tools/monitoring/live-refresh-jobs/" + job_id, headers=self.headers)
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(status.json()["status"], "succeeded")
        self.assertIsNone(bom_analysis_jobs.get_job(job_id, "another-workspace"))
        self.assertEqual(self.client.get("/tools/monitoring/live-refresh-jobs/" + job_id).status_code, 401)

    def test_member_preferences_bind_email_to_verified_auth_context(self):
        result = self.client.put(
            "/tools/monitoring/preferences",
            headers=self.headers,
            json={"email_alerts": True, "supplier_checks": True, "email": "attacker@example.com"},
        )
        self.assertEqual(result.status_code, 200, result.text)
        prefs = result.json()["preferences"]
        self.assertEqual(prefs["email"], SMOKE_EMAIL.lower())
        self.assertTrue(prefs["email_alerts"])
        self.assertTrue(prefs["supplier_checks"])
        rows = monitoring_store.list_user_preferences(self.workspace_id, email_alerts=True)
        self.assertEqual(rows[0]["email"], SMOKE_EMAIL.lower())
        self.assertEqual(rows[0]["user_id"], self.user_id)

    def test_live_refresh_persists_only_exact_identity_and_detects_changes(self):
        analysis_id = self._analysis()
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        fresh = {
            "supplier_data_verified": True,
            "manufacturer_part_number": "ABC123",
            "source": "Mock Distributor",
            "stock_total": 20,
            "unit_price": 2.0,
            "lifecycle_status": "NRND",
            "product_detail_url": "https://supplier.example/ABC123",
        }
        result = monitoring_scheduler.run_live_analysis_refresh(
            self.workspace_id,
            analysis_id,
            supplier_lookup=lambda _mpn: fresh,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated_parts"], 1)
        self.assertEqual(result["alert_count"], 3)
        snapshot = monitoring_store.get_live_snapshot(self.workspace_id, analysis_id, "ABC123")
        self.assertEqual(snapshot["manufacturer_part_number"], "ABC123")
        self.assertEqual(snapshot["stock"], 20)
        self.assertEqual(snapshot["evidence_source"], "live-authorized-supplier")
        self.assertTrue(snapshot["retrieved_at"])

    def test_wrong_identity_or_supplier_failure_never_replaces_snapshot(self):
        analysis_id = self._analysis()
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        result = monitoring_scheduler.run_live_analysis_refresh(
            self.workspace_id,
            analysis_id,
            supplier_lookup=lambda _mpn: {
                "supplier_data_verified": True,
                "manufacturer_part_number": "ABC124",
                "stock_total": 0,
            },
        )
        self.assertEqual(result["updated_parts"], 0)
        self.assertEqual(result["failed_parts"][0]["status"], "exact_supplier_match_unavailable")
        self.assertIsNone(monitoring_store.get_live_snapshot(self.workspace_id, analysis_id, "ABC123"))

    def test_refresh_passes_bom_manufacturer_and_rejects_supplier_maker_mismatch(self):
        analysis_id = self._analysis(manufacturer="Texas Instruments")
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        calls = []
        result = monitoring_scheduler.run_live_analysis_refresh(
            self.workspace_id,
            analysis_id,
            supplier_lookup=lambda mpn, manufacturer="": calls.append((mpn, manufacturer)) or {
                "supplier_data_verified": True,
                "manufacturer_part_number": mpn,
                "manufacturer": "onsemi",
                "stock_total": 25,
                "source": "Synthetic Distributor",
            },
        )
        self.assertEqual(calls, [("ABC123", "Texas Instruments")])
        self.assertEqual(result["updated_parts"], 0)
        self.assertEqual(result["failed_parts"][0]["status"], "manufacturer_identity_mismatch")
        self.assertIsNone(monitoring_store.get_live_snapshot(self.workspace_id, analysis_id, "ABC123"))

    def test_live_dry_run_never_calls_supplier_or_persists(self):
        analysis_id = self._analysis()
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        calls = []
        result = monitoring_scheduler.run_live_analysis_refresh(
            self.workspace_id,
            analysis_id,
            supplier_lookup=lambda mpn: calls.append(mpn) or {},
            dry_run=True,
        )
        self.assertEqual(result["status"], "dry_run")
        self.assertEqual(result["candidate_parts"], 1)
        self.assertEqual(calls, [])
        self.assertIsNone(monitoring_store.get_live_snapshot(self.workspace_id, analysis_id, "ABC123"))
        self.assertEqual(monitoring_store.list_refresh_history(self.workspace_id), [])

    def test_scheduled_run_requires_cron_auth_and_dry_run_has_no_side_effects(self):
        analysis_id = self._analysis()
        self.client.put(
            "/tools/monitoring/preferences",
            headers=self.headers,
            json={"supplier_checks": True},
        )
        os.environ["CADIVOR_MONITORING_CRON_TOKEN"] = "local-cron-secret"
        denied = self.client.post("/tools/monitoring/scheduled-run", json={"dry_run": True})
        self.assertEqual(denied.status_code, 401)
        dry = self.client.post(
            "/tools/monitoring/scheduled-run",
            headers={"x-cadivor-cron-token": "local-cron-secret"},
            json={"dry_run": True},
        )
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertEqual(dry.json()["status"], "dry_run")
        self.assertEqual(dry.json()["analysis_count"], 1)
        self.assertEqual(dry.json()["supplier_calls"], 0)
        self.assertTrue(dry.json()["persisted"] is False)
        self.assertIsNone(monitoring_store.get_live_snapshot(self.workspace_id, analysis_id, "ABC123"))
        self.assertEqual(monitoring_store.list_refresh_history(self.workspace_id), [])

    def test_scheduled_run_is_accepted_and_status_reports_completion(self):
        os.environ["CADIVOR_MONITORING_CRON_TOKEN"] = "local-cron-secret"
        result = {
            "ok": True,
            "status": "complete",
            "analysis_count": 1,
            "supplier_calls": 1,
            "updated_parts": 1,
            "alert_count": 0,
            "email_sent": 0,
            "failures": [],
        }
        with patch.object(monitoring_scheduler, "run_scheduled_cycle", return_value=result) as cycle:
            response = self.client.post(
                "/tools/monitoring/scheduled-run",
                headers={"x-cadivor-cron-token": "local-cron-secret"},
                json={"run_id": "monitoring-run-test-1"},
            )

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["status"], "accepted")
        cycle.assert_called_once()
        self.assertEqual(cycle.call_args.kwargs["dry_run"], False)
        status = self.client.get(
            "/tools/monitoring/scheduled-run/monitoring-run-test-1",
            headers={"x-cadivor-cron-token": "local-cron-secret"},
        )
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(status.json()["status"], "succeeded")
        self.assertEqual(status.json()["result"], result)

    def test_scheduled_run_idempotency_does_not_start_duplicate_cycles(self):
        os.environ["CADIVOR_MONITORING_CRON_TOKEN"] = "local-cron-secret"
        with patch.object(
            monitoring_scheduler,
            "run_scheduled_cycle",
            return_value={"ok": True, "status": "complete", "failures": []},
        ) as cycle:
            first = self.client.post(
                "/tools/monitoring/scheduled-run",
                headers={"x-cadivor-cron-token": "local-cron-secret"},
                json={"run_id": "monitoring-run-idempotent"},
            )
            second = self.client.post(
                "/tools/monitoring/scheduled-run",
                headers={"x-cadivor-cron-token": "local-cron-secret"},
                json={"run_id": "monitoring-run-idempotent"},
            )
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["status"], "succeeded")
        cycle.assert_called_once()

    def test_scheduled_cycle_reports_component_failure_and_refreshes_heartbeat(self):
        analysis_id = self._analysis()
        monitoring_store.update_user_preferences(
            self.workspace_id,
            self.user_id,
            SMOKE_EMAIL,
            {"supplier_checks": True},
        )
        os.environ["CADIVOR_MONITORING_SCHEDULER_ENABLED"] = "1"
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        progress = []
        with patch.object(monitoring_scheduler, "configured_supplier_count", return_value=1), patch.object(
            monitoring_scheduler,
            "run_live_analysis_refresh",
            return_value={
                "ok": True,
                "supplier_calls": 1,
                "updated_parts": 0,
                "alert_count": 0,
                "failed_parts": [{"part_number": "ABC123", "status": "supplier_unavailable"}],
            },
        ) as refresh:
            result = monitoring_scheduler.run_scheduled_cycle(
                progress_callback=lambda: progress.append("heartbeat")
            )

        self.assertEqual(result["status"], "completed_with_failures")
        self.assertEqual(result["failures"][0]["reason"], "supplier_unavailable")
        self.assertTrue(callable(refresh.call_args.kwargs["progress_callback"]))
        self.assertEqual(progress, ["heartbeat"])

    def test_email_delivery_uses_verified_member_address(self):
        analysis_id = self._analysis()
        self.client.put(
            "/tools/monitoring/preferences",
            headers=self.headers,
            json={"email_alerts": True, "email": "attacker@example.com"},
        )
        os.environ["CADIVOR_MONITORING_EMAIL_ENABLED"] = "1"
        alert = {
            "id": "alert-1", "analysis_id": analysis_id, "part_number": "ABC123",
            "alert_type": "Lifecycle update",
            "alert_message": "Lifecycle changed from conflicting supplier data to active. <script>alert(1)</script>",
        }
        sent = {}
        with patch.object(monitoring_store, "_configured_email_transport", return_value=True), patch(
            "src.email_delivery.send_transactional_email",
            side_effect=lambda **kwargs: sent.update(kwargs),
        ):
            result = monitoring_store.deliver_alert_email(
                self.workspace_id,
                alert,
                user_id=self.user_id,
                recipient_email=SMOKE_EMAIL,
            )
        self.assertTrue(result["delivered"])
        self.assertEqual(sent["to_email"], SMOKE_EMAIL.lower())
        self.assertEqual(sent["subject"], "Cadivor monitoring alert · ABC123")
        self.assertIn('role="presentation"', sent["html_body"])
        self.assertIn("ABC123", sent["html_body"])
        self.assertIn("WHAT CHANGED", sent["html_body"])
        self.assertIn(
            "Lifecycle changed from conflicting supplier data to active.",
            sent["html_body"],
        )
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", sent["html_body"])
        self.assertNotIn("<script>", sent["html_body"])
        self.assertIn("Review in Cadivor", sent["html_body"])
        self.assertIn("Manage alert preferences", sent["html_body"])
        self.assertIn(
            "Lifecycle changed from conflicting supplier data to active.",
            sent["text_body"],
        )

    def test_scheduled_alert_email_retries_failure_dedupes_success_and_reopens_after_resolution(self):
        analysis_id = self._analysis()
        monitoring_store.update_user_preferences(
            self.workspace_id,
            self.user_id,
            SMOKE_EMAIL,
            {"supplier_checks": True, "email_alerts": True},
        )
        alert = monitoring_store.persist_alerts(self.workspace_id, [{
            "id": "alert-scheduled-1",
            "analysis_id": analysis_id,
            "part_number": "ABC123",
            "alert_type": "Stock Drop",
            "alert_message": "Stock dropped",
            "evidence_source": "live-authorized-supplier",
            "active": True,
            "status": "active",
        }])[0]
        alert["id"] = "alert-scheduled-1"
        first_response = {
            "ok": True,
            "supplier_calls": 1,
            "updated_parts": 1,
            "alert_count": 1,
            "alerts": [alert],
        }
        later_response = {
            "ok": True,
            "supplier_calls": 1,
            "updated_parts": 1,
            "alert_count": 0,
            "alerts": [],
        }
        deliveries = [
            {"ok": False, "delivered": False},
            {"ok": True, "delivered": True},
            {"ok": True, "delivered": True},
        ]
        os.environ["CADIVOR_MONITORING_SCHEDULER_ENABLED"] = "1"
        os.environ["CADIVOR_MONITORING_LIVE_SUPPLIER_REFRESH_ENABLED"] = "1"
        os.environ["CADIVOR_MONITORING_EMAIL_ENABLED"] = "1"
        with patch.object(monitoring_scheduler, "configured_supplier_count", return_value=1), patch.object(
            monitoring_scheduler, "run_live_analysis_refresh",
            side_effect=[first_response, later_response, later_response, first_response],
        ), patch.object(
            monitoring_store, "deliver_alert_email", side_effect=lambda *args, **kwargs: deliveries.pop(0)
        ) as send:
            failed_attempt = monitoring_scheduler.run_scheduled_cycle()
            first_success = monitoring_scheduler.run_scheduled_cycle()
            duplicate_cycle = monitoring_scheduler.run_scheduled_cycle()
            self.assertEqual(failed_attempt["email_sent"], 0)
            self.assertEqual(first_success["email_sent"], 1)
            self.assertEqual(duplicate_cycle["email_sent"], 0)
            self.assertEqual(send.call_count, 2)

            monitoring_store.reconcile_alerts(
                self.workspace_id,
                analysis_id=analysis_id,
                active_alerts=[],
            )
            after_resolution = monitoring_scheduler.run_scheduled_cycle()

        self.assertEqual(after_resolution["email_sent"], 1)
        self.assertEqual(send.call_count, 3)

    def test_bulk_lookup_does_not_wait_on_provider_retry_backoff(self):
        with patch("integrations.supplier_aggregator.get_best_part_data", return_value={"supplier_data_verified": False}) as lookup:
            result = monitoring_scheduler._supplier_lookup("RC0603FR-0710KL", manufacturer="YAGEO")
        lookup.assert_called_once_with("RC0603FR-0710KL", manufacturer="YAGEO", supplier_retry_limit=0)
        self.assertFalse(result["supplier_data_verified"])

    def test_command_center_watch_is_scoped_and_stops_scheduled_checks(self):
        aid = self._analysis()
        self.assertEqual(self.client.get("/tools/monitoring/command-center").status_code, 401)
        initial = self.client.get("/tools/monitoring/command-center", headers=self.headers)
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertTrue(initial.json()["watchlist"][0]["watched"])
        path = f"/tools/monitoring/watch/{aid}"
        result = self.client.put(path, headers=self.headers, json={"watched": False})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(self.client.get("/tools/monitoring/command-center", headers=self.headers).json()["watchlist"][0]["watched"])
        self.assertEqual(self.client.put("/tools/monitoring/watch/unknown", headers=self.headers,
                                         json={"watched": False}).status_code, 404)
        monitoring_store.update_user_preferences(self.workspace_id, self.user_id, SMOKE_EMAIL, {"supplier_checks": True})
        self.assertEqual(monitoring_scheduler.run_scheduled_cycle(dry_run=True)["analysis_count"], 0)
        self.client.put(path, headers=self.headers, json={"watched": True})
        self.assertEqual(monitoring_scheduler.run_scheduled_cycle(dry_run=True)["analysis_count"], 1)

    def test_signal_changes_require_matching_verified_observations(self):
        previous = {"identity_verified": True, "evidence_source": "live-authorized-supplier",
                    "supplier": "DigiKey", "stock": 100, "unit_price": 2, "currency": "USD",
                    "lifecycle_status": "Active"}
        current = {"analysis_id": "a", "part_number": "ABC", "supplier": "DigiKey",
                   "stock": 90, "unit_price": 2.1, "currency": "USD",
                   "lifecycle_status": "NRND", "retrieved_at": "2026-12-18T00:00:00Z"}
        fields = ["stock", "unit_price", "lifecycle_status"]
        changes = monitoring_scheduler.observed_signal_changes(previous, current, fields)
        self.assertEqual(len(changes), 3)
        self.assertEqual(monitoring_scheduler.observed_signal_changes({}, current, fields), [])
        self.assertEqual(monitoring_scheduler.observed_signal_changes(previous, {**current, "supplier": "Mouser"}, fields), [])
        self.assertEqual(monitoring_scheduler.observed_signal_changes(previous, current, []), [])


if __name__ == "__main__":
    unittest.main()


def test_scoped_monitoring_progress_rows():
    from apps.api import bom_analysis_jobs as jobs
    jobs.create_job("monitor-test", "workspace")
    jobs.record_job_row("monitor-test", "other", {"part_number": "PRIVATE", "status": "updated"})
    jobs.record_job_row("monitor-test", "workspace", {"part_number": "ABC", "status": "updated", "stock": 0})
    assert jobs.get_job("monitor-test", "other") is None
    assert jobs.get_job("monitor-test", "workspace")["rows"] == {
        "ABC": {"part_number": "ABC", "status": "updated", "stock": 0,
                "supplier": None, "lifecycle_status": None, "retrieved_at": None}
    }
