# API

Base URL: `http://zidan:20140`. Auth: `Authorization: Bearer <key>` if `GOVERNOR_API_KEYS`
is set; otherwise open (LAN only).

## OpenAI-compatible

### `GET /v1/models`
Returns the configured profiles (`coder`, `coder-high`, `vision`, `text2image`,
`systemone`, `agent`, `research`, `long-context`, `reasoning`, `document`) with `owned_by: governor`.

### `POST /v1/chat/completions`
Standard body. `model` must be a profile name (also accepted: `governor/<profile>`).
Passed through unchanged: `messages`, `tools`, `tool_choice`, `response_format`,
`temperature`, `top_p`, `max_tokens`, `stop`, `stream`, `stream_options`, `reasoning_effort`
(filtered per model support), `user`. Unknown fields are passed through.

The `text2image` profile forwards image/text modalities and renders returned image URLs or
data URLs in the Chat UI. The `systemone` profile accepts a JSON `questions` object and calls
9Router's native System One endpoint; omitted questions fall back to the task/complexity
questions described in the routing decision.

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
| `x-governor-fallbacks` | Number of ranked fallback models tried before success |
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
| GET | `/governor/decisions/graph` | Real request/cache/classifier/route/upstream/outcome graph |
| GET | `/governor/calibration` | Explicit labeled confidence/outcome calibration; no live HTTP-success labels |
| GET | `/governor/scores/status` | Recomputed score evidence counts, confidence and policy/prior versions |
| POST | `/governor/pricing/import` | Import verified per-model input/output USD metadata |
| GET | `/governor/pricing/status` | Price freshness, age and verification status |
| POST | `/governor/quota/import` | Import account quota remaining/limit/reset metadata |
| GET | `/governor/quota/status` | Quota freshness and remaining capacity |
| POST | `/governor/spend/cap` | Set/human-approve a daily paid-spend cap |
| GET | `/governor/spend/status` | Daily paid-spend cap and estimated usage |
| POST | `/governor/routes/{route_id}/outcome` | Record `eval` or `verified_human` downstream outcome |
| POST | `/governor/outcomes/ingest` | Generic labeled-outcome adapter envelope with route ID, basis, label source and privacy |
| GET | `/governor/outcomes/status` | Counts of explicit outcomes by basis, label source and privacy |
| POST | `/governor/evals/replay` | Queue a bounded representative replay with suite/model/policy metadata |
| GET | `/governor/evals/replay` | List replay run status/results plus dataset, policy and suite hash |
| POST | `/governor/evals/replay/{run_id}/run` | Execute a queued replay |
| POST | `/governor/evals/replay/{run_id}/cancel` | Cancel a running replay |
| GET | `/governor/experiments` | Shadow/canary/rollback runtime state |
| POST | `/governor/experiments/canary` | Configure bounded canary holdout |
| POST | `/governor/experiments/canary/approve` | Grant explicit human promotion approval |
| POST | `/governor/experiments/canary/advance` | Advance only after labeled/exposure/failure guardrails |
| POST | `/governor/experiments/shadow` | Enable observation-only shadow mode |
| GET | `/governor/experiments/shadow/evidence` | Recent persisted off-path candidate evidence |
| GET | `/governor/control/status` | Maintenance, kill switch, disabled profiles and last-known-good state |
| POST | `/governor/control/maintenance` | Enable/disable maintenance mode |
| POST | `/governor/control/kill-switch` | Enable/disable the global kill switch |
| POST | `/governor/profiles/{profile}/disable` | Disable one public profile within policy bounds |
| POST | `/governor/profiles/{profile}/enable` | Re-enable one public profile |
| POST | `/governor/control/rollback` | Restore last-known-good configuration and profile controls |
| GET | `/governor/secrets/status` | Secret reference, fingerprint, test and lifecycle status (never raw values) |
| POST | `/governor/secrets/{name}/test` | Test a configured credential safely |
| POST | `/governor/secrets/{name}/rotate` | Approved env-reference rotation |
| POST | `/governor/secrets/{name}/revoke` | Approved secret revocation |
| POST | `/governor/secrets/{name}/rollback` | Restore the previous approved secret reference |
| GET | `/governor/events/stream` | Server-Sent Events snapshot stream for health, routes, experiments and replay |
| POST | `/governor/experiments/rollback` | Roll back routing experiments to task scores |
| GET | `/governor/upstream` | Upstream status, catalog size/time, class counts |
| GET | `/governor/ui` | Live operations dashboard: overview, model inventory/detail, routes, requests, Prometheus metrics, Chat testing, and settings |
| GET | `/metrics` | Prometheus |
| GET | `/healthz` | Liveness of Governor itself |
