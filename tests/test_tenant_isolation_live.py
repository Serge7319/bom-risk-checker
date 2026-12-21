"""Read-only integration check using two dedicated accounts in separate workspaces."""
import os
from urllib.error import HTTPError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import pytest


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def test_other_workspace_cannot_read_saved_report():
    names = (
        "CADIVOR_SECURITY_TEST_API_URL",
        "CADIVOR_SECURITY_TEST_REPORT_ID",
        "CADIVOR_SECURITY_TEST_OWNER_TOKEN",
        "CADIVOR_SECURITY_TEST_OTHER_TOKEN",
    )
    values = [os.environ.get(name, "").strip() for name in names]
    if not any(values):
        pytest.skip("Dedicated cross-workspace test credentials are not configured.")
    if not all(values):
        pytest.fail("Configure all four CADIVOR_SECURITY_TEST variables.")
    base, report_id, owner, other = values
    parsed = urlparse(base)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}
    ):
        pytest.fail("Use HTTPS or a local test server.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        pytest.fail("Use a plain API base URL.")
    url = base.rstrip("/") + "/reports/" + quote(report_id, safe="")
    opener = build_opener(NoRedirect())

    def status(bearer):
        req = Request(url, headers={"Authorization": "Bearer " + bearer})
        try:
            with opener.open(req, timeout=20) as response:
                return response.status
        except HTTPError as exc:
            return exc.code

    # Never print tokens or response bodies.
    assert status(owner) == 200, "The owner must be able to read the fixture."
    assert status(other) in (403, 404), "The other workspace must be denied."
