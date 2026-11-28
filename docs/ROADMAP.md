# Roadmap

Work one task at a time, in order. Each task: tests first, `make check` green, docs updated,
checkbox ticked. IDs are referenced from `TODO(Px-Ty)` comments in the code.

## Phase 0 — Foundation (done in the scaffold)

- [x] **P0-T1** Repo scaffold, config schema, `make check`, CI, Copilot harness
- [x] **P0-T2** Catalog parse/classify against the real 625-model snapshot (`catalog.py`, 30 tests)
- [x] **P0-T3** Failure classification (`errors.py`) + fake upstream + `/v1/models`, `/healthz`

## Phase 1 — Working proxy with health-aware fallback (v0.1)

Goal: point Copilot/Kilo at `http://zidan:20140/v1` model `coder` and it just works, even
when individual upstream models are down.

- [x] **P1-T1 Request features + heuristic decision** — implement `router/features.extract`
  and `router/decision.heuristic_decide`.
  *Accept:* tests for image detection (both `image_url` and `input_image` parts), tools,
  token estimate, session key stability (same system+first user msg ⇒ same key), and ≥ 10
  heuristic cases covering every TaskType.
- [x] **P1-T2 Health state machine** — implement `health.on_success/on_failure/is_routable`
  exactly per ROUTING.md §5, plus `HealthStore` (Redis hash per model, in-memory fallback).
  *Accept:* one test per table row; fakeredis store round-trip; Redis-down fallback test.
- [x] **P1-T3 Selection with static priors** — `router/select.select_route` using catalog +
  `candidates_for` + request-feature filter + health + config priors (scores = priors only
  for now) + provider-diverse fallbacks. Add per-request timeout support in `upstream.py`.
  *Accept:* on the real snapshot, `coder` never selects paid/non-chat/non-tools models;
  vision requests never pick non-vision; fallbacks prefer different providers; context
  overflow filters correctly; COOLDOWN models skipped.
- [x] **P1-T4 Single pattern: non-stream + stream with pre-first-byte fallback** —
  `upstream.stream_chat_completion` with TTFT deadline; `patterns.single`.
  *Accept (fake upstream):* 429 on primary ⇒ fallback served, primary in COOLDOWN with
  Retry-After; slow primary beyond TTFT ⇒ fallback; garbage 200 ⇒ PROTOCOL ⇒ fallback;
  `cut_stream` after first byte ⇒ client gets truncated stream + error event, NO fallback;
  all models failing ⇒ 503 `no_candidates`/`upstream_failed` with details.
- [x] **P1-T5 OpenAI endpoint + persistence** — `api/openai.py` (`POST /v1/chat/completions`),
  headers per API.md, model-field rewrite, optional client auth. Alembic setup with revision
  0001 from `migrations/0001_init.sql`; SQLAlchemy models; catalog diff → `models` table;
  telemetry writer (queue → batch insert).
  *Accept:* end-to-end tests through the app with fake upstream for stream and non-stream,
  tools passthrough (tool_call behaviour), headers present; telemetry writer test with a
  fake sink; Postgres-marked tests for repositories.
- [x] **P1-T6 Scheduler + liveness probes** — APScheduler in lifespan: catalog refresh,
  liveness of active set, daily staggered sweep; skip models with recent real successes.
  *Accept:* probe uses `max_tokens: 1`; respects `sweep_concurrency`; failures update
  health; scheduler survives a job raising.
- [x] **P1-T7 Deploy** — Dockerfile/compose verified on zidan, `docs/OPERATIONS.md` updated
  with real commands; smoke test script `scripts/smoke.sh` (models, non-stream, stream,
  vision with `evals/assets/gov42.png`).

## Phase 2 — Measured ranking + decision models (v0.2)

- [x] **P2-T1 Verify decision-model wire format** — run `scripts/probe_decision_model.py`
  against each model in `decision.chain`; document results in ROUTING.md §3. No code beyond
  script fixes.
- [x] **P2-T2 Capability probes** — tools (forced function call, JSON parses) and vision
  (`gov42.png` ⇒ "42"); store `verified_*`; selection prefers verified over declared.
- [x] **P2-T3 Scoring** — `router/scoring.compute_scores` per ROUTING.md §4 from
  request_log + probe_results + priors; job every 60 s → Redis zsets; snapshots.
  *Accept:* pure-function tests with synthetic histories (a fast flaky model loses to a
  slower reliable one under coder weights; priors dominate with no data; decay works).
- [x] **P2-T4 DecisionClient** — chain with total timeout, Redis cache, confidence handling,
  heuristic fallback; feature overrides.
  *Accept:* timeouts never delay routing more than `decision.timeout_ms`; cache hit path
  makes zero upstream calls.
- [x] **P2-T5 Admin API + Prometheus metrics** per API.md.
- [x] **P2-T6 Session pinning + exploration** per ROUTING.md §4.3.
- [x] **P2-T7 Client-retry detection** → `request_log.client_retry`, used in Q.

## Phase 3 — Evals and multi-model patterns (v0.3)

- [x] **P3-T1 Eval runner** — load `evals/tasks/*.yaml`, sandboxed pytest grader
  (subprocess, `python -I`, temp dir, timeout, no network), contains/regex/tool_call
  graders; CLI `governor-eval`; nightly job on top-K; writes eval_runs/eval_results.
