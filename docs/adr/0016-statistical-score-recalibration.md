# ADR-0016: Statistical score recalibration

Status: accepted · 2026-11-28

## Context

Governor routing scores combine static priors with live request, probe and eval evidence.
The scores need evidence counts and confidence, and policy/prior changes must remain
versioned so ranking changes can be audited.

## Decision

- Recompute quality, reliability, latency and cost at the configured interval.
- Add aggregate observation count and bounded confidence metadata to each score.
- Confidence starts at zero for no evidence and rises toward one as evidence reaches
  `scoring.recalibration_min_samples`.
- Static priors and weighted policy components are identified by explicit prior and policy
  versions from configuration.
- No-history evidence never overrides the static-prior fallback; Redis/Postgres/score
  publication failures remain off the live request path.

## Consequences

The admin API and snapshots can explain ranking evidence and compare policy generations.
Silent objective changes are avoided, while low-evidence models remain visibly uncertain.
