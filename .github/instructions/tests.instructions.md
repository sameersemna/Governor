---
applyTo: "tests/**/*.py"
---
- pytest + pytest-asyncio in auto mode: write `async def test_...` directly, no decorator.
- Use the `fake_upstream` fixture and `httpx.ASGITransport(app=fake_upstream.app)` to drive
  Governor end to end. Script behaviours with `Behaviour.ok/status/slow/tool_call/garbage/
  cut_stream`. Assert on `fake_upstream.calls` to verify which models were tried, in order.
- Use the `catalog` fixture (real 625-model snapshot) rather than hand-built model lists when
  testing selection/scoring.
- Time-dependent logic: pass explicit `now` values; never `sleep` to wait for state changes.
- Redis: `fakeredis.aioredis.FakeRedis`. Postgres tests: mark `@pytest.mark.postgres` and skip
  unless `GOVERNOR_TEST_DATABASE_URL` is set.
- One behaviour per test, descriptive names: `test_429_puts_model_in_cooldown_until_retry_after`.
