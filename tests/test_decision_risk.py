from copy import deepcopy
from io import BytesIO, StringIO
import csv

from apps.api.decision_risk import apply_decision_risk, annotate_with_decisions
from apps.api.report_exports import build_csv, build_xlsx, build_pdf
from apps.api.guided_report_exports import _risk_counts, _matches_filters


def decision(**overrides):
    return {
        "id": "edr-1", "analysis_id": "rev-d", "part_a": "C1608X5R1A106K080AC",
        "part_b": "ZRB18AR61A106ME01L", "decision": "approve_alternate",
        "residual_risk": "low", "created_at": "2026-12-18T12:00:00Z", **overrides,
    }


def report():
    return {"analysis_id": "rev-d", "filename": "PDU", "parts": [
        {"MPN": "C1608X5R1A106K080AC", "Risk Level": "Needs verification", "Risk Score": None},
        {"MPN": "OTHER", "Risk Level": "High", "Risk Score": 85},
    ]}


def test_approved_risk_is_revision_scoped_and_does_not_mutate_source():
    source = report()
    original = deepcopy(source)
    result = apply_decision_risk(source, [decision(), decision(id="other", analysis_id="rev-c",
        part_a="OTHER")], "rev-d")
    assert source == original
    row = result["parts"][0]
    assert row["Risk Level"] == "Mitigated (Low)"
    assert row["Risk Score"] is None
    assert row["source_risk_level"] == "Needs verification"
    assert row["decision_risk"]["alternate_mpn"] == "ZRB18AR61A106ME01L"
    assert result["low_risk_count"] == 1
    assert result["high_risk_count"] == 1
    assert result["parts"][1]["Risk Score"] == 85


def test_latest_disposition_and_explicit_residual_risk_take_precedence():
    later = decision(id="edr-2", created_at="2026-12-19T12:00:00Z", decision="hold_for_review")
    assert "decision_risk" not in apply_decision_risk(report(), [decision(), later], "rev-d")["parts"][0]
    high = apply_decision_risk(report(), [decision(residual_risk="high")], "rev-d")
    assert high["parts"][0]["Risk Level"] == "High (EDR)"
    assert high["high_risk_count"] == 2
    default = apply_decision_risk(report(), [decision(residual_risk="unknown")], "rev-d")
    assert default["parts"][0]["Risk Level"] == "Mitigated (Low)"


def test_exports_use_decision_rating_without_inventing_a_score():
    from openpyxl import load_workbook
    updated = apply_decision_risk(report(), [decision()], "rev-d")
    rows = list(csv.DictReader(StringIO(build_csv(updated).decode("utf-8-sig"))))
    assert rows[0]["Risk Level"] == "Mitigated (Low)"
    assert rows[0]["Risk Score"] == "Mitigated"
    assert rows[0]["Decision Risk Basis"] == "edr-1"
    workbook = load_workbook(BytesIO(build_xlsx(updated)))
    sheet = workbook["Components"]
    headers = [cell.value for cell in sheet[1]]
    # Workbook has a title row above its column headers.
    if "Risk Level" not in headers:
        headers = [cell.value for cell in sheet[2]]
        data_row = 3
    else:
        data_row = 2
    assert sheet.cell(data_row, headers.index("Risk Level") + 1).value == "Mitigated (Low)"
    assert build_pdf(updated).startswith(b"%PDF")
    assert _risk_counts([rows[0]])["low"] == 1
    assert _matches_filters({**rows[0], "Lifecycle": "Active"}, {
        "high_eol": False, "medium_long_lead": False, "low_active": True, "needs_verification": False})


def test_annotation_loads_only_scoped_records():
    class Store:
        def list_decision_records(self, **kwargs):
            assert kwargs == {"workspace_id": "workspace", "analysis_id": "rev-d"}
            return [decision()]
    result = annotate_with_decisions(report(), Store(), "workspace", "rev-d")
    assert result["parts"][0]["Risk Level"] == "Mitigated (Low)"
