from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from apps.api import main


@pytest.mark.parametrize("denied", [False, True])
def test_simultaneous_home_requests_share_auth_without_retaining_it(monkeypatch, denied):
    started, waiting, release = Event(), Event(), Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, *args, **kwargs):
            waiting.set()
            return super().result(*args, **kwargs)

    def verify(request, *, timings, home_read_only):
        assert home_read_only is True
        calls.append(request.headers["authorization"])
        started.set()
        assert release.wait(5)
        timings["auth_total"] = 12
        return (None, "denied") if denied else ({"workspace_id": "w"}, None)

    monkeypatch.setattr(main, "Future", ObservedFuture)
    monkeypatch.setattr(main, "_auth_context", verify)
    request = SimpleNamespace(headers={"authorization": "Bearer test-token"})
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(main._home_auth_context, request, {})
        assert started.wait(5)
        timings = {}
        second = executor.submit(main._home_auth_context, request, timings)
        assert waiting.wait(5)
        release.set()
        assert first.result() == second.result()
    assert len(calls) == 1
    assert timings["auth_total"] == 12
    main._home_auth_context(request, {})
    assert len(calls) == 2
    assert not main._HOME_AUTH_IN_FLIGHT


@pytest.mark.parametrize("home,maintenance,expect_billing", [
    (True, False, False), (True, True, True), (False, False, True),
])
def test_home_auth_checks_billing_for_maintenance_bypass(monkeypatch, home, maintenance, expect_billing):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from apps.api import supabase_auth as auth

    def ready(value):
        future = Future()
        future.set_result(value)
        return future

    store = Mock()
    store.auth_identity_snapshot.return_value = {
        "revoked": False,
        "membership": {"workspace_id": "ws", "workspace_name": "Workspace"},
        "account": {"id": "uid", "plan": "Trial"},
    }
    client = SimpleNamespace(auth=SimpleNamespace(
        get_user=lambda _: SimpleNamespace(user={"id": "uid", "email": "user@example.com"})
    ))
    billing = Mock(return_value=ready({"plan": "Trial", "platform_role": "admin"}))
    for name, value in {
        "_require_configured": Mock(), "get_auth_store": Mock(return_value=store),
        "_client": Mock(return_value=client), "user_email_verified": Mock(return_value=True),
        "_require_mfa_step_up": Mock(),
        "_start_runtime_access": Mock(return_value=ready({"maintenance_mode": maintenance})),
        "_start_entitlements": billing, "migration_database_url": Mock(return_value="configured"),
        "signup_enabled": Mock(return_value=False),
    }.items():
        monkeypatch.setattr(auth, name, value)
    context = auth.resolve_bearer("token", home_read_only=home)
    assert context.workspace_id == "ws"
    assert billing.called is expect_billing
    assert context.platform_role == ("admin" if expect_billing else None)
