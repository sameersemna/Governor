# Routing, ranking and health

## 1. Profiles

| Profile | Use | Hard requirements | Pattern | Paid models |
|---|---|---|---|---|
| `coder` | Everyday coding, agent tool loops | tools | single | no |
| `coder-high` | Hard tasks, deep reasoning | tools, ctx ≥ 128k | cascade (critique for reviews) | yes |
| `vision` | Screenshots, UI, diagrams, OCR | vision | single | no |
| `text2image` | Text-to-image generation | image output | single | yes |
| `systemone` | Native typed System One decisions | native decision models | single | no |
| `agent` | General-purpose tool-calling agents | tools | single | no |
| `research` | Search-backed research and synthesis | search | single | no |
| `long-context` | Large repositories, transcripts, and documents | ctx ≥ 1M | single | no |
| `reasoning` | Mathematics, planning, and complex analysis | reasoning | single | no |
| `document` | PDF extraction and document analysis | pdf | single | no |

Clients may also pass `reasoning_effort` (or header `x-governor-effort`); Governor forwards
it only to models whose `thinking_levels` include that value, otherwise the profile default
(`profiles.*.reasoning_effort`) or nothing.

## 2. Candidate filtering (hard, per request)

A model is a candidate only if **all** hold:

1. catalog `cls == "chat"` and not `excluded`
2. tier allowed by profile (`allow_paid`)
3. profile requirements: tools / vision / min_context, using *verified* capability when
   known, else *declared*. Capability profiles also require search, reasoning, or PDF
   declarations where configured.
4. request features: images ⇒ vision; tools ⇒ tools;
   `est_prompt_tokens * context_safety_margin + max_tokens ≤ context_window`
5. health state is routable at `now` (§5)

If the filter leaves nothing, return 503 with a clear error listing why (no healthy vision
model, etc.). The pragmatic policy keeps `coder` free-only and does not spend on paid
fallback models.

## 3. Decision model (System One)

Questions asked per request (cached by `sha256(profile + last_user_text[:2000])` for
`decision.cache_ttl_s`):

| Question | Options |
|---|---|
| `task_type` | chat, code_gen, code_edit, debug, review, agentic, vision_ui, vision_diagram, vision_ocr |
| `complexity` | trivial, normal, hard |

Chain: `decision.chain` in order (`oc/jev-1.13-free` → `openrouter/typesafe/jev-1.13` →
`ollama/clef-flash` → `cf/@cf/cloudflare/clef-flash`), total budget `decision.timeout_ms`.
Then `heuristic_decide`. Features override answers where certain (has tools ⇒ `agentic`;
has images ⇒ a `vision_*` type).

Confidence below 0.6 ⇒ treat complexity one level higher (cheap insurance).
The heuristic implementation is deterministic and uses image/tool feature overrides,
task keywords, `hard_prompt_tokens`, and per-task confidence values configured under
`decision`. Prompt estimates use `prompt_chars_per_token`, session hashes use
`session_key_chars`, and the decision cache text uses `decision_prompt_chars` under
`routing`.

### Decision model wire format

Verified by `scripts/probe_decision_model.py` on 2026-11-26:

- These models are native decisions/System One models, not general chat-completions models.
  Both `chat/completions` plain and `chat/completions` JSON-schema requests returned 400
  protocol errors for Jev and Clef.
- The native endpoint is `POST {base}/systemone` (9Router root `base/v1`), with body:
  `{"model": "<model-id>", "state": "<request text>", "questions": { ...choice questions... }}`
  `questions` values use `type: "choice"`, `instructions`, and `criteria`.
- A successful Jev response is `{"model": "...", "answers": {"task_type": {...},
  "complexity": {...}}, "usage": {...}}`. Each answer includes `choice`,
  `probabilities`, and `confidence`.
- Cloudflare wraps the same answer shape under `{"result": {"model": "clef-flash",
  "answers": {...}, "usage": {...}}, "success": true, "errors": [], "messages": []}`.
