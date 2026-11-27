# API

Base URL: `http://zidan:20140`. Auth: `Authorization: Bearer <key>` if `GOVERNOR_API_KEYS`
is set; otherwise open (LAN only).

## OpenAI-compatible

### `GET /v1/models`
Returns the configured profiles (`coder`, `coder-high`, `vision`) with `owned_by: governor`.

### `POST /v1/chat/completions`
Standard body. `model` must be a profile name (also accepted: `governor/<profile>`).
Passed through unchanged: `messages`, `tools`, `tool_choice`, `response_format`,
`temperature`, `top_p`, `max_tokens`, `stop`, `stream`, `stream_options`, `reasoning_effort`
(filtered per model support), `user`. Unknown fields are passed through.

Extra request headers (optional):

| Header | Meaning |
|---|---|
| `x-governor-session` | Explicit session id for pinning (else derived) |
| `x-governor-effort` | low/medium/high override |
| `x-governor-model` | Force a specific upstream id (debugging; still health-checked) |

Response headers:

| Header | Meaning |
|---|---|
| `x-governor-model` | Upstream model that produced the answer |
| `x-governor-route-id` | UUID; look it up at `/governor/routes/{id}` |
| `x-governor-fallbacks` | Number of models tried before success |
| `x-governor-reason` | Short reason, e.g. `pinned`, `top-score debug 0.81`, `explore` |

The `model` field in the body is rewritten to the profile name when
`server.rewrite_model_field` is true.

Errors: OpenAI error shape. `503` with `code: no_candidates` when nothing healthy fits,
including a `details` list of why (e.g. `vision: 0 healthy of 49`).

## Admin (`/governor/*`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/governor/models?profile=coder&task_type=debug` | Ranked candidates with score breakdown + health |
| GET | `/governor/models/{id}` | One model: catalog, caps (declared/verified), health, recent probes |
| POST | `/governor/models/{id}/ban` `{reason}` | EXCLUDED |
| POST | `/governor/models/{id}/unban` | back to UNKNOWN |
| POST | `/governor/probe/{id}` | Run liveness (+capability with `?full=1`) now |
| GET | `/governor/routes/{route_id}` | All legs of a request (memory or durable forensics) |
| GET | `/governor/requests` | Flattened request history from memory/durable route traces |
| GET | `/governor/decisions` | System One/heuristic aggregates and recent memory/durable traces |
| GET | `/governor/calibration` | Explicit labeled confidence/outcome calibration; no live HTTP-success labels |
| GET | `/governor/upstream` | Upstream status, catalog size/time, class counts |
| GET | `/governor/ui` | Live operations dashboard: overview, model inventory/detail, routes, requests, Prometheus metrics, Chat testing, and settings |
| GET | `/metrics` | Prometheus |
| GET | `/healthz` | Liveness of Governor itself |
