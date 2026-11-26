# ADR-0001: Python 3.12 + FastAPI

Status: accepted · 2026-11-26

## Context
Governor is an I/O-bound proxy. Its own overhead (milliseconds) is negligible next to LLM
latency (seconds). The hard parts are ranking logic, evals (running generated Python in a
sandbox), decision-model SDKs and fast iteration with coding agents.

## Decision
Python 3.12, FastAPI, httpx async, Pydantic v2, uv. mypy strict + ruff as the quality gate.

## Alternatives
- **Go** (Bifrost-style): faster and smaller, but eval tooling, tokenisers and decision-model
  SDKs are Python-first; overhead gain is irrelevant at this scale.
- **TypeScript/Node** (same as 9Router): good streaming story, weaker eval/sandbox story.

## Consequences
Single process with asyncio. If Governor ever needs > ~500 RPS, revisit (it won't for a
homelab).
