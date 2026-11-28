# ADR-0011: Configuration validation and publication

Status: accepted · 2026-11-28

## Context

Governor configuration contains routing weights, thresholds, catalog rules, profile
requirements, decision chains and storage policy. Publishing invalid configuration at runtime
could remove eligible models, create fallback cycles or change behavior silently.

## Decision

- Provide a pure cross-field validator for catalog regexes, profile weight sums, routing
  thresholds, health thresholds, decision chains and configured priors.
- Expose current-config and proposed-config validation through admin endpoints.
- Publish proposed YAML only after all schema and cross-field checks pass.
- Preserve the prior configuration as last-known-good state and increment a publication
  version for every successful publication.
- Provide a CLI validator for local and CI use.

## Consequences

Invalid configurations are rejected before replacing live state. Valid configuration remains
available through the existing process and can be replaced atomically for request-path
readers. Scheduler objects that captured the prior process-wide config may require an explicit
reload mechanism; P4-T13 will complete that lifecycle.
