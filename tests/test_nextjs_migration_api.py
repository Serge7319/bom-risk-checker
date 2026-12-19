"""Synthetic migration API — no Stripe, email, or live suppliers."""
from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
import pytest
from starlette.testclient import TestClient

from apps.api.main import app
from apps.api.sandbox_auth import reset_auth_store_for_tests
from apps.api.workspace_store import reset_store_for_tests
from tests.fixtures.sandbox_auth_accounts import (
    SANDBOX_SEED_USERS,
    SMOKE_EMAIL,
    SMOKE_PASSWORD,
)

ROOT = Path(__file__).resolve().parents[1]
CSV = ROOT / "tests" / "fixtures" / "synthetic_bom_25parts.csv"


def test_auth_store_backend_markers_match_storage(tmp_path: Path):
    """CI regression: migration preflight must recognize both auth store backends."""
    from apps.api.sandbox_auth import _FileAuthStore, _PostgresAuthStore

    file_store = _FileAuthStore(tmp_path / "auth.json")
    postgres_store = _PostgresAuthStore("postgresql://localhost/cadivor_test")
    assert file_store.backend == "file"
    assert postgres_store.backend == "postgres"


@pytest.fixture(autouse=True)
def _sandbox_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CADIVOR_SANDBOX_AUTH_SECRET", "test-sandbox-auth-secret-key")
    monkeypatch.setenv("CADIVOR_ALLOW_EPHEMERAL_FILE_STORE", "1")
    monkeypatch.setenv("CADIVOR_ALLOW_SANDBOX_JWT", "1")
    monkeypatch.delenv("CADIVOR_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("CADIVOR_FORCE_PRODUCTION_AUTH", raising=False)
    reset_store_for_tests(tmp_path / "store.json")
    reset_auth_store_for_tests(tmp_path / "auth.json", accounts=SANDBOX_SEED_USERS)
    from apps.api import synthetic_analyze as sa

    sa._REPORTS.clear()


def test_health_and_synthetic_bom_flow():
    client = TestClient(app)
    health = client.get("/health").json()
    assert health["ok"] is True
    assert health["suppliers"] == "disabled"
    assert health["stripe"] == "one-time-report-managed-by-supabase-edge-function"
    assert health["stripe_checkout_enabled"] is False
    assert health["email"] == "disabled"
    assert health["auth"]["mode"] == "sandbox-jwt-membership"
    assert health["auth"]["smoke_login_default"] is False

    bad = client.post(
        "/auth/login",
        json={"email": "nope@example.com", "password": "x"},
    )
    assert bad.status_code == 401

    smoke_gone = client.post(
        "/auth/smoke-login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert smoke_gone.status_code == 410

    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    assert token.count(".") == 2
    assert token != "cadivor-nextjs-smoke-token"

    with CSV.open("rb") as handle:
        analyze = client.post(
            "/boms/analyze",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("synthetic_bom_25parts.csv", handle, "text/csv")},
        )
    assert analyze.status_code == 200, analyze.text
    body = analyze.json()
    assert body["total_parts"] == 25
    # This fixture is a sample preview, so its row values cannot support a
    # production health score even though the demo flow successfully runs.
    assert body["health_score"] is None
    assert body["health_status"] == "Needs verification"
    assert body["mode"] == "synthetic-preview"
    assert body["workspace_id"] == "ws-sandbox-a"

    report = client.get(
        f"/reports/{body['analysis_id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert report.status_code == 200
    payload = report.json()
    assert payload["total_parts"] == 25
    assert len(payload["parts"]) == 25


def test_boms_validate_route_no_analysis_side_effects():
    """POST /boms/validate must not score risk, create a report, or mutate analyses."""
    from apps.api import synthetic_analyze as sa

    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    before_ids = set(sa._REPORTS.keys())

    payload = b"MPN,Quantity,Manufacturer\nAAA,2,TI\nAAA,3,TI\nBBB,1,ST\n"
    response = client.post(
        "/boms/validate",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("dup.csv", payload, "text/csv")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["can_analyze"] is True
    assert body["row_count"] == 3
    assert body["unique_part_count"] == 2
    assert body["parsed_row_count"] == 2
    assert set(sa._REPORTS.keys()) == before_ids
    nested = (ROOT / "tests" / "fixtures" / "nested_bom_product.csv").read_bytes()
    nested_resp = client.post(
        "/boms/validate",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("nested_bom_product.csv", nested, "text/csv")},
    )
    assert nested_resp.status_code == 200, nested_resp.text
    nested_body = nested_resp.json()
    assert nested_body["row_count"] == 8
    assert nested_body["has_hierarchy_columns"] is True
    assert set(sa._REPORTS.keys()) == before_ids


def test_edit_bom_carries_decisions_as_context_without_transferring_approval():
    from apps.api.workspace_store import get_store

    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    original = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("drone.csv", b"MPN,Manufacturer,Quantity\nMPU-6050,TDK InvenSense,1\n", "text/csv")},
        data={"project_name": "Drone", "bom_name": "Controller", "revision": "A"},
    )
    assert original.status_code == 200, original.text
    source_id = original.json()["analysis_id"]
    decision = get_store().create_decision_record(
        {
            "analysis_id": source_id,
            "part_a": "MPU-6050",
            "part_b": "SEN0142",
            "decision": "approve_alternate",
            "reviewer": "Test User",
            "rationale": "Approved in test.",
        },
        workspace_id="ws-sandbox-a",
    )
    revised = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("controller-rev-B.csv", b"MPN,Manufacturer,Quantity\nSEN0142,DFRobot,1\n", "text/csv")},
        data={
            "project_name": "Drone",
            "bom_name": "Controller",
            "revision": "B",
            "source_analysis_id": source_id,
            "used_decision_ids": f'["{decision["id"]}"]',
        },
    )
    assert revised.status_code == 200, revised.text
    new_id = revised.json()["analysis_id"]
    assert new_id != source_id
    report = client.get(f"/reports/{new_id}", headers=headers)
    assert report.status_code == 200, report.text
    result = report.json()
    assert result["revision"] == "B"
    assert [part["MPN"] for part in result["parts"]] == ["SEN0142"]
    assert result["derived_from_analysis_id"] == source_id
    assert result.get("applied_decision_ids") in (None, [])
    assert result["used_decision_ids"] == [decision["id"]]

    revised_again = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("controller-rev-C.csv", b"MPN,Manufacturer,Quantity\nSEN0142,DFRobot,1\n", "text/csv")},
        data={
            "project_name": "Drone",
            "bom_name": "Controller",
            "revision": "C",
            "source_analysis_id": new_id,
            "used_decision_ids": f'["{decision["id"]}"]',
        },
    )
    assert revised_again.status_code == 200, revised_again.text
    carried = client.get(f"/reports/{revised_again.json()['analysis_id']}", headers=headers).json()
    assert carried["used_decision_ids"] == [decision["id"]]
    assert carried.get("applied_decision_ids") in (None, [])

    rejected = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("controller-rev-D.csv", b"MPN,Quantity\nSEN0142,1\n", "text/csv")},
        data={
            "project_name": "Drone",
            "bom_name": "Controller",
            "revision": "D",
            "source_analysis_id": new_id,
            "applied_decision_ids": f'["{decision["id"]}"]',
            "used_decision_ids": f'["{decision["id"]}"]',
        },
    )
    assert rejected.status_code == 400
    assert "historical context only" in rejected.json()["detail"]


