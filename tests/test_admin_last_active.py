import unittest
from unittest.mock import patch

from apps.api import admin_intelligence as intelligence


class LastActiveTests(unittest.TestCase):
    def test_sign_in_fallback_and_activity_precedence(self):
        identity = {"email": "engineer@acme.example", "last_sign_in_at": "2026-12-01T12:00:00Z", "utm": {}}
        data = {"boms": [], "decisions": [], "events": [], "credits": 0}
        with patch.object(intelligence, "_identity", return_value=({"plan": "Trial"}, identity)), \
             patch.object(intelligence, "_free_history", return_value=[]), \
             patch.object(intelligence, "_workspace_history", return_value=data):
            self.assertEqual(intelligence.history("user")["overview"]["last_active_at"], identity["last_sign_in_at"])
            data["events"].append({"created_at": "2026-12-02T12:00:00Z", "event_type": "page_view"})
            self.assertEqual(intelligence.history("user")["overview"]["last_active_at"], "2026-12-02T12:00:00Z")
            identity["last_sign_in_at"] = "2026-12-03T12:00:00Z"
            self.assertEqual(intelligence.history("user")["overview"]["last_active_at"], identity["last_sign_in_at"])


if __name__ == "__main__":
    unittest.main()