- Live P2-T1 outcomes: `oc/jev-1.13-free` 200 in about 120.6 s;
  `openrouter/typesafe/jev-1.13` 200 in about 120.8 s;
  `ollama/clef-flash` 402 quota exhausted;
  `cf/@cf/cloudflare/clef-flash` 200 in about 121.0 s.
- `POST /v1/decisions` returned 404. `/api/alpha/decisions` returned 401 in P2-T1.

The native Jev/Clef wire shape and confidence fields are now verified, while the
decision latency is above the configured 1.2 s routing budget for both successful Jev
routes. `DecisionClient` must use a hard total timeout and heuristics fallback.

P2-T4 uses `/v1/systemone` for native chain calls, Redis at `gov:decision:{sha256}` for
decisions, a hard total `decision.timeout_ms` budget, confidence-based complexity
promotion, and feature overrides (`has_tools`/`tool_choice` to agentic and images to
vision task types).

### Decision-to-route integration

The returned `Decision` is no longer advisory-only. It is passed into route selection:

- `task_type` selects the in-memory task-specific score list materialized for
  `(profile, task_type)`.
- `task_scores` are blended with static priors by `decision.task_score_weight` (default
  `0.35`) instead of replacing priors wholesale.
- `route_integration: task_scores` is the default and enables the task-aware ranking.
- `route_integration: shadow` records the decision and task-score reason but keeps routing
  on static priors for canary/shadow observation.
- `route_integration: off` disables System One calls and uses deterministic heuristics.
- `enabled: false` also bypasses the System One chain and uses heuristics.

Maintenance, kill-switch and per-profile controls are checked before route selection.
They return explicit 503 policy blocks and do not alter upstream health or the ranked
fallback data. A cooldown-bounded rollback restores the last-known-good published
configuration and clears runtime profile disables.

Shadow mode is observation-only. Canary mode uses a deterministic session bucket and is
enabled only after the configured minimum number of labeled outcomes; labeled HTTP success
is excluded. Failure-rate rollback uses `canary_rollback_failure_rate` and
`canary_rollback_window_s` over explicit eval or verified-human outcomes.
Canary stages are configurable (`canary_stages`) and advance through minimum labeled,
minimum exposure and failure-rate guardrails. Human approval is required by default.
Configure, approval, advancement and rollback transitions are retained for audit.
Shadow sampling is bounded by `shadow_ttl_s`, `shadow_budget_per_hour`,
`shadow_budget_window_s`, `shadow_sample_rate`, and `shadow_allowed_profiles`.
It strips tools, tool choice and multimodal payload fields before a free-chat candidate call;
the live response and ranked fallbacks remain authoritative and no shadow result is replayed
to the client. Candidate evidence is persisted without raw prompts or answers.
Representative replay is manual and off-request-path. It uses a bounded model/task set,
returns queued/running/completed/timeout/failed status, and persists grader results to
`eval_runs/eval_results` for downstream calibration. `evals/suite.yaml` version-controls
public-profile/route coverage and policy; replay run hashes include the dataset version,
policy, task prompts/graders and model identities.

Measured task rankings are recomputed every `scoring.recompute_interval_s` from recent
Postgres request logs, probe results, and eval results. Request/probe/eval reads fail
closed to empty evidence, while the last good in-memory score list remains available and
static priors remain the fallback. Redis materialization failures do not fail routing.
Each recomputed score carries observation counts and a bounded confidence value derived
from `scoring.recalibration_min_samples`. Static priors and policy weights are identified
by `scoring.prior_version` and `scoring.policy_version`; `/governor/scores/status` exposes
the versions and ranked evidence metadata.

Complexity remains recorded and versioned in route traces. It does not receive an
independent model-ranking weight until there is complexity-labeled outcome/eval evidence;
adding such a weight now would be speculative and could destabilize routing.

The route trace stores task type, complexity, confidence, source, cache hit, duration,
classifier-chain attempts, score source, and final route reason. Prometheus exposes
`governor_decision_total`, `governor_decision_attempts_total`, and
`governor_decision_duration_seconds`. Prompt text and route IDs are not used as metric
labels.

