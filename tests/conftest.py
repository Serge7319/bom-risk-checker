"""Shared pytest hooks for Cadivor test isolation."""
from __future__ import annotations

import pytest


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem) -> None:
    """Restore stubbed modules when finishing the last test in a file."""
    if nextitem is not None and nextitem.path == item.path:
        return
    from tests.ask_cadivor_streamlit_stub import restore_ask_cadivor_streamlit_modules

    restore_ask_cadivor_streamlit_modules()


@pytest.fixture(autouse=True)
def isolate_supplier_local_cache():
    """Do not reuse mocked supplier responses between independent tests."""
    from integrations.supplier_request_manager import clear_local_cache
    clear_local_cache()
    yield
    clear_local_cache()

@pytest.fixture(autouse=True)
def isolate_security_providers(request, monkeypatch):
    """Keep unit tests offline; dedicated security tests exercise these clients."""
    if request.node.path.name in {"test_remaining_security.py", "test_tenant_isolation_live.py"}:
        return
    from apps.api import password_security, security_limits
    monkeypatch.setattr(password_security, "is_pwned_password", lambda _password: False)
    monkeypatch.setattr(security_limits, "allowed", lambda *_args: True)