- [x] **P3-T2 Cascade pattern** for `coder-high` per ROUTING.md §7.
- [x] **P3-T3 Critique pattern** for review tasks on `coder-high`.
- [x] **P3-T4 Status page** — `/governor/ui`: no-build operations dashboard with live KPIs,
  request activity, model-health distribution, routing leaderboard, recent failures,
  upstream status, and 30-second refresh.
- [x] **P3-T5 Grow eval suite** to ≥ 8 coder, ≥ 4 coder-high, ≥ 4 vision tasks.

## Later / ideas

- [x] Ranked fallback hardening — primary plus up to three provider/family-diverse alternatives,
  HTTP-200 envelope validation, canary fallback retention, post-byte stream protection, and
  cascade/critique fallback alternatives.
- [x] Capability pseudo-model profiles — `agent`, `research`, `long-context`, `reasoning`,
  and `document` route only concrete free chat candidates matching their declared capabilities.
- Automation backlog and human-gate research — see
  [AUTOMATION_AUTOPILOT_RESEARCH.md](./AUTOMATION_AUTOPILOT_RESEARCH.md).
- `/v1/responses` and Anthropic `/v1/messages` front-ends (Claude Code direct)
- Real per-model prices → true cost score and a daily paid-spend budget cap
- Embedding-based kNN router trained on own request_log + eval outcomes
- Multiple upstreams (9Router + direct Ollama on the GB10) with per-upstream health
- Self-host Arch-Router-1.5B as an extra local decision model (watch GB10 GPU temp/load)

## Phase 4 — Governor autopilot (P4)

Goal: remove routine model-operations work inside explicit policy boundaries while preserving
human approval for data-policy, evaluator, new-provider and consequential promotion decisions.

- [x] **P4-T1 Catalog reconciliation and quarantine** — reconcile live 9Router models
  with durable catalog state; detect additions/removals/class/capability drift; put new or
  changed models into quarantine until approved; expose reconcile/approve/quarantine actions.
  *Accept:* fake-upstream catalog tests prove new models are quarantined, removals are excluded,
  class/capability drift is detected, approved existing models remain routable, and reconcile
  status is visible through the admin API/UI.
- [x] **P4-T2 Configuration validation and publication** — validate profile requirements,
  regex cycles, fallback IDs, weights, thresholds and secret presence; publish atomically.
- [ ] **P4-T3 Alert and notification rules** — add alert rules and bounded notification hooks
  for stale catalog, no candidates, fallback exhaustion, storage degradation, timeouts,
  midstream interruption and sweep failure.
- [ ] **P4-T4 Retention and purge** — scheduled, auditable purge of request logs, traces,
  probes, score snapshots, replay runs and shadow/audit data with legal holds.
- [ ] **P4-T5 Scheduled live smoke** — scheduled post-deploy and periodic live checks for
  health, profiles, stream, tools, vision, text2image and systemone with spend guards.
- [ ] **P4-T6 Capability conformance matrix** — verify search, PDF, reasoning, audio, image
  output, modalities and structured output; store support, timestamp, fixture and failure class.
- [ ] **P4-T7 Downstream outcome ingestion** — link route IDs to explicit outcomes with basis,
  label source, timestamp and privacy metadata; feed only verified labels into calibration.
- [ ] **P4-T8 Replay suite expansion** — complete replay suites for every profile and route,
  with versioned datasets, prompts, graders, model identities and policy.
- [ ] **P4-T9 Shadow traffic** — add side-effect-free shadow sampling, budgets, TTL, allowed
  profiles and persisted candidate evidence.
- [ ] **P4-T10 Canary controller** — progressive shadow/canary/rollback with minimum exposure,
  statistical/operational guardrails and human-gated promotion for new providers/evaluators.
- [ ] **P4-T11 Statistical score recalibration** — recompute quality/reliability/latency/cost
  with sample counts and confidence; version priors and policy weights.
- [ ] **P4-T12 Price/quota discovery** — reconcile prices, account quotas, metadata age,
  unknown values and spend caps.
- [ ] **P4-T13 Self-healing profile controls** — maintenance/kill-switch/profile disablement
  inside policy bounds with last-known-good rollback.
- [ ] **P4-T14 Secret lifecycle** — approved secret references, credential tests, safe
  rotation/revoke and rollback.
- [ ] **P4-T15 Realtime UI controls** — SSE/WebSocket health, route, experiment and replay
  updates with confirmation-based policy-gated mutations.

## Open questions

Pragmatic policy defaults approved for implementation; real-world billing metadata is still
unverified and remains separate from these policy choices.

1. **Which provider prefixes cost real money?** Pragmatic default: `cl` is assumed paid;
   `kc`, `cu`, `kimchi`, `oc`, `mmf`, and `agnes` remain free until billing is verified.
2. **Paid fallback for `coder`:** resolved as no paid fallback; return 503 if no free model
   is healthy.
3. **Auth:** resolved as LAN-open; no API key requirement unless `GOVERNOR_API_KEYS` is set.
4. **Port:** resolved as 20140 on zidan.
5. **Combos as last resort:** resolved as no; keep concrete chat models only (ADR-0004).