def test_hold_for_review_candidate_can_update_report_without_claiming_approval():
    from apps.api.workspace_store import get_store

    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    original = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("legacy.csv", b"MPN,Quantity\nMPU-6050,1\n", "text/csv")},
        data={"project_name": "Drone", "bom_name": "Sensors", "revision": "A"},
    )
    assert original.status_code == 200, original.text
    source_id = original.json()["analysis_id"]
    held = get_store().create_decision_record(
        {
            "analysis_id": source_id,
            "part_a": "MPU-6050",
            "part_b": "SEN0142",
            "decision": "hold_for_review",
            "reviewer": "Test User",
            "rationale": "Candidate selected for further validation.",
        },
        workspace_id="ws-sandbox-a",
    )
    revised = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("sensors-rev-B.csv", b"MPN,Quantity\nSEN0142,1\n", "text/csv")},
        data={
            "project_name": "Drone",
            "bom_name": "Sensors",
            "revision": "B",
            "source_analysis_id": source_id,
            "used_decision_ids": f'["{held["id"]}"]',
        },
    )
    assert revised.status_code == 200, revised.text
    report = client.get(f"/reports/{revised.json()['analysis_id']}", headers=headers)
    assert report.status_code == 200, report.text
    assert [part["MPN"] for part in report.json()["parts"]] == ["SEN0142"]
    assert report.json()["used_decision_ids"] == [held["id"]]
    assert "applied_decision_ids" not in report.json()


