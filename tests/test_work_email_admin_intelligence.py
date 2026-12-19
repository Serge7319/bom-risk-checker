import unittest
from types import SimpleNamespace
from unittest.mock import patch

from apps.api import admin_intelligence as intelligence, supabase_auth


class WorkEmailTests(unittest.TestCase):
    def test_validation_uses_auth_policy(self):
        with patch.object(supabase_auth, "_client") as client:
            rpc = client.return_value.rpc.return_value.execute.return_value
            rpc.data = True
            self.assertEqual(supabase_auth.require_work_email(" A@Example.com "), "a@example.com")
            client.return_value.rpc.assert_called_once_with(
                "cadivor_valid_work_email", {"address": "a@example.com"})
            rpc.data = False
            with self.assertRaises(supabase_auth.AuthError) as error:
                supabase_auth.require_work_email("person@gmail.com")
            self.assertEqual(error.exception.status_code, 400)
            self.assertEqual(error.exception.detail, supabase_auth.WORK_EMAIL_MESSAGE)

    def test_policy_unavailable_fails_closed(self):
        with patch.object(supabase_auth, "_client", side_effect=RuntimeError("offline")):
            with self.assertRaises(supabase_auth.AuthNotConfiguredError):
                supabase_auth.require_work_email("person@example.com")

    def test_signup_checks_policy_before_creation(self):
        with patch.object(supabase_auth, "require_work_email",
                          side_effect=supabase_auth.AuthError(supabase_auth.WORK_EMAIL_MESSAGE, 400)):
            with self.assertRaises(supabase_auth.AuthError):
                supabase_auth.validate_signup_fields("person@gmail.com", "long-password", "Workspace")


class AdminIntelligenceTests(unittest.TestCase):
    def test_authorization_fails_closed(self):
        with patch.object(supabase_auth, "_rpc", return_value=False):
            with self.assertRaises(supabase_auth.AuthError) as error:
                intelligence.authorize("token", "profile_history", "user-id")
            self.assertEqual(error.exception.status_code, 403)

    def test_source_uses_signup_evidence(self):
        identity = {"provider": "email", "signup_at": "2026-01-02T00:00:00Z"}
        self.assertEqual(intelligence.acquisition_source(identity, [
            {"created_at": "2026-01-01T00:00:00Z"}]), "Free Audit Unlock")
        self.assertEqual(intelligence.acquisition_source(identity, [
            {"created_at": "2026-01-03T00:00:00Z"}]), "Direct Trial")
        self.assertEqual(intelligence.acquisition_source(
            {**identity, "utm": {"utm_source": "chatgpt.com"}}, []), "chatgpt.com")

    def test_csv_formula_cells_are_neutralized(self):
        for value in ("=1+1", " +SUM(A1)", "@test", "-1"):
            self.assertTrue(intelligence.csv_cell(value).startswith("'"))
        self.assertEqual(intelligence.csv_cell(42), 42)
        self.assertEqual(intelligence.csv_cell("person@example.com"), "person@example.com")

    def test_activity_never_stores_tokens_or_query_strings(self):
        self.assertEqual(intelligence.safe_page("/reports/secret-token"), "/reports/_id")
        self.assertEqual(intelligence.safe_page("/unknown/secret"), "/_other")
        with patch.object(intelligence, "record") as record:
            intelligence.client_event({"user_id": "u"}, {
                "event": "page_duration", "page": "/reports/secret-token",
                "session_id": "a" * 36, "duration_ms": 1200,
            })
            self.assertEqual(record.call_args.kwargs["page"], "/reports/_id")
        with self.assertRaises(ValueError):
            intelligence.client_event({"user_id": "u"}, {
                "event": "page_view", "page": "/reports?token=secret", "session_id": "a" * 36})

    def test_foreign_report_is_not_returned(self):
        with patch.object(intelligence, "_identity", return_value=({}, {"email": "a@example.com"})), \
             patch.object(intelligence, "_workspace_history", return_value={"boms": []}):
            self.assertIsNone(intelligence.inspect_report("a", "bom", "other-report"))


if __name__ == "__main__":
    unittest.main()


def test_verified_token_entitlements_share_inflight_read(monkeypatch):
    import threading
    from apps.api import supabase_auth

    started, release = threading.Event(), threading.Event()
    calls = []

    def read(token):
        calls.append(token)
        started.set()
        assert release.wait(3)
        return {"plan": "Trial"}

    monkeypatch.setattr(supabase_auth, "account_entitlements", read)
    first = supabase_auth._start_entitlements("isolated-test-token")
    try:
        assert started.wait(3)
        second = supabase_auth._start_entitlements("isolated-test-token")
        assert first is second
    finally:
        release.set()
    assert first.result(timeout=3)["plan"] == "Trial"
    assert calls == ["isolated-test-token"]
