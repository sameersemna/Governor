# ADR-0008: Capability pseudo-model profiles

Status: accepted · 2026-11-28

## Context

9Router publishes declared capability metadata for a large number of chat models:
tools, search, reasoning, PDF support, and context-window size. Governor already exposes
virtual profiles and can filter concrete chat entries before health-aware selection.

Users need stable public names for task families rather than provider-qualified upstream
IDs. The initial ranked proposals were `agent`, `research`, `long-context`, `reasoning`,
and `document`.

## Decision

- Add `agent`, `research`, `long-context`, `reasoning`, and `document` to the public
  `/v1/models` profile list.
- Implement them with typed `ProfileConfig.requires` fields:
  - `agent`: `tools=true`
  - `research`: `search=true`
  - `long-context`: `min_context=1048576`
  - `reasoning`: `reasoning=true`
  - `document`: `pdf=true`
- Keep these profiles on concrete `chat` catalog entries and exclude paid and special,
  combo, router, alias, preset, batch, and decision entries.
- Apply static capability filtering in `catalog.candidates_for`, `router.select`, and
  forced/canary model validation so the public policy is not bypassed by an explicit
  upstream-model override.
- Expose the profiles in the Chat dropdown with profile-specific hints and placeholders.
- Use profile-specific priors and weights from `config/governor.yaml`; do not hard-code
  thresholds or model lists in routing logic.

## Consequences

Clients get five additional stable OpenAI-compatible model names. Each name has an
observable capability contract and remains eligible for Governor health, scoring,
fallback, session pinning, and Prometheus telemetry. Declared capabilities remain
subject to live health and capability verification; candidate metadata is not a
runtime success guarantee.
