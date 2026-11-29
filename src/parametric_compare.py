"""Unit normalization and family-aware attribute comparison rules."""
from __future__ import annotations

import re
from typing import Any

from src.component_family_profiles import (
    COMPARE_EXACT,
    COMPARE_LIMIT_GE,
    COMPARE_LIMIT_LE,
    COMPARE_MOUNTING,
    COMPARE_NOMINAL,
    COMPARE_TYPE,
    FieldSpec,
)


_PREFIX = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
    "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
}

_UNIT_ALIASES = {
    "ohm": "Ohm", "ohms": "Ohm", "ω": "Ohm", "Ω": "Ohm",
    "v": "V", "volt": "V", "volts": "V",
    "a": "A", "amp": "A", "amps": "A",
    "w": "W", "watt": "W", "watts": "W",
    "f": "F", "farad": "F",
    "h": "H", "henry": "H",
    "hz": "Hz", "hertz": "Hz",
    "s": "s", "sec": "s", "second": "s",
    "c": "C", "°c": "C",
    "m": "m", "mm": "m", "in": "m",
}


def normalize_mounting_style(value: str) -> str:
    text = re.sub(r"[^a-z0-9]", "", str(value or "").casefold())
    if not text:
        return ""
    if text in {"smd", "smt"} or text.startswith("surfacemount"):
        return "smd"
    if "throughhole" in text or text in {"th", "tht"}:
        return "throughhole"
    return text


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9.+-]", "", str(value or "").casefold())


def storage_unit_for_field(field_key: object) -> str:
    """Implied storage unit for bare numeric supplier values (e.g. DigiKey floats)."""
    key = str(field_key or "").strip().casefold()
    if not key:
        return ""
    if key.endswith("_mhz") or key in {"gbw_mhz", "bandwidth_mhz", "frequency_mhz"}:
        return "MHz"
    if key.endswith("_khz"):
        return "kHz"
    if key.endswith("_na") or key == "input_bias_na":
        return "nA"
    if key.endswith("_ua") or key.endswith("_µa"):
        return "uA"
    if key.endswith("_ma"):
        return "mA"
    if key.endswith("_mv") or key == "input_offset_mv":
        return "mV"
    if key.endswith("_uv"):
        return "uV"
    return ""


def format_field_display_value(value: object, *, field_key: object = "") -> str:
    """Render a stored field value with its implied unit when the value is bare numeric."""
    if value is None or str(value).strip() in {"", "None", "Unknown", "nan"}:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        text = f"{value:g}"
        suffix = storage_unit_for_field(field_key)
        return f"{text} {suffix}".strip() if suffix else text
    text = str(value).strip()
    if not text:
        return ""
    # Already has a unit token — leave as-is.
    if re.search(r"[A-Za-zΩωµμ°]", text):
        return text
    # Bare numeric string from JSON / CSV — attach implied storage unit.
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?", text.replace(",", ""), flags=re.IGNORECASE):
        suffix = storage_unit_for_field(field_key)
        return f"{text} {suffix}".strip() if suffix else text
    return text


