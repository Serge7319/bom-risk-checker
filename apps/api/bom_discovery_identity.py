"""Identity and priority for work shared by repeated BOM lines."""
import json
from functools import lru_cache
from apps.api.manufacturer_identity import manufacturer_canonical


@lru_cache(maxsize=4096)
def _manufacturer(value):
    return manufacturer_canonical(value)


def identity(row):
    mpn = str(row.get("mpn") or row.get("MPN") or row.get("mpn_normalized") or "")
    # Preserve punctuation. Different ordering codes may differ only by punctuation.
    mpn = "".join(mpn.upper().split())
    manufacturer = row.get("bom_manufacturer", row.get("manufacturer", ""))
    return json.dumps([mpn, _manufacturer(str(manufacturer or ""))], separators=(",", ":"))


def priority(part, *, risk_result=None):
    lifecycle = str(part.get("lifecycle_status") or "").casefold()
    if any(value in lifecycle for value in ("obsolete", "end of life", "eol", "discontinued")):
        return 0
    from src.risk_engine import calculate_risk
    risk = risk_result if risk_result is not None else calculate_risk(dict(part))
    level = str(risk.get("risk_level") or "").casefold()
    return 1 if level == "high" else 2 if part.get("lifecycle_conflict") else 3
