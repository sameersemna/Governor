# AGENTS.md — working on Governor

Read this before every task. It is the contract for any coding agent (GitHub Copilot agent
mode / coding agent, Claude Code, Kilo Code) working in this repo.

## What Governor is

An OpenAI-compatible service that sits on top of 9Router (`http://zidan:20122/v1`), reads
its ~625 upstream models, keeps a live ranking of which ones work and how well, and serves
its own `/v1` with three virtual models: `coder`, `coder-high`, `vision`. For each request
it picks (or combines) the best available upstream model. Think "self-hosted Copilot Fusion
over a flaky free-tier pool".

Start with: `docs/ARCHITECTURE.md` → `docs/ROUTING.md` → `docs/ROADMAP.md`.

## Ground rules

1. **One roadmap task at a time.** Tasks are `P<phase>-T<n>` in `docs/ROADMAP.md`. Do not
   start the next one until the current one passes `make check` and its acceptance criteria.
   Tick the checkbox in ROADMAP.md as part of the same change.
2. **`make check` must pass** (ruff format + ruff lint + mypy --strict + pytest). Never
   disable a lint rule, add `# type: ignore` without a reason comment, or skip a test to get
   green.
3. **Tests first-class.** Every behaviour change ships with tests. Use the fake upstream
   (`tests/fakes/fake_upstream.py`) — never hit the real 9Router in unit tests. Real-network
   tests must be marked `@pytest.mark.live` (skipped by default).
4. **Don't break the request path.** Anything that can be slow or fail (DB writes, decision
   model, probes, score recompute) is either async-off-path or has a hard timeout and a
   fallback. A request must never fail because Postgres, Redis or a decision model is down —
   degrade to in-memory/heuristics and log it.
5. **No mid-stream fallback.** Once the first byte is sent to the client, the chosen model
   owns the response. Fallback happens only before the first byte (ADR-0005).
6. **Never route to non-`chat` catalog classes** (combos, auto-routers, aliases, presets,
   batch, special). Decision models are only used by the decision client (ADR-0004).
7. **Protect free-tier quota.** Probes are tiny (`max_tokens: 1`) and rate-limited by config.
   Do not add new background traffic without a config knob and a default that is gentle.
8. **Config over code.** Thresholds, weights, model lists, intervals live in
   `config/governor.yaml` and are typed in `governor/config.py`. No magic numbers in logic.
9. **Secrets only from env** (`Secrets` in config.py). Never log API keys or full prompts;
   log prompt hashes and lengths.
10. **Keep docs true.** If you change behaviour described in `docs/`, update the doc in the
    same change. If you make a design decision not covered by an ADR, add one in
    `docs/adr/` (copy the format of existing ADRs).
11. **Ask, don't guess, on open questions** listed in `docs/ROADMAP.md#open-questions`.
    Leave a `TODO(question):` and move on rather than inventing an answer.

## Stack

Python 3.12 · FastAPI · httpx (async) · Pydantic v2 · SQLAlchemy 2 async + asyncpg ·
Alembic · redis-py asyncio · APScheduler 3 · prometheus-client · structlog · uv.
Tests: pytest, pytest-asyncio (auto mode), respx, fakeredis, asgi-lifespan.

## Layout

```
config/governor.yaml        all behaviour config (typed by governor/config.py)
src/governor/
  config.py                 config + secrets loading
  catalog.py                parse/classify 9Router /v1/models (pure, tested)
  errors.py                 upstream failure classification (pure, tested)
  health.py                 per-model health state machine
  upstream.py               httpx client for 9Router
  probes.py                 liveness + capability probes
  telemetry.py              request_log writer + Prometheus metrics
  router/                   features, decision, scoring, select, patterns
  api/                      openai.py (/v1), admin.py (/governor/*)
  db/                       SQLAlchemy models, session, repositories
  evals/                    eval runner (P3)
  main.py                   app factory (create_app) + entrypoint
tests/
  fakes/fake_upstream.py    scriptable fake 9Router (ok/429/5xx/slow/garbage/cut stream)
  fixtures/9router_models.json   real snapshot of 9Router /v1/models (625 models)
evals/                      verifiable eval tasks (YAML) + assets
migrations/0001_init.sql    reference schema (becomes Alembic rev in P1-T5)
scripts/                    snapshot_models.py, probe_decision_model.py
docs/                       architecture, routing, data model, API, roadmap, ADRs
```

## Conventions

- `from __future__ import annotations` in every module; full type hints; mypy strict.
- Pure logic (catalog, errors, health transitions, scoring, selection) has **no I/O** and
  takes `now: float` as a parameter instead of calling `time.time()` — makes tests exact.
- I/O lives behind small classes injected via `create_app(...)` so tests can swap them
  (`upstream_transport=httpx.ASGITransport(app=fake.app)`, fakeredis, sqlite is NOT a
  substitute for Postgres — DB tests use a `postgres` marker and are skipped without
  `GOVERNOR_TEST_DATABASE_URL`).
- Async everywhere on the request path. No blocking calls in handlers.
- Logging: structlog, one event per routing decision with `route_id`.
- Small commits with conventional prefixes: `feat(router): ...`, `fix(health): ...`,
  `test: ...`, `docs: ...`.