def parse_numeric_with_unit(text: object, *, preferred_unit: str = "") -> tuple[float | None, str]:
    """Parse the first magnitude from supplier text into SI base units where possible."""
    raw = str(text or "").strip()
    if not raw:
        return None, ""
    preferred = str(preferred_unit or "").strip()
    preferred_key = preferred.casefold()
    # Prefer explicit metric pitch/size in parentheses: 0.100" (2.54mm)
    paren_metric = re.search(
        r"\((\s*[+-]?\d+(?:\.\d+)?\s*mm\s*)\)",
        raw,
        flags=re.IGNORECASE,
    )
    if paren_metric and preferred_key in {"", "m"}:
        return parse_numeric_with_unit(paren_metric.group(1), preferred_unit="m")
    # Ranges like "100 @ 10mA, 1V" — take leading magnitude.
    match = re.search(
        r"([+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*([pnuµμmkKMG]?)\s*([A-Za-zΩω°/μµ]*)",
        raw.replace(",", ""),
    )
    if not match:
        return None, ""
    number = float(match.group(1))
    prefix = match.group(2) or ""
    unit_token = (match.group(3) or "").strip()
    scale = _PREFIX.get(prefix, 1.0)
    # Special-case: "mOhm", "mA", "mW", "mH", "mV" use milli when letter present.
    unit_key = unit_token.casefold()
    # Combined prefix+unit tokens: nA, uA, mV, MHz written without a space.
    combined = f"{prefix}{unit_token}".casefold()
    canonical = _UNIT_ALIASES.get(unit_key, unit_token)
    if preferred and not canonical and not prefix:
        canonical = preferred

    # Bare number with a storage-unit hint from the field key (MHz / nA / mV).
    if not unit_token and not prefix:
        if preferred_key in {"mhz"}:
            return number * 1e6, "Hz"
        if preferred_key in {"khz"}:
            return number * 1e3, "Hz"
        if preferred_key in {"ghz"}:
            return number * 1e9, "Hz"
        if preferred_key in {"na"}:
            return number * 1e-9, "A"
        if preferred_key in {"ua", "µa", "μa"}:
            return number * 1e-6, "A"
        if preferred_key in {"ma"}:
            return number * 1e-3, "A"
        if preferred_key in {"mv"}:
            return number * 1e-3, "V"
        if preferred_key in {"uv", "µv", "μv"}:
            return number * 1e-6, "V"

    # Frequency already in MHz stored as float elsewhere — leave as Hz when unit says MHz.
    if unit_key in {"mhz"} or combined == "mhz":
        return number * 1e6, "Hz"
    if unit_key in {"khz"} or combined == "khz":
        return number * 1e3, "Hz"
    if unit_key in {"ghz"} or combined == "ghz":
        return number * 1e9, "Hz"
    if unit_key in {"na"} or combined == "na" or (prefix.casefold() == "n" and unit_key in {"a", ""}):
        return number * 1e-9, "A"
    if unit_key in {"ua", "µa", "μa"} or combined in {"ua", "µa", "μa"} or (
        prefix in {"u", "µ", "μ"} and unit_key in {"a", ""}
    ):
        return number * 1e-6, "A"
    if unit_key in {"pa"} or combined == "pa" or (prefix.casefold() == "p" and unit_key in {"a", ""}):
        return number * 1e-12, "A"
    if unit_key in {"ma"} or combined == "ma" or (prefix.casefold() == "m" and unit_key == "a"):
        return number * 1e-3, "A"
    if unit_key in {"mv"} or combined == "mv" or (prefix.casefold() == "m" and unit_key == "v"):
        return number * 1e-3, "V"
    if unit_key in {"uv", "µv", "μv"} or combined in {"uv", "µv", "μv"}:
        return number * 1e-6, "V"
    if unit_key in {"uf", "µf", "μf"}:
        return number * 1e-6, "F"
    if unit_key in {"nf"}:
        return number * 1e-9, "F"
    if unit_key in {"pf"}:
        return number * 1e-12, "F"
    if unit_key in {"uh", "µh", "μh"}:
        return number * 1e-6, "H"
    if unit_key in {"mh"}:
        return number * 1e-3, "H"
    if unit_key in {"nh"}:
        return number * 1e-9, "H"
    if unit_key in {"kohm", "kω", "kΩ"}:
        return number * 1e3, "Ohm"
    if unit_key in {"mohm", "mω", "mΩ"}:
        return number * 1e-3, "Ohm"
    if unit_key in {"mm"}:
        return number * 1e-3, "m"
    if unit_key in {"in", "inch", "inches"}:
        # Preserve the real length: 0.1 in is 2.54 mm, not 0.1 m.
        return number * 0.0254, "m"
    if preferred_key == "ohm" and not unit_token and prefix.lower() == "k":
        return number * 1e3, "Ohm"
    if preferred_key == "ohm" and not unit_token and prefix.lower() == "m":
        # Ambiguous milli vs mega — prefer milli for resistance suffixes like 100m
        return number * 1e-3, "Ohm"
    value = number * scale
    if canonical in {"V", "A", "W", "F", "H", "Hz", "s", "C", "Ohm", "m"}:
        return value, canonical
    if preferred:
        # Do not silently reinterpret a mismatched explicit unit as the preferred SI unit.
        if unit_token and preferred_key not in {unit_key, combined, canonical.casefold()}:
            return value, canonical or preferred
        return value, preferred
    return value, canonical or preferred


def normalize_type_token(value: object) -> str:
    text = _compact(value)
    replacements = (
        ("npn", "npn"), ("pnp", "pnp"),
        ("nchannel", "nchannel"), ("pchannel", "pchannel"),
        ("enhancement", "enhancement"), ("depletion", "depletion"),
        ("schottky", "schottky"), ("zener", "zener"), ("tvs", "tvs"),
        ("rectifier", "rectifier"), ("led", "led"),
        ("ldo", "ldo"), ("buck", "buck"), ("boost", "boost"),
    )
    for marker, token in replacements:
        if marker in text:
            return token
    return text


def classify_value_condition(text: object) -> str:
    """Classify a datasheet/supplier value as typical, min, max, guaranteed, or unknown."""
    folded = str(text or "").casefold()
    if not folded.strip():
        return "unknown"
    if re.search(r"\bguarant(?:eed|y)\b", folded):
        return "guaranteed"
    if re.search(r"\btyp(?:ical|\.?)\b", folded) or "(typ" in folded:
        return "typical"
    if re.search(r"\bmin(?:imum|\.?)\b", folded) or "(min" in folded:
        return "minimum"
    if re.search(r"\bmax(?:imum|\.?)\b", folded) or "(max" in folded:
        return "maximum"
    return "unknown"