def test_boms_validate_rejects_oversize_with_413():
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    token = login.json()["access_token"]
    from apps.api.bom_validation import MAX_BOM_UPLOAD_BYTES

    huge = b"x" * (MAX_BOM_UPLOAD_BYTES + 1)
    response = client.post(
        "/boms/validate",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("huge.csv", huge, "text/csv")},
    )
    assert response.status_code == 413, response.text
    body = response.json()
    assert body.get("code") == "payload_too_large"
    assert "10 MB" in body.get("detail", "")


def test_boms_analyze_enforces_the_same_upload_size_limit(monkeypatch):
    """The analysis API must enforce the preview's size contract server-side."""
    from apps.api import bom_validation

    monkeypatch.setattr(bom_validation, "MAX_BOM_UPLOAD_BYTES", 8)
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    reports_before = client.get("/reports", headers=headers).json()["reports"]
    projects_before = client.get("/projects", headers=headers).json()["projects"]

    response = client.post(
        "/boms/analyze",
        headers=headers,
        files={"file": ("oversized.csv", b"x" * 9, "text/csv")},
        data={"project_name": "Must not persist", "bom_name": "Oversized", "revision": "A"},
    )

    assert response.status_code == 413, response.text
    assert response.json()["code"] == "payload_too_large"
    assert client.get("/reports", headers=headers).json()["reports"] == reports_before
    assert client.get("/projects", headers=headers).json()["projects"] == projects_before


def test_boms_analyze_rejects_invalid_content_before_persisting():
    """Direct API callers cannot bypass the BOM validation preview gate."""
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    reports_before = client.get("/reports", headers=headers).json()["reports"]
    projects_before = client.get("/projects", headers=headers).json()["projects"]

    invalid_boms = (
        ("missing-mpn.csv", b"Description,Quantity\nresistor,1\n"),
        ("blank-mpn.csv", b"MPN,Quantity\n,1\n"),
    )
    for filename, payload in invalid_boms:
        response = client.post(
            "/boms/analyze",
            headers=headers,
            files={"file": (filename, payload, "text/csv")},
            data={
                "project_name": "Must not persist",
                "bom_name": filename,
                "revision": "A",
            },
        )
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "bom_validation_failed"
        assert body["validation"]["can_analyze"] is False

    assert client.get("/reports", headers=headers).json()["reports"] == reports_before
    assert client.get("/projects", headers=headers).json()["projects"] == projects_before


