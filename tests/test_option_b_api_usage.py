"""Offline API metering checks. No requests leave the test process."""
from unittest.mock import patch

import pytest

from apps.api import developer_api_usage


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.body


@pytest.mark.parametrize(("body", "allowed"), [(b"true", True), (b"false", False)])
def test_consumption_uses_server_side_rpc(body, allowed):
    with patch("apps.api.supabase_auth.supabase_url", return_value="https://example.invalid"), \
         patch("apps.api.supabase_auth.supabase_service_role_key", return_value="test-key"), \
         patch.object(developer_api_usage, "urlopen", return_value=Response(body)) as send:
        assert developer_api_usage.consume("workspace-id", 10000) is allowed
        request = send.call_args.args[0]
        assert request.full_url.endswith("/rpc/cadivor_consume_developer_api_request")
        assert b'"p_limit": 10000' in request.data


def test_metering_fails_closed_on_invalid_response():
    with patch("apps.api.supabase_auth.supabase_url", return_value="https://example.invalid"), \
         patch("apps.api.supabase_auth.supabase_service_role_key", return_value="test-key"), \
         patch.object(developer_api_usage, "urlopen", return_value=Response(b"{}")):
        with pytest.raises(developer_api_usage.UsageUnavailable):
            developer_api_usage.consume("workspace-id", 10000)
