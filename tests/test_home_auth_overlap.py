from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from apps.api import supabase_auth as auth
from apps.api.sandbox_auth import AuthError


@pytest.mark.parametrize("verified,revoked,suspended", [
    (True, False, False), (False, False, False), (True, True, False), (True, False, True),
])
def test_home_starts_read_only_account_check_alongside_auth(verified, revoked, suspended):
    events = []
    runtime = Future()
    if suspended:
        runtime.set_exception(AuthError("suspended", 403))
    else:
        runtime.set_result({"maintenance_mode": False})
    store = Mock()
    store.auth_identity_snapshot.return_value = {
        "revoked": revoked,
        "membership": {"workspace_id": "ws", "workspace_name": "Workspace"},
        "account": {"id": "uid", "plan": "Trial"},
    }

    def get_user(_):
        events.append("auth")
        return SimpleNamespace(user={"id": "uid", "email": "user@example.com"} if verified else None)

    def start_runtime(_):
        events.append("runtime")
        return runtime

    with patch.multiple(
        auth, _require_configured=Mock(), get_auth_store=Mock(return_value=store),
        _client=Mock(return_value=SimpleNamespace(auth=SimpleNamespace(get_user=get_user))),
        user_email_verified=Mock(return_value=True), _require_mfa_step_up=Mock(),
        _start_runtime_access=Mock(side_effect=start_runtime),
        _start_entitlements=Mock(), migration_database_url=Mock(return_value="configured"),
        signup_enabled=Mock(return_value=False),
    ):
        callback = Mock()
        if verified and not revoked and not suspended:
            assert auth.resolve_bearer(
                "token", home_read_only=True, on_home_workspace_verified=callback
            ).workspace_id == "ws"
        else:
            with pytest.raises(AuthError):
                auth.resolve_bearer("token", home_read_only=True, on_home_workspace_verified=callback)
        if not verified:
            store.auth_identity_snapshot.assert_not_called()
        if verified and not revoked:
            callback.assert_called_once_with("ws")
        else:
            callback.assert_not_called()
        assert events == ["runtime", "auth"]
        auth._start_entitlements.assert_not_called()
