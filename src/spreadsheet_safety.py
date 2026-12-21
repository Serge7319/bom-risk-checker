"""Neutralize untrusted text before writing CSV or Excel cells."""
from typing import Any


def safe_spreadsheet_value(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    # Spreadsheet programs may ignore leading whitespace or a Unicode BOM.
    probe = value.lstrip().lstrip("\ufeff").lstrip()
    if value[0] in "\t\r\n" or probe.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value
