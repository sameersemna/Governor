# ADR-0006: Downstream outcomes and routing experiments

Status: accepted · 2026-11-27

## Context

System One confidence and upstream transport success are not the same as downstream answer
quality. A production router needs explicit, labeled outcomes, bounded replay, and reversible
shadow/canary controls.

## Decision

- Human/eval route outcomes are submitted only through labeled outcome APIs. HTTP success,
  upstream status, and latency are not silently promoted to answer-quality labels.
- Route outcomes carry confidence, score, basis, label source, privacy class, model, profile,
  and task context. They are durable and can feed Bayesian quality and calibration evidence.
- Route outcomes may be submitted through the route-specific endpoint or the generic
  `/governor/outcomes/ingest` adapter. Both validate the same labeled-outcome envelope.
- Representative replay is bounded and manual. It runs held-out tasks against an explicit
  model set, persists eval results, and exposes queued/running/completed/timeout/canceled state.
- Replay identities are versioned by suite manifest dataset/policy, task prompts/graders,
  and selected model identities. Promotion remains blocked on held-out regression.
- Shadow mode observes static versus measured choices without changing the live primary.
- Shadow mode is text-only and tool-free: it strips tools/tool choice and external-action
  payloads, applies an allowed-profile list, TTL and hourly budget, and persists only
  candidate identity, status, latency and a result hash.
- Canary mode changes routing only for a deterministic sample after the minimum labeled
  sample threshold. An exact canary model or the measured-score sample may be used.
- Canary progression is staged and advances only after labeled samples, exposure count,
  failure-rate guardrails and explicit human approval are satisfied. Promotion and rollback
  transitions are persisted for audit.
- Canary rollback uses only labeled windowed outcomes and configured failure thresholds.
  Rollback is a runtime control and never relies on HTTP success alone.
- Replay and experiment traffic are off the normal request fallback path and remain disabled
  or at zero percent by default.

## Consequences

The system can accumulate real answer-quality evidence and show it in calibration, graph,
route, and replay views. It does not claim labels or calibration quality until evidence exists.
