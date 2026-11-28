# ADR-0017: Price, quota and paid-spend policy

Status: accepted · 2026-11-28

## Context

Paid model routing cannot claim real cost accuracy from provider-prefix assumptions.
Account quotas and spend ceilings vary by account and billing contract.

## Decision

- Per-model input/output USD rates are accepted only through verified imports and carry
  source and verification age. Incomplete, stale or absent rates remain unknown.
- Account quota imports carry provider, remaining, limit, reset and verification age.
- Daily paid spend defaults to zero and requires explicit human approval plus a positive
  daily cap. Estimated request cost is reserved before a paid upstream call.
- Paid routes outside budget are replaced by a ranked free chat fallback or rejected with
  `paid_spend_cap`; the live response must never silently override an account policy.
- Price, quota, cap and usage metadata are persisted in PostgreSQL and excluded from logs
  and route labels except for aggregate status.

## Consequences

Governor can become billing-aware without inventing real prices or bypassing account limits.
Unknown metadata remains conservative and paid spending is auditable and reversible.