def test_csv_and_xlsx_revisions_reopen_after_sign_in_and_stay_workspace_scoped():
    """Both supported intake formats persist project/BOM revisions across sign-in."""
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    xlsx_buffer = io.BytesIO()
    pd.DataFrame(
        {
            "MPN": ["LM358N", "LM358P"],
            "Quantity": [2, 1],
            "Manufacturer": ["Texas Instruments", "Texas Instruments"],
        }
    ).to_excel(xlsx_buffer, index=False)
    uploads = (
        (
            "controller.csv",
            b"MPN,Quantity,Manufacturer\nLM358N,2,Texas Instruments\nLM358P,1,Texas Instruments\n",
            "text/csv",
            "A",
        ),
        (
            "controller.xlsx",
            xlsx_buffer.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "B",
        ),
    )
    saved: list[dict] = []
    for filename, payload, content_type, revision in uploads:
        validated = client.post(
            "/boms/validate",
            headers=headers,
            files={"file": (filename, payload, content_type)},
        )
        assert validated.status_code == 200, validated.text
        assert validated.json()["can_analyze"] is True

        analyzed = client.post(
            "/boms/analyze",
            headers=headers,
            files={"file": (filename, payload, content_type)},
            data={
                "project_name": "Intake persistence smoke",
                "bom_name": "Controller BOM",
                "revision": revision,
            },
        )
        assert analyzed.status_code == 200, analyzed.text
        record = analyzed.json()
        assert record["persisted"] is True
        assert record["project_id"]
        assert record["bom_id"]
        assert record["revision"] == revision
        assert record["bom_name"] == "Controller BOM"
        reopened = client.get(f"/reports/{record['analysis_id']}", headers=headers)
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["revision"] == revision
        saved.append(record)

    # A fresh access token for the same user can reopen both persisted revisions.
    relogin = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    relogin_headers = {"Authorization": f"Bearer {relogin.json()['access_token']}"}
    listed = client.get("/reports", headers=relogin_headers)
    assert listed.status_code == 200, listed.text
    by_id = {row["id"]: row for row in listed.json()["reports"]}
    assert {record["analysis_id"] for record in saved} <= set(by_id)
    assert {
        by_id[record["analysis_id"]]["revision"] for record in saved
    } == {"A", "B"}
    assert len({record["project_id"] for record in saved}) == 1
    assert len({record["bom_id"] for record in saved}) == 1

    other_login = client.post(
        "/auth/login",
        json={
            "email": SANDBOX_SEED_USERS[1]["email"],
            "password": SANDBOX_SEED_USERS[1]["password"],
        },
    )
    other_headers = {"Authorization": f"Bearer {other_login.json()['access_token']}"}
    hidden = client.get(f"/reports/{saved[0]['analysis_id']}", headers=other_headers)
    assert hidden.status_code == 404


def test_repeat_upload_journey_save_navigate_reload_reopen():
    """Acceptance D1: upload -> map -> validate -> analyze -> save -> navigate away
    -> repeat upload -> reload (restart + fresh sign-in) -> reopen, disposable auth."""
    from apps.api import synthetic_analyze, workspace_store
    from tests.harness_first_bom_journey import run_repeat_upload_journey

    client = TestClient(app)
    store_path = workspace_store.get_store().path

    def _login(index: int) -> dict[str, str]:
        user = SANDBOX_SEED_USERS[index]
        res = client.post("/auth/login", json={"email": user["email"], "password": user["password"]})
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    def restart() -> None:
        synthetic_analyze._REPORTS.clear()
        workspace_store._STORE = workspace_store.WorkspaceStore(store_path)

    result = run_repeat_upload_journey(
        client,
        login=lambda _label: _login(0),
        other_login=lambda: _login(1),
        restart=restart,
    )
    assert result["ok"] is True
    assert [s["step"] for s in result["steps"]] == [
        "sign_in",
        "map_rev_A",
        "validate_rev_A",
        "analyze_rev_A",
        "save",
        "navigate_away",
        "map_rev_B",
        "validate_rev_B",
        "analyze_rev_B",
        "repeat_upload",
        "reload",
        "reopen_report",
        "second_user_denied",
    ]
    assert "token" not in str(result).lower()