def extract_test_condition(text: object) -> str:
    """Return a short test-condition fragment when the source text states one."""
    raw = str(text or "").strip()
    if not raw:
        return "Not stated"
    at_match = re.search(
        r"(?:@|\bat\b)\s*([^;|/]+?)(?:\s*[;|/]|$)",
        raw,
        flags=re.IGNORECASE,
    )
    if at_match:
        condition = at_match.group(1).strip(" .,;")
        return condition or "Not stated"
    paren = re.search(
        r"\(([^)]*(?:typ|min|max|guarant|V|A|C)[^)]*)\)",
        raw,
        flags=re.IGNORECASE,
    )
    if paren:
        return paren.group(1).strip() or "Not stated"
    return "Not stated"


_CLASS_ONLY_CONDITION_LABELS = {
    "typ",
    "typical",
    "min",
    "minimum",
    "max",
    "maximum",
    "guarant",
    "guaranteed",
}


def engineering_test_condition(text: object) -> str:
    """Return a real test condition, ignoring class-only paren labels like (typ)."""
    condition = extract_test_condition(text)
    if condition == "Not stated":
        return "Not stated"
    folded = condition.casefold().strip()
    if folded in _CLASS_ONLY_CONDITION_LABELS:
        return "Not stated"
    # "(typ, 25C)" style — keep when more than a class label is present.
    class_only = re.fullmatch(
        r"(?:typ(?:ical)?|min(?:imum)?|max(?:imum)?|guarant(?:eed)?)\.?",
        folded,
    )
    if class_only:
        return "Not stated"
    return condition


def _looks_like_dual_rail_test_magnitude(value: object) -> bool:
    text = " ".join(str(value or "").split())
    folded = text.casefold()
    if re.search(r"\b(?:vs|vcc|vdd)\s*=", folded):
        return True
    return bool(re.fullmatch(r"[±+]\s*\d+(?:\.\d+)?\s*v?", folded))


def _looks_like_single_supply_span(value: object) -> bool:
    text = " ".join(str(value or "").split())
    return bool(
        re.search(
            r"\d+(?:\.\d+)?\s*v?\s*(?:to|[-–~/])\s*\d+(?:\.\d+)?\s*v?",
            text,
            flags=re.IGNORECASE,
        )
    )


_ABSOLUTE_MAX_RE = re.compile(
    r"\babs(?:olute)?\.?\s*-?\s*max(?:imum)?(?:\s+rating)?s?\b|\bmaximum\s+ratings?\b",
    re.IGNORECASE,
)
_OPERATING_RE = re.compile(
    r"\b(?:recommended\s+)?operating\b|\brecommended\s+(?:supply|conditions?)\b",
    re.IGNORECASE,
)


def classify_rating_context(text: object) -> str:
    """Return ``absolute_max``, ``operating``, or ``unspecified`` for a rating string.

    Absolute-maximum ratings are stress limits, not operating conditions, so the
    two must never be compared as the same property.
    """
    raw = str(text or "")
    if _ABSOLUTE_MAX_RE.search(raw):
        return "absolute_max"
    if _OPERATING_RE.search(raw):
        return "operating"
    return "unspecified"


def rating_context_conflict(original_text: object, candidate_text: object) -> bool:
    """True when one side is an absolute-maximum rating and the other is not."""
    original_context = classify_rating_context(original_text)
    candidate_context = classify_rating_context(candidate_text)
    if original_context == candidate_context:
        return False
    return "absolute_max" in {original_context, candidate_context}


_HFE_TEST_CONDITION_RE = re.compile(
    r"(?P<value>\d+(?:[.,]\d+)?)\s*(?P<unit>mA|uA|µA|μA|nA|A|mV|uV|µV|μV|kV|V)\b",
    re.IGNORECASE,
)


def _hfe_test_condition_signature(value: object) -> tuple[tuple[str, float], ...] | None:
    """Normalize stated hFE test current/voltage values for safe comparison."""
    condition = engineering_test_condition(value)
    if condition == "Not stated":
        return None

    scales = {
        "a": ("current", 1.0),
        "ma": ("current", 1e-3),
        "ua": ("current", 1e-6),
        "µa": ("current", 1e-6),
        "na": ("current", 1e-9),
        "v": ("voltage", 1.0),
        "mv": ("voltage", 1e-3),
        "uv": ("voltage", 1e-6),
        "µv": ("voltage", 1e-6),
        "kv": ("voltage", 1e3),
    }
    values: list[tuple[str, float]] = []
    for match in _HFE_TEST_CONDITION_RE.finditer(condition):
        unit = match.group("unit").casefold().replace("μ", "µ")
        normalized = scales.get(unit)
        if normalized is None:
            continue
        number = float(match.group("value").replace(",", "."))
        dimension, scale = normalized
        values.append((dimension, round(number * scale, 12)))
    if not values:
        return None
    return tuple(sorted(values))


