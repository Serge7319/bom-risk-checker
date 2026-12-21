import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

import pytest

from apps.api import password_security, security_limits, supabase_auth
from apps.api.sandbox_auth import AuthError


def test_breached_password_range_uses_only_prefix_and_padding():
    password = "correct horse battery staple"
    digest = hashlib.sha1(password.encode()).hexdigest().upper()
    response = (digest[5:] + ":42\r\n" + "A" * 35 + ":0\r\n").encode()
    with patch.object(password_security, "urlopen", return_value=io.BytesIO(response)) as fetch:
        assert password_security.is_pwned_password(password)
    req = fetch.call_args.args[0]
    assert req.full_url.endswith("/" + digest[:5])
    assert password not in req.full_url
    assert req.get_header("Add-padding") == "true"


def test_padded_zero_count_is_not_a_match():
    password = "some other long password"
    suffix = hashlib.sha1(password.encode()).hexdigest().upper()[5:]
    with patch.object(password_security, "urlopen", return_value=io.BytesIO((suffix + ":0").encode())):
        assert not password_security.is_pwned_password(password)


@pytest.mark.parametrize("failure", [URLError("offline"), TimeoutError()])
def test_password_screen_fails_closed(failure):
    with patch.object(password_security, "urlopen", side_effect=failure):
        with pytest.raises(AuthError) as exc:
            supabase_auth._validate_new_password("a long enough password")
        assert exc.value.status_code == 503


def test_breached_password_rejected():
    with patch.object(password_security, "is_pwned_password", return_value=True):
        with pytest.raises(AuthError) as exc:
            supabase_auth._validate_new_password("a long enough password")
        assert exc.value.status_code == 400


def test_invalid_range_response_fails_closed():
    with patch.object(password_security, "urlopen", return_value=io.BytesIO(b"unavailable")):
        with pytest.raises(password_security.PasswordCheckUnavailable):
            password_security.is_pwned_password("a long enough password")


def test_rate_limit_sends_only_keyed_identity(monkeypatch):
    monkeypatch.setattr(supabase_auth, "supabase_url", lambda: "https://example.test")
    monkeypatch.setattr(supabase_auth, "supabase_service_role_key", lambda: "server-test-key")
    with patch.object(security_limits, "urlopen", return_value=io.BytesIO(b"true")) as fetch:
        assert security_limits.allowed("login-ip", "ip:192.0.2.1", 5, 600)
    req = fetch.call_args.args[0]
    body = json.loads(req.data)
    assert len(body["p_identity_hash"]) == 64
    assert b"192.0.2.1" not in req.data
    assert body["p_bucket"] == "login-ip"


def test_rate_limit_fails_closed(monkeypatch):
    monkeypatch.setattr(supabase_auth, "supabase_url", lambda: "https://example.test")
    monkeypatch.setattr(supabase_auth, "supabase_service_role_key", lambda: "server-test-key")
    with patch.object(security_limits, "urlopen", side_effect=URLError("offline")):
        with pytest.raises(security_limits.RateLimitUnavailable):
            security_limits.allowed("login-ip", "ip:192.0.2.1", 5, 600)


def test_untrusted_forwarding_headers_are_ignored(monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    request = SimpleNamespace(headers={"x-forwarded-for": "192.0.2.1"}, client=SimpleNamespace(host="198.51.100.1"))
    assert security_limits.client_address(request) == "198.51.100.1"
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "test")
    request.headers.update({"x-railway-request-id": "request", "x-real-ip": "203.0.113.2"})
    assert security_limits.client_address(request) == "203.0.113.2"


def test_rate_limit_response_blocks_and_handles_outage(monkeypatch):
    from apps.api import main
    monkeypatch.setattr(security_limits, "allowed", lambda *_: False)
    assert main._security_limit_response("login-ip", "ip:test", 5, 60).status_code == 429

    def unavailable(*_):
        raise security_limits.RateLimitUnavailable()
    monkeypatch.setattr(security_limits, "allowed", unavailable)
    assert main._security_limit_response("login-ip", "ip:test", 5, 60).status_code == 503
