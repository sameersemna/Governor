# ADR-0014: Scheduled live smoke

Status: accepted · 2026-11-28

## Context

Hermetic tests protect code, but they do not prove a deployed 9Router/Governor integration,
credentials, catalog, streaming or profile behavior. Live smoke tests must be opt-in and
bounded because they consume upstream quota and can incur cost.

## Decision

- Add a live E2E test marked `live` and skipped by default.
- Run it from a GitHub Actions workflow on manual dispatch and a bounded schedule.
- Require explicit live base URL and API key secrets.
- Smoke profile discovery plus representative chat/systemone/text2image behavior.
- Provide `make live-smoke` for explicit local runs.

## Consequences

Live deployments receive a scheduled real-inference check while unit/CI suites remain
hermetic. Real upstream 503/502 responses are visible as live smoke failures rather than
silently converted into unit success.