def hfe_test_conditions_match(value_a: object, value_b: object) -> bool:
    """True only when both hFE records state equivalent collector current and VCE."""
    signature_a = _hfe_test_condition_signature(value_a)
    signature_b = _hfe_test_condition_signature(value_b)
    return signature_a is not None and signature_a == signature_b


def _hfe_gain_value(value: object) -> float | None:
    """Read the hFE magnitude at the start of a value-with-condition string."""
    match = re.match(
        r"^\s*(?:min(?:imum)?\s*)?(?:[<>≤≥~≈±]\s*)?(?P<gain>\d+(?:[.,]\d+)?)\b",
        str(value or "").strip(),
        re.IGNORECASE,
    )
    if not match:
        return None
    try:
        return float(match.group("gain").replace(",", "."))
    except ValueError:
        return None


def _compare_engineering_test_conditions(
    original_text: str,
    candidate_text: str,
) -> tuple[str, str] | None:
    """Require equivalent conditions for every field that states them."""
    condition_a = engineering_test_condition(original_text)
    condition_b = engineering_test_condition(candidate_text)
    has_a = condition_a != "Not stated"
    has_b = condition_b != "Not stated"
    if not has_a and not has_b:
        return None
    if has_a != has_b:
        return (
            "Needs data",
            (
                "Part A and Part B do not both state test conditions "
                f"(Part A: {condition_a}; Part B: {condition_b}). "
                "Matching conditions are needed before these values can be compared."
            ),
        )
    if _normalize_condition_token(condition_a) != _normalize_condition_token(condition_b):
        return (
            "Needs data",
            (
                "The stated test conditions differ "
                f"(Part A: {condition_a}; Part B: {condition_b}). "
                "The values cannot be compared until matching conditions are cited."
            ),
        )
    return None


