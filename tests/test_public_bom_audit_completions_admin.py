"""Focused regressions for admin visibility of completed public BOM audits."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from apps.api import main as api_main
from src import public_bom_stress_test as funnel


REPORT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ADMIN_PATH = "/admin/public-bom-audit-completions"


@pytest.fixture()
def client() -> TestClient:
    return TestClient(api_main.app)


class FakeQuery:
    def __init__(self, table_name, rows, fail=False):
        self.table_name = table_name
        self.rows = rows
        self.fail = fail
        self.selected = None
        self.filters = []
        self.ordering = None
        self.row_limit = None
        self.updated = None

    def select(self, fields):
        self.selected = fields
        return self

    def eq(self, field, value):
        self.filters.append(("eq", field, value))
        return self

    def gte(self, field, value):
        self.filters.append(("gte", field, value))
        return self

    def order(self, field, *, desc=False):
        self.ordering = (field, desc)
        return self

    def limit(self, value):
        self.row_limit = value
        return self

    def update(self, payload):
        self.updated = payload
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("schema is not migrated")
        return SimpleNamespace(data=self.rows)


class FakeServiceClient:
    def __init__(self, rows_by_table, *, failed_tables=()):
        self.rows_by_table = rows_by_table
        self.failed_tables = set(failed_tables)
        self.queries = []

    def table(self, name):
        query = FakeQuery(
            name,
            self.rows_by_table.get(name, []),
            fail=name in self.failed_tables,
        )
        self.queries.append(query)
        return query


def test_admin_list_returns_normalized_completed_contacts_and_bounds_query():
    completed = datetime(2026, 12, 2, 15, 30, tzinfo=timezone.utc)
    service = FakeServiceClient({
        "cadivor_public_bom_leads": [
            {
                "report_id": REPORT_ID,
                "work_email": "Audit.User@Example.com",
                "completed_at": completed,
            },
            {
                "report_id": "missing-email",
                "work_email": "",
                "completed_at": completed,
            },
            {
                "report_id": "invalid-email",
                "work_email": "not-an-email",
                "completed_at": completed,
            },
            {
                "report_id": "not-completed",
                "work_email": "valid@example.com",
                "completed_at": None,
            },
        ],
    })

    with patch.object(funnel, "_service_client", return_value=service):
        records = funnel.list_admin_completed_audits(days=999, limit=900)

    assert records == [{
        "audit_id": REPORT_ID,
        "email": "audit.user@example.com",
        "completed_at": completed.isoformat(),
    }]
    query = service.queries[0]
    assert query.table_name == "cadivor_public_bom_leads"
    assert query.selected == "report_id,work_email,completed_at"
    assert ("eq", "qa_mode", False) in query.filters
    assert any(
        kind == "gte" and field == "completed_at"
        for kind, field, _value in query.filters
    )
    assert query.ordering == ("completed_at", True)
    assert query.row_limit == 500


def test_admin_list_falls_back_to_completed_reports_before_migration():
    service = FakeServiceClient(
        {
            "cadivor_public_bom_stress_tests": [
                {
                    "id": REPORT_ID,
                    "work_email": "Owner@Example.com",
                    "full_enriched_at": "2026-12-02T15:30:00+00:00",
                    "qa_mode": False,
                    "status": "lead_captured",
                },
            ],
        },
        failed_tables={"cadivor_public_bom_leads"},
    )

    with patch.object(funnel, "_service_client", return_value=service):
        records = funnel.list_admin_completed_audits(days=30)

    assert records == [{
        "audit_id": REPORT_ID,
        "email": "owner@example.com",
        "completed_at": "2026-12-02T15:30:00+00:00",
    }]
    assert [query.table_name for query in service.queries] == [
        "cadivor_public_bom_leads",
        "cadivor_public_bom_stress_tests",
    ]
    fallback = service.queries[1]
    assert fallback.selected == "id,work_email,full_enriched_at,qa_mode,status"
    assert ("eq", "qa_mode", False) in fallback.filters
    assert ("eq", "status", "lead_captured") in fallback.filters


def test_completion_marker_is_best_effort_and_stores_minimal_metadata():
    service = FakeServiceClient({"cadivor_public_bom_leads": []})
    completed_at = "2026-12-02T15:30:00+00:00"

    with patch.object(funnel, "_service_client", return_value=service):
        funnel._record_completed_lead(REPORT_ID, completed_at, qa_mode=True)

    query = service.queries[0]
    assert query.updated == {"completed_at": completed_at, "qa_mode": True}
    assert ("eq", "report_id", REPORT_ID) in query.filters

    broken = FakeServiceClient(
        {"cadivor_public_bom_leads": []},
        failed_tables={"cadivor_public_bom_leads"},
    )
    with patch.object(funnel, "_service_client", return_value=broken):
        # Metadata storage may fail while the audit response must still succeed.
        funnel._record_completed_lead(REPORT_ID, completed_at, qa_mode=False)


def test_admin_endpoint_denies_non_admin_before_reading_contacts(client: TestClient):
    with (
        patch.object(
            api_main,
            "_auth_context_async",
            new=AsyncMock(return_value=({"platform_role": "member"}, None)),
        ),
        patch.object(funnel, "list_admin_completed_audits") as list_records,
    ):
        response = client.get(ADMIN_PATH)

    assert response.status_code == 403
    assert response.json()["detail"] == "Platform administrator access is required."
    list_records.assert_not_called()


def test_admin_endpoint_returns_completion_contacts_to_admin(client: TestClient):
    expected = [{
        "audit_id": REPORT_ID,
        "email": "owner@example.com",
        "completed_at": "2026-12-02T15:30:00+00:00",
    }]
    with (
        patch.object(
            api_main,
            "_auth_context_async",
            new=AsyncMock(return_value=({"platform_role": "admin"}, None)),
        ),
        patch.object(
            funnel,
            "list_admin_completed_audits",
            return_value=expected,
        ) as list_records,
    ):
        response = client.get(ADMIN_PATH, params={"days": "999"})

    assert response.status_code == 200
    assert response.json() == {"ok": True, "days": 180, "records": expected}
    list_records.assert_called_once_with(180)
