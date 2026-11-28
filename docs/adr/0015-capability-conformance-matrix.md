# ADR-0015: Capability conformance matrix

Status: accepted · 2026-11-28

## Context

9Router declares rich capabilities, but declaration is not runtime conformance. Governor
already records verified tools and vision; the remaining capabilities need the same explicit
supported/unsupported/declared/unknown distinction.

## Decision

- Add verified fields for search, reasoning, PDF, image output, audio input and video input.
- Expose a capability conformance matrix for the model pool and one model.
- Keep declared metadata separate from verified status.
- Treat unverified capabilities as declared or unknown, never as proven support.
- Preserve existing tool/vision selection behavior while expanding future conformance checks.

## Consequences

The admin API and model details can distinguish catalog claims from verified behavior.
Routing may continue using declared capabilities for compatibility, but conformance evidence
is visible and can gate future verified-only profiles.