def compare_field_values(
    original_value: object,
    candidate_value: object,
    spec: FieldSpec,
) -> tuple[str, str]:
    """Return Match / Different / Needs data / Conflicting with an evidence note."""
    original_text = str(original_value or "").strip()
    candidate_text = str(candidate_value or "").strip()
    if not original_text or not candidate_text:
        return (
            "Needs data",
            "One or both values were not available from the retrieved evidence.",
        )

    if rating_context_conflict(original_text, candidate_text):
        return (
            "Needs data",
            (
                "One value is an absolute-maximum rating and the other is not, so they "
                "are different properties and cannot be compared. Confirm the matching "
                "datasheet rating (operating vs absolute maximum) for both parts."
            ),
        )

    if getattr(spec, "key", "") == "dc_current_gain":
        condition_a = engineering_test_condition(original_text)
        condition_b = engineering_test_condition(candidate_text)
        if not hfe_test_conditions_match(original_text, candidate_text):
            return (
                "Needs data",
                (
                    "The hFE values do not have matching stated test conditions "
                    f"(Part A: {condition_a}; Part B: {condition_b}). "
                    "Compare them only after confirming the same collector current (Ic) "
                    "and collector-emitter voltage (VCE)."
                ),
            )
        gain_a = _hfe_gain_value(original_text)
        gain_b = _hfe_gain_value(candidate_text)
        if gain_a is None or gain_b is None:
            return "Needs data", "A numeric hFE value was not available from both sources."
        if abs(gain_a - gain_b) <= 1e-9:
            return "Match", "The hFE values match under equivalent stated test conditions."
        return "Different", "The hFE values differ under matching stated test conditions; engineer review is required."

    if getattr(spec, "key", "") == "voltage_range" or str(
        getattr(spec, "label", "") or ""
    ).casefold() in {"supply voltage", "voltage - supply", "operating supply voltage"}:
        dual_vs_span = (
            _looks_like_dual_rail_test_magnitude(original_text)
            and _looks_like_single_supply_span(candidate_text)
        ) or (
            _looks_like_dual_rail_test_magnitude(candidate_text)
            and _looks_like_single_supply_span(original_text)
        )
        if dual_vs_span:
            return (
                "Needs data",
                (
                    "One side cites a dual-rail test-condition magnitude (for example "
                    "VS = ±14 V) while the other cites a single-supply operating span. "
                    "Keep the assessment unknown/conflicted until the exact datasheet "
                    "field and units are confirmed."
                ),
            )

    original_class = classify_value_condition(original_text)
    candidate_class = classify_value_condition(candidate_text)
    comparable_classes = {"typical", "minimum", "maximum", "guaranteed"}
    if (
        original_class in comparable_classes
        and candidate_class in comparable_classes
        and original_class != candidate_class
    ):
        return (
            "Needs data",
            (
                f"The original value is labeled {original_class} and the candidate value is "
                f"labeled {candidate_class}, so the conditions are not comparable. "
                "Risk remains unverified until matching conditions are cited."
            ),
        )
    condition_status = _compare_engineering_test_conditions(
        original_text,
        candidate_text,
    )
    if condition_status is not None:
        return condition_status

    mode = spec.compare

    if mode == COMPARE_MOUNTING:
        o = normalize_mounting_style(original_text)
        c = normalize_mounting_style(candidate_text)
        if o and c:
            if o == c:
                return "Match", "The retrieved mounting styles are equivalent for comparison."
            return "Different", "The retrieved mounting styles differ; engineer review is required."
        return "Needs data", "Mounting style could not be normalized from retrieved evidence."

    if mode == COMPARE_TYPE:
        o = normalize_type_token(original_text)
        c = normalize_type_token(candidate_text)
        if not o or not c:
            return "Needs data", "Type/polarity could not be normalized from retrieved evidence."
        if o == c or o in c or c in o:
            return "Match", "The retrieved type/polarity values are equivalent."
        return "Different", "The retrieved type/polarity values differ; engineer review is required."

    value_role = str(getattr(spec, "value_role", "") or "").casefold()
    field_key = str(getattr(spec, "key", "") or "").casefold()
    if value_role == "range" or field_key in {
        "voltage_range",
        "temperature_range",
        "storage_temperature",
    }:
        range_status = _comparable_range_status(original_text, candidate_text, field_key=field_key)
        if range_status is not None:
            return range_status

    if mode in {COMPARE_NOMINAL, COMPARE_LIMIT_GE, COMPARE_LIMIT_LE}:
        storage_unit = storage_unit_for_field(getattr(spec, "key", ""))
        preferred = storage_unit or str(spec.unit or "").strip()
        o_num, o_unit = parse_numeric_with_unit(original_text, preferred_unit=preferred)
        c_num, c_unit = parse_numeric_with_unit(candidate_text, preferred_unit=preferred)

        # Honesty for all NOMINAL/LIMIT modes:
        # - Labeled classes require matching test conditions before Match/Different.
        # - Typical/guaranteed roles never Match/Different without a known class.
        # - Limit/max/min roles may Match/Different for known magnitudes+units when
        #   both sides omit conditions (absolute ratings like 50V vs 25V) or both
        #   cite the same test condition (e.g. RDS(on) @ Id, Vgs). Asymmetric or
        #   mismatched conditions stay Needs data.
        original_condition = engineering_test_condition(original_text)
        candidate_condition = engineering_test_condition(candidate_text)
        if original_class in comparable_classes and candidate_class in comparable_classes:
            if original_condition == "Not stated" or candidate_condition == "Not stated":
                return (
                    "Needs data",
                    (
                        "One or both values omit stated test conditions, so the magnitudes "
                        "are not confirmed as comparable for engineering approval."
                    ),
                )
            if original_condition.casefold() != candidate_condition.casefold():
                return (
                    "Needs data",
                    (
                        "The stated test conditions differ, so the values are not comparable "
                        "until matching conditions are cited."
                    ),
                )
        elif original_class == "unknown" or candidate_class == "unknown":
            if value_role in {"typical", "guaranteed"}:
                return (
                    "Needs data",
                    (
                        "One or both values lack a typical/min/max/guaranteed class, so the "
                        "conditions are not confirmed as comparable for engineering approval."
                    ),
                )
            if value_role in {"max", "min", "maximum", "minimum"} or mode in {
                COMPARE_LIMIT_GE,
                COMPARE_LIMIT_LE,
            }:
                if original_condition != "Not stated" or candidate_condition != "Not stated":
                    if original_condition == "Not stated" or candidate_condition == "Not stated":
                        return (
                            "Needs data",
                            (
                                "One value cites a test condition and the other does not, so "
                                "the magnitudes are not confirmed as comparable."
                            ),
                        )
                    if original_condition.casefold() != candidate_condition.casefold():
                        return (
                            "Needs data",
                            (
                                "The stated test conditions differ, so the values are not "
                                "comparable until matching conditions are cited."
                            ),
                        )
        if o_num is None or c_num is None:
            # Incomparable formats are unverified — never Material by default.
            if _compact(original_text) == _compact(candidate_text):
                return (
                    "Needs data",
                    "The values match as text but could not be normalized to comparable "
                    "engineering units; verification is required.",
                )
            return (
                "Needs data",
                "The retrieved values use incomparable formats or missing units; "
                "engineer verification is required.",
            )
        # Bare magnitudes need either an explicit unit token or a preferred /
        # storage unit declared by the field (e.g. input_offset_mv → mV).
        has_unit_token = bool(
            re.search(r"[A-Za-zΩωµμ°]", original_text)
            and re.search(r"[A-Za-zΩωµμ°]", candidate_text)
        )
        if not has_unit_token and not preferred:
            return (
                "Needs data",
                "Neither value states an explicit unit, so the magnitudes are not "
                "comparable for engineering approval.",
            )
        if o_unit and c_unit and o_unit != c_unit and preferred and o_unit != preferred and c_unit != preferred:
            # After SI normalization, comparable base units must match.
            si_aliases = {
                "Hz": {"Hz"},
                "A": {"A"},
                "V": {"V"},
                "Ohm": {"Ohm"},
                "F": {"F"},
                "H": {"H"},
                "W": {"W"},
                "m": {"m"},
            }
            allowed = si_aliases.get(o_unit, {o_unit})
            if c_unit not in allowed:
                return "Needs data", "Units are incomparable for this family attribute."
        if o_unit and c_unit and o_unit != c_unit:
            # Different physical units (for example V vs A) are never the same
            # property, even when one side happens to equal the field's unit.
            return "Needs data", "Units are incomparable for this family attribute."

        denom = max(abs(o_num), abs(c_num), 1e-30)
        equal = abs(o_num - c_num) / denom <= 0.02

        if mode == COMPARE_NOMINAL:
            # Relative tolerance for floating SI equality.
            if equal:
                return "Match", "Normalized values match within engineering tolerance."
            return "Different", "Normalized nominal values differ; engineer review is required."

        # Without an explicit design/fit limit, unequal magnitudes are a material
        # difference (or need verification) — never Compatible just because the
        # candidate looks "better" under a directional limit.
        if mode == COMPARE_LIMIT_GE:
            if equal:
                return "Match", "Normalized limit values match within engineering tolerance."
            if c_num + 1e-12 >= o_num:
                return (
                    "Different",
                    "Candidate limit differs from the original and no design/fit limit "
                    "was stated to accept the change; engineer review is required.",
                )
            return "Different", "Candidate limit is below the original requirement."

        if mode == COMPARE_LIMIT_LE:
            if equal:
                return "Match", "Normalized limit values match within engineering tolerance."
            if c_num - 1e-12 <= o_num:
                return (
                    "Different",
                    "Candidate limit differs from the original and no design/fit limit "
                    "was stated to accept the change; engineer review is required.",
                )
            return "Different", "Candidate limit is worse than the original requirement."

    # Default exact compare.
    if _compact(original_text) == _compact(candidate_text):
        return "Match", "The retrieved values match exactly."
    return "Different", "The retrieved values differ; engineer review is required."


