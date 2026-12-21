import base64
import json
from unittest.mock import MagicMock, patch

import pytest

from apps.api import supabase_auth
from apps.api.sandbox_auth import AuthError
from src.spreadsheet_safety import safe_spreadsheet_value


def token(claims):
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "header." + payload + ".signature"


@pytest.mark.parametrize("claims", [{}, {"aal": "aal1"}, {"aal": None}])
def test_admin_requires_aal2_after_token_validation(claims):
    with pytest.raises(AuthError) as exc:
        supabase_auth.require_admin_assurance(token(claims))
    assert exc.value.status_code == 403


def test_admin_aal2_and_malformed_tokens():
    supabase_auth.require_admin_assurance(token({"aal": "aal2"}))
    with pytest.raises(AuthError):
        supabase_auth.require_admin_assurance("invalid")


@pytest.mark.parametrize("value", [
    "=1+1", "  +SUM(A1)", "\ufeff @SUM(A1)", "\ttext", "\rtext",
    "\ntext", "－1", "＝1+1",
])
def test_spreadsheet_formula_text_is_neutralized(value):
    assert safe_spreadsheet_value(value) == "'" + value


def test_spreadsheet_preserves_numbers_and_normal_text():
    assert safe_spreadsheet_value(-12) == -12
    assert safe_spreadsheet_value("LM358DR") == "LM358DR"


def test_openai_request_disables_response_storage():
    from src.services.engineering_ai import EngineeringAI
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = b'{"output_text":"Review the evidence."}'
    with patch("src.services.engineering_ai.request.urlopen", return_value=response) as send:
        EngineeringAI(api_key="unit-test-credential", model="test-model").ask(
            question="What should I review first?", context={"summary": {}},
        )
    request = send.call_args.args[0]
    assert json.loads(request.data)["store"] is False


def test_admin_api_requires_mfa_only_for_admin_routes(monkeypatch):
    from starlette.requests import Request
    from apps.api import main

    class Context:
        def as_dict(self):
            return {"platform_role": "admin", "user_id": "admin-1"}

    monkeypatch.setattr(main, "_use_supabase_auth", lambda: True)
    monkeypatch.setattr(supabase_auth, "resolve_bearer", lambda *a, **k: Context())
    monkeypatch.setattr(main.plan_limits, "account_feature_overrides", lambda _: {})

    def request(path, bearer):
        return Request({"type": "http", "method": "GET", "path": path, "scheme": "https", "server": ("test", 443), "query_string": b"",
                        "headers": [(b"authorization", ("Bearer " + bearer).encode())]})

    _, denied = main._auth_context(request("/admin/users", token({"aal": "aal1"})))
    assert denied.status_code == 403
    ctx, denied = main._auth_context(request("/admin/users", token({"aal": "aal2"})))
    assert ctx and denied is None
    ctx, denied = main._auth_context(request("/settings", token({"aal": "aal1"})))
    assert ctx and denied is None


def test_report_lookup_always_scopes_to_verified_workspace(monkeypatch):
    from apps.api import main
    calls = []
    monkeypatch.setattr(main, "get_report",
                        lambda report, *, workspace_id: calls.append((report, workspace_id)))
    assert main._get_visible_report("report-a", workspace_id="workspace-b") is None
    assert calls == [("report-a", "workspace-b")]
