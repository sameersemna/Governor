---
applyTo: "**/*.py"
---
- Python 3.12, `from __future__ import annotations` at the top of every module.
- Full type hints; code must pass `mypy --strict`. Prefer `dataclass(frozen=True)` for value
  objects and Pydantic models for anything parsed from JSON/YAML.
- Async I/O only (httpx.AsyncClient, redis.asyncio, SQLAlchemy async). No `requests`, no
  blocking sleeps in async code.
- Pure functions for decision logic; inject `now: float` and config objects as parameters.
- Every outbound call has an explicit timeout. Every background loop catches and logs
  exceptions so one failure can't kill the scheduler.
- Use `governor.errors.classify_status / classify_exception` for every upstream failure; do
  not invent parallel error taxonomies.
- Log with structlog: `log.info("route.selected", route_id=..., model=..., reason=...)`.
  Never log API keys or raw prompt text (log length + sha256 prefix instead).
- Line length 100, ruff-formatted.