_SPAN_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(?:°?\s*[A-Za-zμµΩω]+)?\s*(?:~|–|—|-|to)\s*"
    r"([+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def parse_supply_span(text: object) -> tuple[float, float] | None:
    """Return the low and high ends of a numeric span (voltage/temperature/etc.)."""
    # Keep condition notes out of endpoint parsing, but do not drop them from
    # honesty checks in `_comparable_range_status`.
    raw = _strip_class_only_parentheticals(str(text or ""))
    raw = re.sub(r"\s*\([^)]*\)", " ", raw)
    raw = raw.replace("–", "-").replace("—", "-")
    match = _SPAN_RE.search(raw)
    if not match:
        return None
    low = float(match.group(1))
    high = float(match.group(2))
    if high < low:
        low, high = high, low
    return low, high


def supply_range_finding(original: object, candidate: object) -> tuple[str, str] | None:
    """Compare supply spans by coverage. A wider covering range is not a conflict."""
    original_span = parse_supply_span(original)
    candidate_span = parse_supply_span(candidate)
    if original_span is None or candidate_span is None:
        return None
    original_min, original_max = original_span
    candidate_min, candidate_max = candidate_span
    same_min = abs(candidate_min - original_min) <= 1e-9
    same_max = abs(candidate_max - original_max) <= 1e-9
    if same_min and same_max:
        return (
            "Match",
            "Normalized spans match after equivalent range notation was established "
            "from both sources.",
        )
    covers = candidate_min <= original_min + 1e-9 and candidate_max >= original_max - 1e-9
    if covers:
        differences = []
        if candidate_max > original_max + 1e-9:
            differences.append("a wider maximum")
        if candidate_min < original_min - 1e-9:
            differences.append("a lower minimum")
        detail = " and ".join(differences) or "the same endpoints"
        return (
            "Needs review",
            "The candidate range covers the original range, with "
            f"{detail}. This is a specification difference, not a known conflict.",
        )
    return (
        "Different",
        "The candidate supply range does not cover the original range.",
    )


