# Operations

## Health and model smoke tests

```bash
make check
./scripts/test_models.sh
GOVERNOR_BASE_URL=http://127.0.0.1:20140 ./scripts/test_models.sh
GOVERNOR_SMOKE_BASE_URL=http://127.0.0.1:14407/v1 ./scripts/smoke.sh
curl -fsS http://127.0.0.1:14407/healthz
curl -fsS http://127.0.0.1:14407/v1/models | jq
```

## One-time setup (latitude)

```bash
# Postgres
sudo -u postgres psql -c "CREATE ROLE governor LOGIN PASSWORD '<pw>';"
sudo -u postgres psql -c "CREATE DATABASE governor OWNER governor;"
# Redis: Governor uses DB index 3; no setup needed
```

Make sure zidan can reach latitude:5432 and :6379 (ufw/pg_hba.conf).

## Deploy (zidan)

```bash
git clone <repo> ~/governor && cd ~/governor
cp .env.example .env && $EDITOR .env      # upstream key, DSNs
docker compose up -d --build
uv run alembic upgrade head               # after P1-T5
curl -s http://zidan:20140/v1/models | jq
```

## Point clients at it

- Base URL `http://zidan:20140/v1`; public models are `coder`, `coder-high`, `vision`,
  `text2image`, `systemone`, `agent`, `research`, `long-context`, `reasoning`, and `document`
- Kilo Code / Cline: OpenAI-compatible provider
- GitHub Copilot (VS Code): add as a custom OpenAI-compatible model provider ("Bring your
  own model")

## Operations dashboard

Open `http://zidan:20140/governor/ui` for live KPIs, request activity, model-health
distribution, routing leaders, Redis state, and upstream catalog counts. The page polls
Governor admin and Prometheus endpoints every 30 seconds and requires no build step.
Use the sidebar to open dedicated views:

- **Models**: searchable/rankable chat pool with health, priors, capabilities, probes, and ban controls
- **Routes**: recent route decisions with ordered upstream attempt timelines (memory + durable)
- **Decisions**: System One/heuristic decision aggregates, source/task/complexity/cache/timeout evidence, and per-route decision pipeline traces
- **Scoring**: task rankings combine static priors, request outcomes, probe reliability, eval results, and latency; Postgres/Redis failure falls back safely
- **Requests**: filterable memory/durable request history with route IDs and outcome details
- **Metrics**: Prometheus-backed request, fallback, TTFT, and model-state metric breakdown
- **Routes**: System One decision source, task type, complexity, cache/duration, chain attempts, and score source
- **Chat**: test `coder`, `coder-high`, `vision`, `text2image`, `systemone`, `agent`, `research`, `long-context`, `reasoning`, and `document`; image profiles
  show generated previews and System One profiles expose JSON questions. The response panel
  shows the actual upstream 9Router model, route ID, fallbacks, and routing reason
- **Settings**: read-only server, upstream, routing, health, decision, and profile configuration

## Day-to-day

| Need | Command |
|---|---|
| Why did it pick X? | `curl zidan:20140/governor/routes/<x-governor-route-id>` |
| Current ranking | `curl 'zidan:20140/governor/models?profile=coder' \| jq` |
| Ban a bad model | `curl -XPOST zidan:20140/governor/models/<id>/ban -d '{"reason":"..."}'` |
| Force a probe | `curl -XPOST zidan:20140/governor/probe/<id>?full=1` |
| Refresh test snapshot | `make snapshot` (then fix pinned counts in test_catalog.py) |
| Logs | `docker logs -f governor` |
