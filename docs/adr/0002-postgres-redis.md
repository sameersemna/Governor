# ADR-0002: PostgreSQL for history, Redis for hot state

Status: accepted · 2026-11-26

## Context
Ranking needs history (time-windowed aggregates over request_log, probes, evals). The
request path needs microsecond reads of health, scores and session pins. Both databases
already run on latitude.

## Decision
- **PostgreSQL** (`governor` DB): models, probe_results, health_events, request_log,
  eval_runs/results, score_snapshots. Alembic migrations.
- **Redis** (DB 3): health hashes, score zsets, session pins, decision cache.
- The request path reads only Redis. Postgres writes are batched off-path.
- Both are optional at runtime: Redis down ⇒ in-process state; Postgres down ⇒ telemetry
  dropped with a counter. Requests keep working.

## Alternatives
- Postgres only: simpler, but adds DB round trips to every request.
- Redis only: no good way to do windowed analytics or keep eval history.
- SQLite: fine for one process but you already run Postgres with pgAdmin for inspection.
