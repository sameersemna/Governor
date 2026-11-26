# ADR-0005: No fallback after the first streamed byte

Status: accepted · 2026-11-26

## Context
Coding agents stream. Once tokens have reached the client, switching models would splice
two different answers together.

## Decision
- Fallback is allowed only until the first byte is sent. A TTFT deadline
  (`routing.ttft_deadline_s`) turns a hung model into a fallback.
- If a stream breaks after the first byte, Governor forwards an error event, records a
  PROTOCOL failure for the model, and ends the response. The client retries; client-retry
  detection then counts against that model's quality.
- Patterns that need the whole answer first (cascade, critique) run non-streamed upstream
  and replay the final answer as SSE when the client asked for streaming.

## Consequences
Higher TTFT for coder-high when it cascades. Acceptable: that profile trades latency for
quality.