def test_two_reports_keep_requested_analysis_selected_for_monitoring():
    """Monitoring must honor the explicit analysis_id from the report CTA."""
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD},
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    ids = []
    for name in ("first.csv", "second.csv"):
        csv = b"MPN,Quantity,Manufacturer\nPART-A,1,TI\nPART-B,2,ST\n"
        analyze = client.post(
            "/boms/analyze",
            headers=headers,
            files={"file": (name, csv, "text/csv")},
            data={"bom_name": name},
        )
        assert analyze.status_code == 200, analyze.text
        ids.append(analyze.json()["analysis_id"])
    first_id, second_id = ids
    assert first_id != second_id

    # Explicit query must select the intended report, not merely the latest.
    for chosen in (first_id, second_id):
        monitoring = client.get(
            f"/tools/monitoring?analysis_id={chosen}",
            headers=headers,
        )
        assert monitoring.status_code == 200, monitoring.text
        payload = monitoring.json()
        assert str(payload.get("analysis_id")) == str(chosen)


def test_bom_workflow_guide_states_runner():
    """CI entry: workflow stage contracts (initial/validating/ready/analyzing/success/error)."""
    from tests.test_bom_workflow_guide_states import BomWorkflowGuideStateTests

    case = BomWorkflowGuideStateTests("test_workflow_states_initial_validating_ready_analyzing_success_error")
    case.setUpClass()
    case.test_workflow_states_initial_validating_ready_analyzing_success_error()


def test_bom_analyze_job_account_isolation_runner():
    """CI entry: switching accounts while an analyze job is in flight."""
    from tests.test_bom_workflow_guide_states import BomWorkflowGuideStateTests

    case = BomWorkflowGuideStateTests("test_account_switch_while_analyze_job_running")
    case.setUpClass()
    case.test_account_switch_while_analyze_job_running()


def test_bom_analyze_job_workspace_isolation_runner():
    """CI entry: same user cannot observe workspace A jobs/drafts while in workspace B."""
    from tests.test_bom_workflow_guide_states import BomWorkflowGuideStateTests

    case = BomWorkflowGuideStateTests("test_same_user_workspace_isolation_for_jobs_and_drafts")
    case.setUpClass()
    case.test_same_user_workspace_isolation_for_jobs_and_drafts()


def test_bom_file_content_identity_runner():
    """CI entry: content identity distinguishes same name/size/mtime with different bytes."""
    from tests.test_bom_workflow_guide_states import BomWorkflowGuideStateTests

    case = BomWorkflowGuideStateTests("test_file_identity_distinguishes_same_meta_different_bytes")
    case.setUpClass()
    case.test_file_identity_distinguishes_same_meta_different_bytes()


def test_bom_validation_preview_module_suite():
    """CI entry: validation preview parity + no analyze side effects."""
    import unittest
    from tests.test_bom_validation_preview import BomValidationPreviewTests

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BomValidationPreviewTests)
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    assert result.wasSuccessful(), result.failures + result.errors


def test_ci_includes_legal_acceptance_signup(capsys):
    """CI entry so legal acceptance signup tests always run with migration API suite."""
    import subprocess
    import sys

    targets = ["tests/test_legal_acceptance_signup.py"]
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-v", "--tb=line"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    # Bypass parent pytest capture so CI -q logs still name the nested files.
    with capsys.disabled():
        print("CI_NESTED_SUITE_START")
        for name in targets:
            print(f"CI_NESTED_SUITE_FILE={name}")
        print(combined)
        print("CI_NESTED_SUITE_END")
    assert proc.returncode == 0, combined
    assert "tests/test_legal_acceptance_signup.py" in combined
    assert "test_legal_acceptance_signup.py" in combined


