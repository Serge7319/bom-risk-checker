"""Offline checks for the Option B catalog and entitlement versioning."""
import os
from unittest.mock import patch

from src.plans import apply_legacy_paid_limits, apply_option_b_capacity, get_plan, validate_bom_against_plan


def test_prices_and_limits():
    for name, price, analyses, parts, monitoring in (
        ("Starter", "$39/mo", 5, 100, 0),
        ("Professional", "$149/mo", 30, 500, 2500),
        ("Business", "$399/mo", 100, 1000, 10000),
    ):
        plan = get_plan(name)
        assert (plan["price"], plan["monthly_bom_limit"], plan["max_parts_per_bom"],
                plan["monitored_parts_limit"]) == (price, analyses, parts, monitoring)
    assert get_plan("Professional")["api_calls_per_month"] == 10000
    assert get_plan("Business")["api_calls_per_month"] == 50000


def test_capacity_gate_and_size_validation():
    with patch.dict(os.environ, {"CADIVOR_OPTION_B_VALIDATED_BOM_PARTS": "300"}):
        plan = apply_option_b_capacity(get_plan("Business"))
        assert plan["max_parts_per_bom"] == 300
        assert validate_bom_against_plan([None] * 300, plan, 0)[0]
        assert not validate_bom_against_plan([None] * 301, plan, 0)[0]
    with patch.dict(os.environ, {"CADIVOR_OPTION_B_VALIDATED_BOM_PARTS": "1000"}):
        assert apply_option_b_capacity(get_plan("Professional"))["max_parts_per_bom"] == 500
        assert apply_option_b_capacity(get_plan("Business"))["max_parts_per_bom"] == 1000
    with patch.dict(os.environ, {"CADIVOR_OPTION_B_VALIDATED_BOM_PARTS": "invalid"}):
        assert apply_option_b_capacity(get_plan("Business"))["max_parts_per_bom"] == 300


def test_legacy_subscriptions_keep_original_limits():
    starter = apply_legacy_paid_limits("Starter", get_plan("Starter"))
    pro = apply_legacy_paid_limits("Professional", get_plan("Professional"))
    business = apply_legacy_paid_limits("Business", get_plan("Business"))
    assert starter["monthly_bom_limit"] == 10
    assert pro["monthly_bom_limit"] is None and pro["max_parts_per_bom"] is None
    assert business["monitored_parts_limit"] is None and business["api_calls_per_month"] is None


def test_new_plan_version_is_required_for_new_limits():
    from apps.api.plan_limits import effective_plan

    assert effective_plan({"plan": "Business"})["monitored_parts_limit"] is None
    assert effective_plan({"plan": "Business", "pricing_version": "option_b"})["monitored_parts_limit"] == 10000
    assert effective_plan({"plan": "Starter"})["monthly_bom_limit"] == 10
    assert effective_plan({"plan": "Starter", "pricing_version": "option_b"})["monthly_bom_limit"] == 5
