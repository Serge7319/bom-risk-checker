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

    def verify(request, *, timings):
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