The admin UI exposes these traces through `Routes`, `Requests`, and `Decisions`.
Calibration accuracy, downstream answer quality, shadow evaluations and canary effects
are not reported until they are produced by a real labeled/evaluated dataset. Confidence
values are therefore classifier confidence, not verified downstream success probability.
`GET /governor/calibration` reports only explicitly labeled eval or verified-human outcome
pairs. Upstream HTTP success is not treated as answer-quality evidence.

P2-T7 stores the last route ID for the same session and text hash at
`gov:lastreq:{session_key}` for `routing.client_retry_ttl_s`. A repeated request within
that window marks the upstream leg `client_retry=true`, which reduces its passive quality
score as defined by the scoring formula.

## 4. Scoring

All components ∈ [0, 1]. Recomputed every 60 s per (profile, task_type) into Redis sorted
set `gov:score:{profile}:{task_type}`; snapshot to `score_snapshots` every 15 min.
P2-T3 materializes complete breakdowns into `gov:scoreparts:{profile}:{task_type}` with
the same configured TTL. Redis and Postgres failures are off-path: ranking keeps the
in-memory/static-prior fallback and never fails a request.

```
total = w_q·Q + w_r·R + w_l·L + w_c·C          (weights per profile in config)
```

**Q — quality.** Bayesian blend:

```
Q = (k·prior + Σ eval_scores + Σ passive_quality) / (k + n_evals + n_passive)
k = 5                       # prior counts as 5 observations
prior                       # config priors[profile], most specific glob wins
eval_scores                 # eval_results for this profile/task_type, last 14 days, decayed
passive_quality per leg     # 1.0, minus 0.5 if tool JSON invalid, minus 0.5 if truncated
                            # (finish_reason=length with no max_tokens set by client),
                            # minus 0.7 if client_retry; floor 0
```

If the model has no data for this task_type, use its profile-wide Q.

**R — reliability.** Success rate over model-fault outcomes only (`errors.MODEL_FAULTS`),
exponentially decayed (half-life 6 h), Beta(2,1) prior.

**L — latency.** `0.7·(1 − clamp(ttft_p50 / 8 s)) + 0.3·clamp(tokens_per_s / 80)` over the
last 24 h; unknown ⇒ 0.5.

**C — cost.** free = 1.0, paid = 0.3 unless
`scoring.verified_model_prices` contains complete verified input/output USD-per-million
values for that exact model. Incomplete or absent pricing remains 0.3; no daily paid-spend
budget is active until real pricing and an explicitly human-approved cap are configured.
Paid candidates are estimated from input/output token rates and blocked with a paid-spend
402 (or replaced by a free ranked fallback) outside the verified budget.

### 4.3 Selection

1. **Session pin** (`gov:pin:{session_key}`, TTL `session_pin_ttl_s`): if pinned model is
   still a candidate, use it. Keeps agent sessions on one model (prompt cache, consistency).
2. Else highest total. With probability `exploration_rate` (never for `coder-high`) pick the
   best model with < 20 observations whose Q prior ≥ 0.6 — this is how new models earn data.
3. **Fallbacks** (`max_fallbacks`): walk the ranking, prefer a different *provider* than all
   previous picks, then a different *family*, then anything.
4. Complexity `hard` on `coder` ⇒ restrict to models with Q ≥ 0.75 if any exist.

P2-T2 capability probes use forced function calls for tools and a `gov42.png` image
probe for vision. Verified capabilities override declared capabilities in candidate
filtering; `verified_tools: false` or `verified_vision: false` excludes a model for a
matching requirement, while verified `true` receives `routing.verified_capability_bonus`.

P1-T3 static-prior selection is implemented by filtering concrete chat models, applying
profile/request/context/health constraints, scoring from configured priors, and choosing
provider-diverse fallbacks.
5. Persist the new pin after the first successful response.

### 4.4 Ranked fallback execution

Every eligible pseudo-model is routed as an ordered attempt chain: one primary and up to
`routing.max_fallbacks` ranked alternatives (three alternatives by default). Selection
first prefers candidates with a provider and family different from earlier picks, then
falls back to provider-diverse and family-diverse candidates before deterministic ranked
fill. Canary routing keeps the original ranked alternatives after replacing the primary.

Before caller-visible output, Governor retries the next eligible candidate after:

