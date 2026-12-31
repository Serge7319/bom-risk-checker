import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlparse

from apps.api.procurement_projection import evidence_deadline


class ProcurementDeadlineTests(unittest.TestCase):
    def test_nested_offer_and_future_observation_boundaries(self):
        now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
        report = {
            "parts": [{"supplier_offers": [{"retrieved_at": (now - timedelta(hours=23)).isoformat()}]}],
            "supply_risk_live_evidence": {},
        }
        self.assertEqual(evidence_deadline(report, now=now), now + timedelta(hours=1))
        report["parts"][0]["supplier_offers"] = '[{"retrieved_at":"2026-12-30T12:15:00Z"}]'
        self.assertEqual(evidence_deadline(report, now=now), now + timedelta(minutes=15))
        future = now + timedelta(minutes=5)
        report["supply_risk_live_evidence"] = {"x": {"retrieved_at": future.isoformat()}}
        self.assertEqual(evidence_deadline(report, now=now), future)

    def test_unknown_and_naive_times_do_not_create_trust(self):
        now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
        report = {"parts": [{"retrieved_at": "bad", "stock_retrieved_at": "2026-12-31T12:00:00"}]}
        self.assertEqual(evidence_deadline(report, now=now), datetime(9999, 1, 1, tzinfo=timezone.utc))


