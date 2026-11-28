# ADR-0020: Realtime UI controls

Status: accepted · 2026-11-28

## Context

The operations UI needs current health, route, experiment and replay state without turning
every view into independent polling loops. Policy-gated mutations also require explicit
operator confirmation.

## Decision

- Provide an authenticated Server-Sent Events snapshot stream at
  `/governor/events/stream`.
- Snapshot content includes catalog/exclusion/quarantine health counters, route and replay
  counts, experiment state and profile control state.
- The browser keeps a bounded EventSource and refreshes only the relevant dashboard sections
  on snapshot events.
- Destructive or consequential controls, including kill-switch, rollback, canary approval,
  revoke and profile disable, require browser confirmation before mutation.
- SSE is advisory UI transport only; DB/Redis failures never block the client request path.

## Consequences

Operators receive near-real-time state with a simple HTTP/SSE contract and no WebSocket
dependency. Policy mutations remain explicit and can be audited by existing action endpoints.
