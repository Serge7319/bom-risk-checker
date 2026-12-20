from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from apps.api import supabase_auth as auth
from apps.api.sandbox_auth import AuthError, _PostgresAuthStore


def ready(value=None, error=None):
    future = Future()
    if error:
        future.set_exception(error)
    else:
        future.set_result(value)
    return future


def test_snapshot_query_uses_verified_identity_and_active_workspace_selection():
    store = _PostgresAuthStore("unused")
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {
        "revoked": False, "membership": {"workspace_id": "ws"}, "account": {"id": "uid"},
    }
    context = Mock()
    context.__enter__ = Mock(return_value=conn)
    context.__exit__ = Mock(return_value=False)
    with patch.object(store, "ensure_schema"), patch.object(store, "_connect", return_value=context):
        result = store.auth_identity_snapshot("uid", " USER@EXAMPLE.COM ", "hash")
    sql, args = conn.execute.call_args.args
    assert "m.status = 'active'" in sql and "a.workspace_id IS NOT NULL" in sql
    assert args == ("hash", "uid", "user@example.com")
    assert result["membership"]["workspace_id"] == "ws"


@pytest.mark.parametrize("revoked,suspended", [(True, False), (False, True), (False, False)])
def test_verified_snapshot_does_not_bypass_revocation_or_suspension(revoked, suspended):
    store = Mock()
    store.auth_identity_snapshot.return_value = {
        "revoked": revoked,
        "membership": {"workspace_id": "ws", "workspace_name": "Workspace"},
        "account": {"id": "uid", "plan": "Trial"},
    }
    client = SimpleNamespace(auth=SimpleNamespace(get_user=lambda _: SimpleNamespace(user={"id": "uid", "email": "user@example.com"})))
    runtime = ready(error=AuthError("suspended", 403)) if suspended else ready({"maintenance_mode": False})
    with patch.multiple(auth, _require_configured=Mock(), get_auth_store=Mock(return_value=store),
                        _client=Mock(return_value=client), user_email_verified=Mock(return_value=True),
                        _require_mfa_step_up=Mock(), _start_runtime_access=Mock(return_value=runtime),
                        _start_entitlements=Mock(return_value=ready({"plan": "Trial"})),
                        migration_database_url=Mock(return_value="configured"), signup_enabled=Mock(return_value=False)):
        if revoked or suspended:
            with pytest.raises(AuthError):
                auth.resolve_bearer("token")
            store.membership_for_user.assert_not_called()
        else:
            result = auth.resolve_bearer("token")
            assert result.workspace_id == "ws"
            store.membership_for_user.assert_not_called()
            store.find_user_by_email.assert_not_called()
        if revoked:
            auth._start_entitlements.assert_not_called()