@unittest.skipUnless(os.environ.get("CADIVOR_TEST_BENTO_POSTGRES_URL"), "local PostgreSQL not configured")
class ProcurementProjectionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from apps.api.postgres_store import PostgresWorkspaceStore
        url = os.environ["CADIVOR_TEST_BENTO_POSTGRES_URL"]
        parsed = urlparse(url)
        if parsed.hostname != "127.0.0.1" or parsed.path != "/cadivor_test":
            raise ValueError("A dedicated local test database is required")
        cls.store = PostgresWorkspaceStore(url)

    @classmethod
    def tearDownClass(cls):
        from apps.api.postgres_store import close_workspace_pools
        close_workspace_pools()

    def setUp(self):
        self.wid = "procurement-projection-test"
        self.aid = "procurement-projection-analysis"
        self.store.upsert_analysis_report(
            {"id": self.aid, "filename": "test.csv", "total_parts": 1,
             "parts": [{"MPN": "ABC", "Manufacturer": "Test", "Quantity": 2}]},
            workspace_id=self.wid, project_name="Projection test", bom_name="Test BOM",
        )

    def tearDown(self):
        self.store.delete_analysis(self.aid, workspace_id=self.wid)

    def test_cache_hit_report_invalidation_and_workspace_isolation(self):
        from apps.api.procurement_projection import get_procurement_projection
        with patch("apps.api.migration_tools._build_procurement_payload", side_effect=lambda r: {
            "ok": True, "filename": r["filename"]
        }) as build:
            self.assertEqual(get_procurement_projection(self.store, self.wid, self.aid)["filename"], "test.csv")
            self.assertEqual(get_procurement_projection(self.store, self.wid, self.aid)["filename"], "test.csv")
            self.assertEqual(build.call_count, 1)
            from apps.api.workspace_store import WorkspaceAccessError
            with self.assertRaises(WorkspaceAccessError):
                get_procurement_projection(self.store, "other-workspace", self.aid)
            self.assertFalse(get_procurement_projection(self.store, self.wid, "missing-analysis")["ok"])
            with self.store._connect() as conn:
                conn.execute("""UPDATE migration_reports SET payload=payload || '{"filename":"new.csv"}'::jsonb
                    WHERE workspace_id=%s AND id=%s""", (self.wid, self.aid))
            self.assertEqual(get_procurement_projection(self.store, self.wid, self.aid)["filename"], "new.csv")
            self.assertEqual(build.call_count, 2)

    def test_workspace_response_uses_scoped_postgres_and_reports_round_trips(self):
        from starlette.testclient import TestClient
        from apps.api import main, migration_tools
        with patch.object(main, "_auth_context", return_value=({"workspace_id": self.wid}, None)) as auth, \
             patch.object(main, "get_store", return_value=self.store), \
             patch.object(migration_tools, "get_store", return_value=self.store):
            response = TestClient(main.app).get(
                "/tools/procurement/workspace",
                params={"analysis_id": self.aid, "workspace_id": "another-workspace"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["analysis_id"], self.aid)
        self.assertEqual(response.json()["procurement"]["parts"][0]["mpn"], "ABC")
        self.assertEqual(auth.call_count, 1)
        self.assertIn("sql_01;dur=", response.headers["server-timing"])
        self.assertNotIn("migration_reports", response.headers["server-timing"])

    def test_workspace_reads_persisted_compact_view_and_rebuilds_on_change(self):
        from apps.api.procurement_projection import get_procurement_projection
        full = {"ok": True, "parts": [{"mpn": "ABC", "manufacturer": "Test",
                "quantity": 1, "evidence": {"large": "detail" * 1000}, "supplier_offers": []}]}
        with patch("apps.api.migration_tools._build_procurement_payload", return_value=full) as build:
            first = get_procurement_projection(self.store, self.wid, self.aid, workspace=True)
            self.assertNotIn("evidence", first["parts"][0])
            self.assertIn("default_catalog_plans", first)
            with patch("apps.api.procurement_projection._refresh_age_labels", side_effect=AssertionError("full read")):
                self.assertEqual(get_procurement_projection(self.store, self.wid, self.aid, workspace=True), first)
            self.assertEqual(build.call_count, 1)
            with self.store._connect() as conn:
                conn.execute("""UPDATE migration_reports SET payload=payload || '{"filename":"changed.csv"}'::jsonb
                    WHERE workspace_id=%s AND id=%s""", (self.wid, self.aid))
            get_procurement_projection(self.store, self.wid, self.aid, workspace=True)
            self.assertEqual(build.call_count, 2)

    def test_quote_and_live_evidence_invalidate(self):
        from apps.api.procurement_projection import _source, get_procurement_projection
        with patch("apps.api.migration_tools._build_procurement_payload", return_value={"ok": True}) as build:
            get_procurement_projection(self.store, self.wid, self.aid)
            before = _source(self.store, self.wid, self.aid)["generation"]
            self.store.create_procurement_quote(
                {"analysis_id": self.aid, "requested_mpn": "ABC", "requested_manufacturer": "Test"},
                workspace_id=self.wid,
            )
            self.assertNotEqual(before, _source(self.store, self.wid, self.aid)["generation"])
            get_procurement_projection(self.store, self.wid, self.aid)
            self.store.save_supply_risk_live_evidence(
                self.aid, workspace_id=self.wid, evidence_by_part={"abc::test": {"stock_verified": True}},
            )
            get_procurement_projection(self.store, self.wid, self.aid)
            self.assertEqual(build.call_count, 3)

    def test_old_build_cannot_overwrite_new_generation_and_expiry_rebuilds(self):
        from apps.api.procurement_projection import _cache_key, _save, _source, get_procurement_projection
        generation = _source(self.store, self.wid, self.aid)["generation"]
        with self.store._connect() as conn:
            conn.execute("UPDATE migration_reports SET payload=payload || '{\"filename\":\"changed.csv\"}'::jsonb "
                         "WHERE workspace_id=%s AND id=%s", (self.wid, self.aid))
        self.assertFalse(_save(self.store, self.wid, self.aid, generation, _cache_key(),
                               datetime.now(timezone.utc) + timedelta(hours=1), {"ok": True}))
        with patch("apps.api.migration_tools._build_procurement_payload", return_value={"ok": True}) as build:
            get_procurement_projection(self.store, self.wid, self.aid)
            with self.store._connect() as conn:
                conn.execute("UPDATE migration_procurement_projections SET valid_until=NOW()-INTERVAL '1 second' "
                             "WHERE workspace_id=%s AND analysis_id=%s", (self.wid, self.aid))
            get_procurement_projection(self.store, self.wid, self.aid)
            self.assertEqual(build.call_count, 2)

    def test_concurrent_change_during_build_retries_new_snapshot(self):
        from apps.api.procurement_projection import get_procurement_projection
        calls = []

        def build(report):
            calls.append(report["filename"])
            if len(calls) == 1:
                with self.store._connect() as conn:
                    conn.execute("""UPDATE migration_reports SET payload=payload || '{"filename":"updated.csv"}'::jsonb
                        WHERE workspace_id=%s AND id=%s""", (self.wid, self.aid))
            return {"ok": True, "filename": report["filename"]}

        with patch("apps.api.migration_tools._build_procurement_payload", side_effect=build):
            result = get_procurement_projection(self.store, self.wid, self.aid)
        self.assertEqual(calls, ["test.csv", "updated.csv"])
        self.assertEqual(result["filename"], "updated.csv")

    def test_projection_key_change_rebuilds(self):
        from apps.api.procurement_projection import get_procurement_projection
        with patch("apps.api.migration_tools._build_procurement_payload", return_value={"ok": True}) as build:
            get_procurement_projection(self.store, self.wid, self.aid)
            with patch("apps.api.procurement_projection._cache_key", return_value="new-policy"):
                get_procurement_projection(self.store, self.wid, self.aid)
            self.assertEqual(build.call_count, 2)

    def test_worker_persists_real_payload_and_no_rebuild_on_read(self):
        from apps.api.procurement_projection import rebuild_one, get_procurement_projection
        # Other tests may leave unrelated reports in the shared dedicated DB.
        for _ in range(100):
            if not rebuild_one(self.store):
                break
            with self.store._connect() as conn:
                row = conn.execute("SELECT 1 FROM migration_procurement_projections WHERE workspace_id=%s AND analysis_id=%s",
                                   (self.wid, self.aid)).fetchone()
            if row:
                break
        with patch("apps.api.migration_tools._build_procurement_payload", side_effect=AssertionError("unexpected rebuild")):
            result = get_procurement_projection(self.store, self.wid, self.aid)
        self.assertTrue(result["ok"])
        self.assertEqual(result["parts"][0]["mpn"], "ABC")


if __name__ == "__main__":
    unittest.main()
