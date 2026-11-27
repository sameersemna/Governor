# ADR-0004: Route only to concrete chat models

Status: accepted · 2026-11-26

## Context
9Router's list mixes concrete models with combos (`free-*`), auto-routers (`kimchi/auto`,
`cl/openrouter/fusion`, `kc/kilo-auto/free`, …), moving aliases (`cl/~anthropic/…-latest`),
presets, batch variants and non-chat models (guard, ASR, image, music, search).

## Decision
Only catalog class `chat` is routable. Classification rules live in `config/governor.yaml`
(`catalog.rules`), first match wins, and are pinned by tests against the real snapshot.

## Why
If Governor routes to something that routes again, it can't attribute success, failure or
latency to a model, so ranking becomes meaningless and fallbacks double up with 9Router's.

## Consequences
Combos stay available to clients that call 9Router directly. The pragmatic policy does not
route them as a last resort; concrete `chat` models remain the only routed class.
