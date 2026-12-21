"""Check new passwords against the Pwned Passwords range API."""
from __future__ import annotations

import hashlib
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class PasswordCheckUnavailable(Exception):
    pass


def is_pwned_password(password: str) -> bool:
    # SHA-1 is used only for the range lookup. Never store or log this hash.
    digest = hashlib.sha1(password.encode("utf-8")).hexdigest().upper()
    req = Request(
        "https://api.pwnedpasswords.com/range/" + digest[:5],
        headers={"Add-Padding": "true", "User-Agent": "Cadivor-Password-Security"},
    )
    try:
        with urlopen(req, timeout=4) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("oversized range response")
        lines = raw.decode("ascii").splitlines()
        if not lines:
            raise ValueError("empty range response")
        found = False
        for line in lines:
            match = re.fullmatch(r"([0-9A-F]{35}):([0-9]+)", line.strip())
            if not match:
                raise ValueError("invalid range response")
            if match[1] == digest[5:] and int(match[2]) > 0:
                found = True
        return found
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, UnicodeError) as exc:
        raise PasswordCheckUnavailable("Password screening is temporarily unavailable.") from exc
