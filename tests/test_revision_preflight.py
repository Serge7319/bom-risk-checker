import unittest
from types import SimpleNamespace

from apps.api.revision_preflight import (
    conflict_detail,
    is_revision_unique_violation,
    next_revision,
    revision_check,
)


class FakeStore:
    def __init__(self, rows):
        self.rows = rows

    def list_reports(self, *, workspace_id):
        return [row for row in self.rows if row["workspace_id"] == workspace_id]


class RevisionPreflightTests(unittest.TestCase):
    def test_next_labels(self):
        for current, used, expected in [
            ("A", ["A"], "B"),
            ("rev D", ["rev D"], "rev E"),
            ("rev D", ["rev D", "rev E"], "rev D.1"),
            ("D", ["D", "E", "D.1"], "D.2"),
            ("rev D.1", ["rev D.1", "rev D.2"], "rev D.3"),
            ("12", ["12", "13"], "12.1"),
            ("Z", ["Z"], "Z.1"),
            ("Prototype", ["Prototype"], "Prototype.1"),
            ("", [], "A"),
        ]:
            with self.subTest(current=current, used=used):
                self.assertEqual(next_revision(current, used), expected)

    def test_long_labels_stay_within_input_limit(self):
        label = "x" * 80
        candidate = next_revision(label, [label])
        self.assertEqual(len(candidate), 80)
        self.assertNotEqual(next_revision(label, [label, candidate]), candidate)

    def test_scopes_by_workspace_project_and_bom(self):
        store = FakeStore([
            {"workspace_id": "w", "project_label": "P", "bom_name": "B", "revision": "rev D"},
            {"workspace_id": "w", "project_name": "P — B", "revision": "rev E"},
            {"workspace_id": "w", "project_label": "Other", "bom_name": "B", "revision": "rev D.1"},
            {"workspace_id": "other", "project_label": "P", "bom_name": "B", "revision": "rev D.1"},
        ])
        result = revision_check(store, "w", "P", "B", "rev D")
        self.assertFalse(result["available"])
        self.assertEqual(result["suggested_revision"], "rev D.1")
        self.assertTrue(revision_check(store, "w", "P", "B", "rev D.1")["available"])
        self.assertFalse(revision_check(store, "w", "P", "B", "REV D")["available"])

    def test_friendly_message_and_constraint_detection(self):
        self.assertEqual(conflict_detail("rev D", "rev E"),
                         "Revision 'rev D' already exists for this BOM. Please use 'rev E' or enter a unique name.")
        exc = RuntimeError("database error")
        exc.diag = SimpleNamespace(constraint_name="bom_analyses_project_name_bom_name_revision_label_key")
        wrapper = RuntimeError("wrapped")
        wrapper.__cause__ = exc
        self.assertTrue(is_revision_unique_violation(wrapper))
        self.assertFalse(is_revision_unique_violation(ValueError("unrelated")))


if __name__ == "__main__":
    unittest.main()
