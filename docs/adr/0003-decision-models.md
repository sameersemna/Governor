# ADR-0003: System One decision models via 9Router, never blocking

Status: accepted (wire format pending P2-T1) · 2026-11-26

## Context
Jev (TypeSafe) and Clef are "System One" models: they answer typed questions with
probabilities instead of generating text — a good fit for routing and quality gates. 9Router
lists `oc/jev-1.13-free`, `openrouter/typesafe/jev-1.13`, `ollama/clef*`,
`cf/@cf/cloudflare/clef-flash`. How 9Router exposes them (chat-completions vs native
Decisions API passthrough) is not yet verified.

## Decision
- Decision models answer **only** typed questions (task_type, complexity, draft-ok?).
  Deterministic code maps answers to routes.
- Called through 9Router with a chain and a total budget (`decision.timeout_ms`, 1.2 s),
  cached by prompt hash.
- On any failure: `heuristic_decide`. Routing never waits longer than the budget.
- Request features override answers where they are certain (tools ⇒ agentic, images ⇒
  vision_*).

## Consequences
The system works with zero decision models available (heuristics), and gets better when
they are. The Decider MCP project's provider abstraction can be reused here if it fits.