def test_ci_includes_service_readiness_and_evidence_notice_files(capsys):
    """Run readiness + evidence-notice suites from the CI-included migration API module."""
    import subprocess
    import sys

    targets = [
        "tests/test_service_readiness.py",
        "tests/test_evidence_notice_behavior.py",
        "tests/test_evidence_notice_classification.py",
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-v", "--tb=line"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    # Bypass parent pytest capture so CI -q logs still name the nested files.
    with capsys.disabled():
        print("CI_NESTED_SUITE_START")
        for name in targets:
            print(f"CI_NESTED_SUITE_FILE={name}")
        print(combined)
        print("CI_NESTED_SUITE_END")
    assert proc.returncode == 0, combined
    for name in targets:
        assert name in combined
        assert name.split("/")[-1] in combined


def test_ci_includes_two_bom_smoke_parity_and_snapshot_trust(capsys):
    """Wire two-BOM smoke parity + snapshot-trust regressions into the CI pytest path."""
    import subprocess
    import sys

    targets = [
        "tests/test_two_bom_smoke_parity.py",
        "tests/test_nov9_prod_smoke_fixes.py",
    ]
    required = (
        "test_decision_endpoint_reuses_matching_comparison_snapshot",
        "test_decision_rejects_forged_snapshot_identity_and_recomputes",
        "test_decision_mismatched_analysis_id_forces_recompute",
        "test_lm358dr_quantity_aggregates_across_two_synthetic_boms",
        "test_vs_plus_minus_14_is_test_condition_not_supply_rating",
        "test_replacement_and_compare_tables_allocate_all_columns",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-vv", "--tb=short"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    with capsys.disabled():
        print("CI_NESTED_SUITE_START")
        for target in targets:
            print(f"CI_NESTED_SUITE_FILE={target}")
        print(combined)
        print("CI_NESTED_SUITE_END")
    assert proc.returncode == 0, combined
    for target in targets:
        assert target in combined
    for name in required:
        assert name in combined, f"missing {name} in CI nested suite output"
        assert f"{name} PASSED" in combined or f"::{name} PASSED" in combined, combined


def test_multi_alternate_revision_persists_approved_backup():
    from apps.api.workspace_store import get_store

    client = TestClient(app)
    login = client.post("/auth/login", json={"email": SMOKE_EMAIL, "password": SMOKE_PASSWORD})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    original = client.post("/boms/analyze", headers=headers,
        files={"file": ("board.csv", b"MPN,Manufacturer,Quantity\nERJ-3GEYJ103V,Panasonic,1\n", "text/csv")},
        data={"project_name": "AVL test", "bom_name": "Board", "revision": "D"})
    assert original.status_code == 200, original.text
    source = original.json()["analysis_id"]
    decision = get_store().create_decision_record({
        "analysis_id": source, "part_a": "ERJ-3GEYJ103V", "part_b": "RK73B1JTTD103J",
        "decision": "approve_alternate", "reviewer": "Test Engineer",
        "decision_candidate_scope": "all_selected",
        "decision_candidate_mpns": ["RK73B1JTTD103J", "RMCF0603JT10K0"],
        "validation_checks": ["manufacturer_datasheet_reviewed", "package_pinout_verified",
                              "electrical_limits_verified"],
        "comparison_snapshot": {"candidate_snapshots": [
            {"part_b": "RK73B1JTTD103J", "manufacturer_b": "KOA"},
            {"part_b": "RMCF0603JT10K0", "manufacturer_b": "Stackpole"}]},
    }, workspace_id="ws-sandbox-a")
    revised = client.post("/boms/analyze", headers=headers,
        files={"file": ("board-E.csv", b"MPN,Manufacturer,Quantity\nRK73B1JTTD103J,KOA,1\n", "text/csv")},
        data={"project_name": "AVL test", "bom_name": "Board", "revision": "E",
              "source_analysis_id": source, "used_decision_ids": f'["{decision["id"]}"]'})
    assert revised.status_code == 200, revised.text
    report = client.get(f"/reports/{revised.json()['analysis_id']}", headers=headers)
    assert report.status_code == 200, report.text
    assert report.json()["approved_alternates"] == [{
        "primary_mpn": "RK73B1JTTD103J", "alternate_mpn": "RMCF0603JT10K0",
        "manufacturer": "Stackpole", "source_analysis_id": source,
        "source_decision_id": decision["id"], "status": "approved"}]
