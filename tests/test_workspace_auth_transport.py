from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.api import main, supabase_auth as auth
from apps.api.sandbox_auth import AuthError


@pytest.mark.parametrize("home", [False, True])
def test_read_only_routes_use_persistent_auth_transport(monkeypatch, home):
    resolve = Mock(return_value=SimpleNamespace(as_dict=lambda: {"workspace_id": "w"}))
    monkeypatch.setattr(main, "_use_supabase_auth", lambda: True)
    monkeypatch.setattr(auth, "resolve_bearer", resolve)
    request = SimpleNamespace(headers={"authorization": "Bearer token"},
                              query_params={}, url=SimpleNamespace(path="/reports"))
    context, denied = main._auth_context_impl(
        request, home_read_only=home, workspace_read_only=not home, skip_entitlements=True
    )
    assert context["workspace_id"] == "w" and denied is None
    assert resolve.call_args.kwargs["pooled_http"] is True


@pytest.mark.parametrize("revoked,suspended", [(False, False), (True, False), (False, True)])
def test_pooled_verification_still_checks_identity_and_account(monkeypatch, revoked, suspended):
    store = Mock()
    store.auth_identity_snapshot.return_value = {
        "revoked": revoked, "membership": {"workspace_id": "w"}, "account": {},
    }
    def transport(method, path, token):
        assert token == "token"
        if path == "/auth/v1/user":
            return {"id": "uid", "email": "user@example.com"}
        assert path == "/rest/v1/rpc/cadivor_admin_runtime_access"
        return [{"account_status": "suspended" if suspended else "active", "maintenance_mode": False}]

    monkeypatch.setattr(auth, "_require_configured", Mock())
    monkeypatch.setattr(auth, "get_auth_store", lambda: store)
    monkeypatch.setattr(auth, "_workspace_auth_request", transport)
    monkeypatch.setattr(auth, "user_email_verified", lambda _: True)
    monkeypatch.setattr(auth, "_require_mfa_step_up", Mock())
    monkeypatch.setattr(auth, "ensure_owner_membership", lambda **_: {
        "user_id": "uid", "email": "user@example.com", "workspace_id": "w", "workspace": "Workspace",
    })
    monkeypatch.setattr(auth, "signup_enabled", lambda: False)
    monkeypatch.setattr(auth, "_client", Mock(side_effect=AssertionError("unexpected new client")))
    timings = {}
    if revoked or suspended:
        with pytest.raises(AuthError):
            auth.resolve_bearer("token", home_read_only=True, pooled_http=True, timings=timings)
    else:
        ctx = auth.resolve_bearer("token", home_read_only=True, pooled_http=True, timings=timings)
        assert ctx.workspace_id == "w"
        assert "runtime_check" in timings and "supabase_user" in timings
    store.auth_identity_snapshot.assert_called_once_with("uid", "user@example.com",
        auth._token_fingerprint("token"), pooled=True)
