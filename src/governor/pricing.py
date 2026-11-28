"""P4-T12 verified price, quota and spend-cap primitives."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    model_id: str
    input_usd_per_million: float
    output_usd_per_million: float
    source: str
    verified_at: float


@dataclass(frozen=True)
class AccountQuota:
    provider: str
    remaining: float
    limit: float
    reset_at: float
    source: str
    verified_at: float


@dataclass(frozen=True)
class SpendCap:
    daily_usd: float
    approved: bool
    approved_by: str


@dataclass(frozen=True)
class SpendUsage:
    day: str
    usd: float


def price_is_fresh(
    price: ModelPrice,
    *,
    now: float,
    max_age_s: float,
) -> bool:
    if not price.model_id or not price.source:
        return False
    if price.input_usd_per_million < 0 or price.output_usd_per_million < 0:
        return False
    if price.verified_at <= 0 or now - price.verified_at < 0:
        return False
    return now - price.verified_at <= max(0.0, max_age_s)


def quota_is_fresh(
    quota: AccountQuota,
    *,
    now: float,
    max_age_s: float,
) -> bool:
    if not quota.provider or not quota.source:
        return False
    if quota.remaining < 0 or quota.limit < 0:
        return False
    if quota.verified_at <= 0 or now - quota.verified_at < 0:
        return False
    return now - quota.verified_at <= max(0.0, max_age_s)


def spend_cap_allows(
    cap: SpendCap,
    usage: SpendUsage,
    *,
    increment_usd: float,
) -> bool:
    if not cap.approved or not cap.approved_by:
        return False
    if cap.daily_usd <= 0:
        return False
    if increment_usd < 0 or usage.usd < 0:
        return False
    return usage.usd + increment_usd <= cap.daily_usd


def estimate_paid_request_usd(
    price: ModelPrice,
    *,
    input_tokens: int,
    output_tokens: int,
) -> float:
    bounded_input = max(0, input_tokens)
    bounded_output = max(0, output_tokens)
    return round(
        bounded_input * price.input_usd_per_million / 1_000_000
        + bounded_output * price.output_usd_per_million / 1_000_000,
        8,
    )
