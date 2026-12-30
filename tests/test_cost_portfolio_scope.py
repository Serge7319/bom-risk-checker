"""Regression tests for scoped cost portfolio reads. No external services are used."""
import unittest
from unittest.mock import patch, MagicMock

from apps.api.migration_tools import _cost_portfolio_summaries
from apps.api import synthetic_analyze


class CostPortfolioScopeTests(unittest.TestCase):
    def test_latest_per_bom_and_selected_older_revision(self):
        rows = [
            {"id": "a1", "bom_id": "a", "created_at": "2026-01-01"},
            {"id": "b1", "bom_id": "b", "created_at": "2026-02-01"},
            {"id": "a2", "bom_id": "a", "created_at": "2026-03-01"},
            {"id": "orphan", "created_at": "2026-01-02"},
        ]
        self.assertEqual([r["id"] for r in _cost_portfolio_summaries(rows, "a1")],
                         ["a2", "b1", "orphan", "a1"])
        self.assertEqual([r["id"] for r in _cost_portfolio_summaries(rows, "a2")],
                         ["a2", "b1", "orphan"])

    def test_summary_scope_passed_to_postgres(self):
        store = MagicMock()
        store.backend = "postgres"
        store.analyses_and_parts.return_value = ([{"id": "a"}], [])
        rows = [{"id": "a"}]
        with patch.object(synthetic_analyze, "get_store", return_value=store), \
             patch.object(synthetic_analyze, "assess_saved_report", return_value={}):
            synthetic_analyze.analyses_and_parts(workspace_id="w", summary_rows=rows)
        store.analyses_and_parts.assert_called_once_with(workspace_id="w", analysis_id=None, summary_rows=rows)


if __name__ == "__main__":
    unittest.main()