def _strip_class_only_parentheticals(text: object) -> str:
    """Drop class-only notes such as (typ)/(min)/(max) while keeping test conditions."""
    raw = str(text or "")
    return re.sub(
        r"\s*\(\s*(?:typ(?:ical)?|min(?:imum)?|max(?:imum)?|guarant(?:eed)?)\.?\s*\)",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()


def _normalize_condition_token(condition: str) -> str:
    folded = re.sub(r"\s+", " ", str(condition or "").casefold()).strip(" .,;")
    folded = folded.replace("°", "")
    folded = re.sub(r"\bdeg(?:rees?)?\b", "", folded)
    folded = re.sub(r"\s+", " ", folded).strip(" .,;")
    # Treat TA/ambient aliases as equivalent when only the label differs.
    folded = re.sub(r"\b(?:ta|tamb|tambient|ambient)\b", "ambient", folded)
    return folded


def _comparable_range_status(
    original_text: str,
    candidate_text: str,
    *,
    field_key: str,
) -> tuple[str, str] | None:
    """Compare ranges only when Part A/B test conditions are both present and equivalent."""
    original_condition = engineering_test_condition(original_text)
    candidate_condition = engineering_test_condition(candidate_text)
    original_has = original_condition != "Not stated"
    candidate_has = candidate_condition != "Not stated"
    if original_has != candidate_has:
        return (
            "Needs data",
            (
                "Part A and Part B do not both state comparable test conditions for this "
                f"range (Part A: {original_condition}; Part B: {candidate_condition})."
            ),
        )
    if original_has and candidate_has:
        if _normalize_condition_token(original_condition) != _normalize_condition_token(
            candidate_condition
        ):
            return (
                "Needs data",
                (
                    "The stated test conditions differ for this range "
                    f"(Part A: {original_condition}; Part B: {candidate_condition}), "
                    "so the spans are not confirmed as comparable."
                ),
            )

    # Preserve temperature/test qualifiers in the stored values; only strip
    # class-only labels before parsing the numeric span endpoints.
    original_clean = _strip_class_only_parentheticals(original_text)
    candidate_clean = _strip_class_only_parentheticals(candidate_text)
    if original_clean and candidate_clean and original_clean.casefold() == candidate_clean.casefold():
        return (
            "Match",
            "The ranges match after equivalent notation was established from both sources"
            + (
                f" under matching conditions ({original_condition})."
                if original_has
                else "."
            ),
        )
    covered = supply_range_finding(original_clean or original_text, candidate_clean or candidate_text)
    if covered is None:
        return None
    status, note = covered
    if status == "Needs review":
        # Core compare statuses stay Match / Different / Needs data.
        return "Needs data", note
    if status == "Match" and field_key in {"temperature_range", "storage_temperature"}:
        return (
            "Match",
            "The temperature ranges match after equivalent notation was established "
            "from both sources"
            + (
                f" under matching conditions ({original_condition})."
                if original_has
                else "."
            ),
        )
    return status, note


def _condition_label(text: object) -> str:
    """Backward-compatible alias for classify_value_condition (empty when unknown)."""
    label = classify_value_condition(text)
    return "" if label == "unknown" else label


def bias_condition_finding(
    original: object,
    candidate: object,
    *,
    design_limit: object = None,
) -> tuple[str, str] | None:
    """A higher bias current is a review item unless it breaks an explicit design limit."""
    original_text = str(original or "").strip()
    candidate_text = str(candidate or "").strip()
    original_value, _original_unit = parse_numeric_with_unit(original_text, preferred_unit="nA")
    candidate_value, _candidate_unit = parse_numeric_with_unit(candidate_text, preferred_unit="nA")
    if original_value is None or candidate_value is None:
        return None
    if abs(candidate_value - original_value) <= max(abs(original_value), abs(candidate_value), 1e-30) * 0.02:
        return None
    original_condition = classify_value_condition(original_text)
    candidate_condition = classify_value_condition(candidate_text)
    if (
        original_condition != "unknown"
        and candidate_condition != "unknown"
        and original_condition != candidate_condition
    ):
        condition = (
            f"The original value is labeled {original_condition} and the candidate value is labeled "
            f"{candidate_condition}, so the conditions are not comparable."
        )
    elif original_condition != "unknown" and original_condition == candidate_condition:
        condition = f"Both values are labeled {original_condition}."
    else:
        condition = (
            "The supplier records do not state whether these are typical, minimum, maximum, "
            "or guaranteed values, so the conditions are not confirmed to be comparable."
        )
    if candidate_value <= original_value:
        return (
            "Needs review",
            f"The candidate input bias is lower than the retrieved original value. {condition}",
        )
    limit_value = None
    limit_text = str(design_limit or "").strip()
    if limit_text and limit_text.casefold() not in {"none", "nan"}:
        limit_value, _limit_unit = parse_numeric_with_unit(limit_text, preferred_unit="A")
    if limit_value is not None and candidate_value > limit_value + 1e-15:
        return (
            "Different",
            "The candidate input bias exceeds the explicit design limit "
            f"({limit_text}). {condition}",
        )
    return (
        "Needs review",
        "The candidate has higher input bias than the retrieved original value. "
        f"{condition} This is not a confirmed design-limit conflict.",
    )


def engineering_confidence_from_rows(
    rows: list[dict[str, Any]],
    *,
    required_keys: set[str] | None = None,
    requires_pinout_for_dropin: bool = False,
) -> dict[str, Any]:
    """Score engineering completeness with required-field awareness."""
    matches = differences = needs_data = listing_agreements = 0
    required_matches = required_missing = required_diff = 0
    pinout_status = ""
    for row in rows or []:
        status = str(row.get("Status") or "")
        key = str(row.get("Key") or "")
        label = str(row.get("Attribute") or "")
        if status == "Match":
            matches += 1
        elif status == "Listing agreement" or "listing agreement" in status.casefold():
            # Catalog agreement stays visible but never counts as engineering Match.
            listing_agreements += 1
        elif status in {"Different", "Conflicting"}:
            differences += 1
        else:
            needs_data += 1
        is_required = bool(row.get("Required")) or (required_keys and key in required_keys)
        if is_required:
            if status == "Match":
                required_matches += 1
            elif status == "Different":
                required_diff += 1
            else:
                # Listing agreement and Needs data are not engineering-verified.
                required_missing += 1
        if "pinout" in label.casefold() or key == "pinout":
            pinout_status = status

    compared = matches + differences + needs_data + listing_agreements
    if differences > 0 or required_diff > 0:
        status = "conflicts documented"
    elif compared == 0:
        status = "incomplete"
    elif needs_data == 0 and listing_agreements == 0 and matches > 0:
        status = "complete"
    elif required_missing >= 2 or (requires_pinout_for_dropin and pinout_status != "Match"):
        status = "incomplete"
    elif matches <= 1 and (needs_data + listing_agreements) >= 5:
        status = "incomplete"
    elif matches >= max(1, compared - 1) and listing_agreements == 0:
        status = "substantial"
    else:
        status = "partial"

    required_total = required_matches + required_diff + required_missing
    if compared == 0:
        confidence = 30
    elif differences > 0 or required_diff > 0:
        # Material differences stay below catalog-listing incompleteness bands.
        # Listing agreement never inflates Match KPIs; a Different rating must
        # not outscore an otherwise-aligned listing-only comparison.
        confidence = max(5, 20 - differences * 8 - required_diff * 10)
    elif required_total > 0:
        # Required-family coverage drives engineering confidence. Optional
        # Needs data remains visible in the matrix but does not collapse a
        # complete required-attribute match (e.g. Cap C/V/tolerance/dielectric).
        req_coverage = required_matches / required_total
        confidence = round(42 + req_coverage * 50)
        if required_missing == 0 and required_diff == 0:
            confidence = min(95, confidence + 8)
            if status == "incomplete" and not (
                requires_pinout_for_dropin and pinout_status != "Match"
            ):
                status = "substantial" if needs_data else "complete"
        else:
            confidence = min(confidence, max(15, 58 - required_missing * 12))
        if requires_pinout_for_dropin and pinout_status != "Match":
            confidence = min(confidence, 45)
            status = "incomplete"
    else:
        coverage = matches / compared
        confidence = round(30 + coverage * 55)
        if needs_data <= 1 and differences == 0:
            confidence = min(95, confidence + 8)

    confidence = max(0, min(100, int(confidence)))
    # Preserve internal Match/Different counts; wording stays provenance-honest.
    summary = (
        f"Engineering evidence: {status} — {matches} parametric "
        f"{'match' if matches == 1 else 'matches'}, "
        f"{needs_data} {'field' if needs_data == 1 else 'fields'} need verification"
    )
    if listing_agreements:
        summary += (
            f"; {listing_agreements} catalog "
            f"{'agreement' if listing_agreements == 1 else 'agreements'} "
            "(Catalog values agree — fit unverified)"
        )
    if required_missing:
        summary += f"; {required_missing} required family fields lack data"
    if requires_pinout_for_dropin and pinout_status != "Match":
        summary += "; pinout/footprint confirmation required before drop-in readiness"

    return {
        "engineering_evidence_status": status,
        "engineering_evidence_summary": summary,
        "engineering_coverage_percent": round((matches / compared) * 100) if compared else 0,
        "engineering_comparison_confidence": confidence,
        "matches": matches,
        "differences": differences,
        "needs_data": needs_data,
        "listing_agreements": listing_agreements,
        "compared_fields": compared,
        "required_matches": required_matches,
        "required_missing": required_missing,
        "required_differences": required_diff,
    }
