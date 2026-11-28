# Data model

## PostgreSQL (durable) — on latitude, database `governor`

Reference DDL: `migrations/0001_init.sql` (becomes Alembic revision 0001 in P1-T5).

| Table | Rows | Written by | Read by |
|---|---|---|---|
| `upstreams` | one per upstream (9router) | startup | catalog |
| `models` | one per model id ever seen (never deleted; `removed_at`) | catalog refresh, capability probes, admin | select, admin |
| `probe_results` | one per probe | probes | scoring (reliability/latency), admin |
| `health_events` | one per state transition | health | admin, forensics |
| `request_log` | one per upstream leg | telemetry writer (batched) | scoring, client-retry detection |
| `route_traces` | one per client route | route trace writer (batched) | Routes, Requests, Decisions, forensics |
| `route_outcomes` | one explicit labeled outcome per route (`basis`, `label_source`, `privacy`, timestamp) | admin outcome endpoint | calibration, replay, forensics |
| `shadow_evidence` | one bounded side-effect-free candidate observation per route | shadow runner | compare live/candidate status and latency, forensics |
| `experiment_transitions` | canary/shadow/rollback approval and stage transitions | experiment controllers | audit promotion and rollback decisions |
| `model_prices` / `account_quotas` | verified USD rates and account remaining/limit/reset metadata | cost imports/admin | cost ranking, paid-spend and quota status |
| `paid_spend_usage` / `paid_spend_caps` | daily estimated paid-spend usage and human-approved cap | spend gate/admin | block paid routes outside approved budget |
| `secret_lifecycle` | secret reference/fingerprint/test/approval audit metadata only | secret lifecycle/admin | credential rotation and revoke audit |
| `eval_runs` / `eval_results` | nightly | eval runner | scoring (quality) |
| `score_snapshots` | every 15 min per profile × task_type × model (`sample_count`, `confidence`, prior/policy version) | scorer | dashboard, "why X?" |

Retention: request logs, traces, probes, health events, snapshots, outcomes, shadow evidence
and eval records are deleted by the configured per-table windows after aggregates are folded
into scores.

## Redis (hot) — on latitude, DB 3

| Key | Type | TTL | Content |
|---|---|---|---|
| `gov:health:{model_id}` | hash | none | state, consecutive_failures, until, last_ok, last_failure |
| `gov:score:{profile}:{task_type}` | zset | 10 min | model_id → total score |
| `gov:scoreparts:{profile}:{task_type}` | hash | 10 min | model_id → JSON breakdown |
| `gov:pin:{session_key}` | string | `session_pin_ttl_s` | model_id |
| `gov:decision:{hash}` | string | `decision.cache_ttl_s` | JSON Decision |
| `gov:lastreq:{session_key}` | string | 90 s | sha of last user message + route_id (client-retry detection) |
| `gov:upstream:down` | string | 30 s | set while 9Router itself is unreachable |

If Redis is unavailable Governor keeps an in-process copy of health/scores/pins (single
instance deployment makes this safe) and logs `redis.degraded`.
