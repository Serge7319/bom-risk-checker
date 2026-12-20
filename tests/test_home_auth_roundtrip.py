import pytest

from apps.api import supabase_auth
from apps.api.sandbox_auth import AuthError


def test_verified_auth_response_enforces_mfa_without_second_fetch(monkeypatch):
    monkeypatch.setattr(supabase_auth, "_verified_jwt_claims", lambda _: {"aal": "aal1"})
    monkeypatch.setattr(supabase_auth, "_mfa_factor_rows",
                        lambda *args, **kwargs: pytest.fail("Unexpected second Auth request"))
    user = {"id": "user-1", "factors": [{"factor_type": "totp", "status": "verified"}]}
    with pytest.raises(AuthError, match="authenticator code"):
        supabase_auth._require_mfa_step_up("token", "user-1", verified_user=user)
    with pytest.raises(AuthError, match="authenticator settings"):
        supabase_auth._require_mfa_step_up("token", "other-user", verified_user=user)
    supabase_auth._require_mfa_step_up("token", "user-1", verified_user={"id": "user-1", "factors": []})
