# ADR-0018: Self-healing profile controls

Status: accepted · 2026-11-28

## Context

Production routing needs bounded service and profile controls that can stop traffic
without discarding the last-known-good configuration or failing the client through
infrastructure dependence.

## Decision

- Maintenance and kill-switch states are process-wide policy controls; maintenance
  blocks every new request and kill-switch takes precedence.
- Public profiles can be disabled individually up to a configured maximum.
- Control changes are checked before catalog/routing/decision work and return explicit
  503 policy blocks.
- Rollback restores the last successfully published configuration and clears runtime
  disables. A configured cooldown prevents rapid repeated rollback.
- Profile-control state remains separate from upstream health and catalog quarantine.

## Consequences

Operators can isolate bad profiles or stop traffic safely while preserving prior
configuration. Bounded rollback avoids uncontrolled oscillation and remains auditable.
