import hashlib
import hmac
import json
from unittest.mock import patch

from apps.api import one_time_report_service as service
from src.bom_intake import parse_intake


def test_unique_pairs_ignore_quantities_and_manufacturer_aliases():
    data = b"MPN,Quantity,Manufacturer\nABC,12,TI\nabc,50,Texas Instruments\nABC,1,Analog Devices\nABC-1,2,TI\nABC1,3,TI\n"
    result = parse_intake("bom.csv", data)
    assert result.preview()["unique_part_count"] == 4
    frame = result.dataframe()
    assert len(frame) == 4
    assert sorted(frame["quantity"].tolist()) == [1, 2, 3, 62]
    assert len(result.source_rows_by_part()) == 4


def test_credit_actions_sign_exact_request_and_fail_closed_without_key(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "public")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-secret")
    captured = {}
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, size): return b'{"ok":true}'
    def send(request, timeout):
        captured["request"] = request
        return Response()
    with patch.object(service, "urlopen", send):
        assert service.request_action(access_token="token", action="reserve", payload={"unique_count": 101}) == ({"ok": True}, 200)
    request = captured["request"]
    timestamp, signature = request.get_header("X-cadivor-internal").split(".")
    assert signature == hmac.new(b"test-secret", timestamp.encode() + b"." + request.data, hashlib.sha256).hexdigest()
    assert json.loads(request.data)["unique_count"] == 101
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")
    try:
        service.request_action(access_token="token", action="refund")
    except service.OneTimeReportServiceError:
        pass
    else:
        raise AssertionError("Unsigned credit actions must fail closed")
