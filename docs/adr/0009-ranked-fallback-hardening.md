# ADR-0009: Ranked fallback hardening

Status: accepted · 2026-11-28

## Context

Governor pseudo-model profiles route to concrete 9Router chat or native decision models.
An upstream can fail through HTTP status, quota/cooldown, timeout, malformed JSON, protocol
failure, or an interrupted stream. Existing fallback behavior needed explicit protection
against empty HTTP-200 envelopes, post-first-byte replacement, canary single points of
failure, and bypasses in cascade/critique execution.

## Decision

- Build an ordered attempt chain of one primary and up to `routing.max_fallbacks`
  alternatives.
- Rank alternatives deterministically with provider/family diversity before fallback fill.
- Fall through on retryable status, timeout, network, malformed payload, invalid completion
  envelope, and pre-content stream failure.
- For HTTP 200 chat completions, validate `choices` plus usable text, tool calls, or image
  fields before declaring success.
- Define first-caller-visible-byte commitment as the stream fallback boundary. Never start
  another provider after commitment.
- Preserve the ranked fallback list when an experiment canary replaces the primary.
- Let cascade escalation and critique drafter/critic selection consume ranked alternatives.
- Native System One decisions remain on their configured typed-model chain and shared
  decision timeout.
- Persist each attempted model, failure class, health transition and final serving model in
  the route trace and Prometheus/request metrics.

## Consequences

Pseudo-model requests have bounded second/third/fourth-layer recovery instead of a primary-
only route or one-fallback surprise. Clients receive a 503 only after eligible attempts are
exhausted or an upstream-stream commitment rule prohibits transparent retry. Redis or
decision-model degradation does not remove the in-process fallback chain.
