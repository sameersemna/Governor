# Copilot instructions for Governor

Follow `AGENTS.md` at the repo root — it is the full contract. The short version:

- Governor is an OpenAI-compatible routing service over 9Router. It exposes `coder`,
  `coder-high` and `vision` and picks the best working upstream model per request.
- Work strictly task-by-task from `docs/ROADMAP.md` (IDs like `P1-T3`). Tick the checkbox
  when done.
- `make check` (ruff + mypy --strict + pytest) must pass before you call a task done. Run it
  in the terminal; don't assume.
- Unit tests use `tests/fakes/fake_upstream.py`. Never call the real 9Router from tests
  unless marked `@pytest.mark.live`.
- Pure logic takes `now: float` instead of reading the clock. Config values come from
  `config/governor.yaml` via `governor.config`, never hard-coded.
- Never route to models whose catalog class is not `chat`. Never fall back after the first
  streamed byte. Never let Postgres/Redis/decision-model failure fail a client request.
- Keep `docs/` in sync with behaviour; add an ADR in `docs/adr/` for new design decisions.
- If something is listed under "Open questions" in ROADMAP.md, leave `TODO(question):` and
  ask instead of guessing.