- HTTP 429/5xx/4xx model faults
- network, timeout, malformed JSON, or invalid completion-envelope failures
- TTFT beyond `routing.ttft_deadline_s`
- garbage or incomplete pre-content streams

HTTP 200 is validated as a usable OpenAI chat-completion envelope before it is accepted.
Tool-call responses require `tool_calls`; text/image responses require usable content or
image fields. This prevents a valid status code with empty `choices` or a missing message
from suppressing the fallback chain.

Once a stream has yielded caller-visible bytes, the chosen model owns the remaining
stream. Governor does not restart another provider after the first byte. It closes the
stream with a protocol error for a cut or post-content error instead of substituting a
second answer.

Cascade and critique patterns also consume ranked fallback lists: if the first escalation
or critic fails, later eligible alternatives are tried before the pattern fails.
Native `systemone` calls use the configured Jev/Clef chain with the same 1.2-second
decision budget and move to the next typed model when one times out or rejects the payload.

## 5. Health state machine

| Event | From | To | Notes |
|---|---|---|---|
| success | any routable | HEALTHY | reset failures |
| success | HALF_OPEN | HEALTHY | |
| QUOTA (429) | any | COOLDOWN | until now + Retry-After (default `quota_cooldown_default_s`) |
| AUTH / NOT_FOUND | any | DEAD | until now + `dead_recheck_s` |
| SERVER / TIMEOUT / PROTOCOL | HEALTHY/UNKNOWN | DEGRADED, then OPEN at `failure_threshold` consecutive | |
| any model fault | HALF_OPEN | OPEN | restart `open_for_s` |
| time ≥ until | OPEN | HALF_OPEN | one trial (probe or real request) |
| time ≥ until | COOLDOWN / DEAD | UNKNOWN | |
| BAD_REQUEST / CONTEXT / NETWORK | — | unchanged | not the model's fault; NETWORK = 9Router itself |
| admin ban | any | EXCLUDED | |

Routable: UNKNOWN, HEALTHY, DEGRADED (score penalty ×0.7), HALF_OPEN (only if no HEALTHY
alternative scores within 10 %, to limit trial traffic on real requests).
Health state is persisted as Redis hashes and falls back to an in-process copy when Redis
is unavailable. OPEN/COOLDOWN/DEAD deadlines advance lazily on read.

If **NETWORK** errors hit 3 different models within 30 s, mark the *upstream* down, return
503 fast, and probe `/v1/models` every 10 s until it's back.

## 6. Probing budget

| Probe | Who | When | Cost |
|---|---|---|---|
| liveness | active set (top `active_set_size` per profile + used in last hour) | every `liveness_interval_s` | 1 output token |
| sweep | every `chat` model not DEAD/EXCLUDED | daily, staggered, `sweep_concurrency` | 1 output token |
| capability | new model ids | once on discovery, again weekly | ~50 tokens |
| eval | top `evals.top_k_per_profile` per profile | nightly | ≤ 3.5k tokens per task |

A startup pool sweep plus a rotating 30-minute pool sweep probes bounded batches of
concrete `chat` models with `max_tokens: 1`. Successful probes become HEALTHY and receive
selection priority; 410 responses are classified as NOT_FOUND/dead, and short probe
timeouts do not block client requests. The sweep cursor rotates across the catalog rather
than repeatedly testing only the static active set.

Real traffic counts as a liveness signal: a model that served a request successfully in the
last interval is not probed.

## 7. Patterns

- **single** — one model; fallback only before first byte (TTFT deadline).
- **cascade** (`coder-high`) — cheapest candidate with Q ≥ 0.7 drafts, non-streamed. Gate:
  hard checks (non-empty, not truncated, tool JSON valid) + decision model "is this draft a
  complete, correct answer? yes/no". `no` or confidence < 0.7 ⇒ escalate to top-Q model with
  the original request (draft not shown to it). Result replayed as SSE if stream requested.
- **critique** (`coder-high`, task_type `review`) — top model drafts; critic = best model of
  a *different family*, no tools, asked for concrete defects only; drafter revises once.

Every leg is a `request_log` row with the same `route_id`.
