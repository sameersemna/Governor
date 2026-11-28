# ADR-0012: Alert and notification automation

Status: accepted · 2026-11-28

## Context

Governor exposes Prometheus metrics and route/health state, but operators need bounded
incident detection and notification for stale catalogs, exhausted fallbacks, protocol
interruptions, decision timeouts and quarantine state.

## Decision

- Evaluate operational alerts from route, catalog and health state.
- Expose active alert status through `/governor/alerts/status`.
- Provide an optional webhook hook with a timeout and notification cooldown.
- Ship Prometheus alert rules for no-candidates, fallback exhaustion and midstream protocol
  failures.
- Keep notifications off the request path and never include raw prompts or secrets in payloads.

## Consequences

The UI and operators can see active incidents. Webhook delivery is best-effort and bounded;
storage/decision failures still degrade the request path safely. Alert delivery does not
automatically ban or promote models; remediation remains policy-gated.
