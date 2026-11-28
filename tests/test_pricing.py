"""P4-T12 price, quota and paid-spend guard tests."""

from __future__ import annotations

from governor.pricing import (
    AccountQuota,
    ModelPrice,
    SpendCap,
    SpendUsage,
    estimate_paid_request_usd,
    price_is_fresh,
    quota_is_fresh,
    spend_cap_allows,
)


def test_complete_price_is_fresh_and_incomplete_price_is_not() -> None:
    complete = ModelPrice(
        model_id="cl/known",
        input_usd_per_million=3.0,
        output_usd_per_million=15.0,
        source="verified-import",
        verified_at=900.0,
    )
    stale = ModelPrice(
        model_id="cl/stale",
        input_usd_per_million=3.0,
        output_usd_per_million=15.0,
        source="verified-import",
        verified_at=0.0,
    )

    assert price_is_fresh(complete, now=1000.0, max_age_s=3600) is True
    assert price_is_fresh(stale, now=1000.0, max_age_s=500) is False


def test_quota_metadata_uses_remaining_limit_reset_and_age() -> None:
    fresh = AccountQuota(
        provider="anthropic",
        remaining=12,
        limit=100,
        reset_at=2000.0,
        source="quota-import",
        verified_at=900.0,
    )
    stale = AccountQuota(
        provider="anthropic",
        remaining=12,
        limit=100,
        reset_at=2000.0,
        source="quota-import",
        verified_at=0.0,
    )

    assert quota_is_fresh(fresh, now=1000.0, max_age_s=3600) is True
    assert quota_is_fresh(stale, now=1000.0, max_age_s=500) is False


def test_paid_spend_cap_requires_approval_and_remaining_budget() -> None:
    cap = SpendCap(daily_usd=1.0, approved=True, approved_by="operator")
    usage = SpendUsage(day="2026-11-28", usd=0.75)

    assert spend_cap_allows(cap, usage, increment_usd=0.20) is True
    assert spend_cap_allows(cap, usage, increment_usd=0.26) is False
    assert (
        spend_cap_allows(
            SpendCap(daily_usd=1.0, approved=False, approved_by=""),
            usage,
            increment_usd=0.20,
        )
        is False
    )


def test_paid_request_estimate_uses_verified_input_and_output_rates() -> None:
    price = ModelPrice(
        model_id="cl/known",
        input_usd_per_million=3.0,
        output_usd_per_million=15.0,
        source="verified-import",
        verified_at=900.0,
    )

    estimate = estimate_paid_request_usd(
        price,
        input_tokens=1000,
        output_tokens=100,
    )

    assert estimate == 0.0045
