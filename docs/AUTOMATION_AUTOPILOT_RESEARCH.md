# Governor automation and human-dependency research

Status: research only · 2026-11-28

## Executive summary

Governor already automates a large part of model operations:

- catalog refresh and database reconciliation;
- liveness, pool, and capability probing;
- health-state transitions and cooldown recovery;
- 60-second measured-score recomputation;
- nightly top-K replay/eval execution;
- session pins and provider/family-diverse fallback;
- route, request, Prometheus, and downstream-outcome telemetry;
- fail-open degradation for Redis, Postgres, decision models, and telemetry.

The largest remaining human-dependent areas are:

- approving and defining profile, task, cost, and evaluator policy;
- creating and changing static priors, weights, catalog rules, and paid-model overrides;
- verifying capabilities beyond the existing tools and vision probes;
- submitting downstream outcomes and calibration labels;
- configuring shadow, canary, and rollback experiments;
- deciding canary promotion or paid-provider use;
- rotating secrets and credentials;
- selecting live smoke accounts, budgets, and fixtures;
- purging/retaining data across operational and audit stores;
- maintaining and reviewing docs, eval datasets, and the model snapshot.

The goal should be **routine work without human intervention inside approved boundaries**,
not “no human decisions anywhere.” Policy, data handling, evaluation meaning, and consequential
promotion require explicit human ownership.

## Already automated

| Area | Evidence | Cadence/behavior |
|---|---|---|
| Catalog refresh | [main.py](../src/governor/main.py), [probes.py](../src/governor/probes.py) | Refresh at startup and every configured `catalog_refresh_s` |
| Catalog persistence | [repositories.py](../src/governor/db/repositories.py) | Sync seen/removed models without blocking request serving |
| Liveness and health | [probes.py](../src/governor/probes.py), [health.py](../src/governor/health.py) | Active-set probes, full/pool sweeps, error cooldowns and half-open recovery |
| Capability probe | [probes.py](../src/governor/probes.py) | Forced tool and `gov42.png` vision checks with `max_tokens: 1` |
| Score recompute | [scoring.py](../src/governor/router/scoring.py), [probes.py](../src/governor/probes.py) | Every `recompute_interval_s`; request, probe and eval evidence |
| Redis score snapshot | [scoring.py](../src/governor/router/scoring.py) | Replaces per-profile/task ranking zsets with TTL |
| Session pin | [select.py](../src/governor/router/select.py) | Session pin TTL; pinned model must remain eligible |
| Ranked fallback | [select.py](../src/governor/router/select.py), [patterns.py](../src/governor/router/patterns.py) | Primary plus up to three provider/family-diverse fallbacks |
| Nightly eval/replay | [probes.py](../src/governor/probes.py), [runner.py](../src/governor/evals/runner.py) | Top-K replay, sandbox timeout, persisted eval results |
| Telemetry | [telemetry.py](../src/governor/telemetry.py) | Batched request legs and Prometheus metrics |
| Fail-open storage | [main.py](../src/governor/main.py), [telemetry.py](../src/governor/telemetry.py) | Postgres/Redis/telemetry failure never blocks the client |
| Live UI refresh | [admin.py](../src/governor/api/admin.py) | 30-second dashboard polling |
| Container restart | [docker-compose.yml](../docker-compose.yml) | `restart: unless-stopped` and Docker healthcheck |

## Human-dependent surfaces

1. **Catalog classes and profiles**
   - `config/governor.yaml` manually defines class regexes, paid prefixes, profile requirements,
     weights and priors.
   - `scripts/snapshot_models.py` is a manual snapshot/fixture refresh.
   - New capabilities can require a code/config change before they become routable.

2. **Capability evidence**
   - Tools and vision are verified.
   - Search, PDF, reasoning, audio, image, text2image, document and future modalities now
     have a conformance matrix separating supported, unsupported, declared and unknown states.

3. **Downstream outcome labels**
   - [admin.py](../src/governor/api/admin.py) exposes manual outcome recording.
   - HTTP success is not accepted as an answer-quality label.
   - Only eval or verified-human outcomes feed calibration.

4. **Experiment controls**
   - [admin.py](../src/governor/api/admin.py) exposes shadow, canary, rollback and replay actions.
   - Canaries require minimum labeled samples and can roll back on explicit outcome thresholds.
   - Promotion remains mostly an operator decision.

5. **Replay and eval policy**
   - `top_k_per_profile` is configured.
   - Representative replay and task selection are bounded, but task suites and evaluator meanings
     are mostly maintained manually.
   - New profiles do not automatically receive a complete eval suite.

6. **Cost and quota policy**
   - [governor.yaml](../config/governor.yaml) marks `cl` paid and leaves real prices empty.
   - Provider prefixes remain pragmatic guesses until billing metadata is verified.
   - No account-scoped quota ingestion or spend-cap enforcement is present.

7. **Retention and purge**
   - `storage.request_log_retention_days` is configured.
   - Separate retention cutoffs and a scheduled PostgreSQL purge now cover request logs, route
     traces, probes, health events, score snapshots, route outcomes and eval records.

8. **Alerts and incident automation**
   - Prometheus metrics exist, but no alert rules or notification automation are present.
   - Prometheus alert rules and an in-process alert status/webhook hook are now present.
   - Redis/Postgres degradation is logged and served through fallbacks, not escalated.

9. **Deployment and live validation**
   - CI runs `make check`.
   - Live E2E tests are opt-in and require `GOVERNOR_LIVE_TESTS=1`.
   - Scheduled live smoke now runs every six hours and on manual dispatch.

10. **Secrets and configuration publication**
    - Secrets come from `.env`/environment values.
    - Secret rotation is still manual.
    - Configuration publication now validates cross-field invariants and retains a
      last-known-good state, while scheduler reload completion remains in P4-T13.

## Ranked implementation backlog

### Tier 0: safe quick wins

1. **Catalog reconciliation and quarantine**
   - Compare live 9Router IDs/classes/capabilities with Postgres catalog.
   - Detect additions, removals, capability drift, provider changes and duplicate identities.
   - New models enter `discovered`, then `classified`, `probed`, `approved`.
   - Never route a changed model until its approved capability contract remains valid.

2. **Configuration validation and publishing**
   - Validate profile requirements, catalog regex cycles, fallback IDs, weights, thresholds,
     secret presence and profile/eval coverage.
   - Preview routing against a snapshot.
   - Publish atomically and retain last-known-good configuration.

3. **Alert and notification rules**
   - Alert on stale catalog, no candidates, fallback exhaustion, Redis/Postgres degradation,
     decision timeout, midstream interruption, sweep failure and retention lag.
   - Keep notification windows and minimum sample counts separate from remediation.

4. **Retention purge**
   - Add separate retention jobs for request logs, route traces, scores, probes, replay runs,
     shadow samples and audit records.
   - Report purge completion and preserve explicit audit/legal-hold records.

5. **Scheduled live smoke**
   - Run synthetic tests after deploy and on schedule:
     `/healthz`, `/v1/models`, non-stream, stream, tool call, vision, text2image and
     systemone profile smoke cases.
   - Separate process readiness from upstream inference success.

### Tier 1: evidence and learning

6. **Capability conformance matrix**
   - Extend `verified_*` beyond tools/vision to search, reasoning, PDF, audio, image output,
     modalities and structured output.
   - Store support, timestamp, fixture, failure class and TTL for every probe.

7. **Downstream outcome ingestion**
   - Add SDK/application adapters that link route IDs to explicit outcomes.
   - Record basis, label source, timestamp and privacy classification.
   - Automatically quarantine a model on verified quality/availability guardrail breach.
   - Implemented with `/governor/routes/{route_id}/outcome`,
     `/governor/outcomes/ingest`, and `/governor/outcomes/status`; HTTP success is excluded.

8. **Replay suite expansion**
   - Add a replay suite for every public profile and route type.
   - Version datasets, prompts, graders, model identities and route policy together.
   - Block promotion when held-out task or fallback quality regresses.
   - Implemented through `evals/suite.yaml` and metadata-bearing replay runs; suite
     validation covers public profiles and route task types before replay execution.

9. **Shadow traffic**
   - Add side-effect-free shadow sampling with TTL, budget and allowed profiles.
   - Execute candidates off-request and persist candidate result, latency, cost and failure.
   - Never replay tool calls or external actions in shadow mode.
   - Implemented with deterministic text-only sampling, hourly budget/TTL controls,
     free-chat candidate restrictions and durable `/shadow/evidence` records.

10. **Canary controller**
    - Keep static/statistical guardrails, minimum exposure and rollback windows.
    - Start in observation-only shadow mode.
    - Move to shadow/canary/rollback automatically only under preapproved metric classes.
    - Implemented staged canary exposure, minimum labeled/exposure/failure guardrails,
      explicit approval and persisted configure/approve/advance/rollback transitions.
    - Require human approval for promotion of a new provider or new evaluator.

### Tier 2: closed-loop optimization

11. **Statistical score recalibration**
    - Recompute quality/reliability/latency/cost with sample counts and confidence.
    - Keep static priors and policy weights versioned.
    - Avoid silent “objective meaning” changes.
    - Implemented in `compute_scores`, `score_snapshots` and `/governor/scores/status`;
      no-history candidates remain confidence-zero while static priors remain the fallback.

12. **Price/quota discovery**
    - Import provider prices and account quotas.
    - Track metadata age and unknown values.
    - Pre-reserve budget for probes, shadow and replay.
    - Human approval remains required for paid spending limits and contract overrides.
    - Implemented with verified imports/status, durable metadata, account-quota age,
      daily estimated spend usage and human-approved paid-spend caps.

13. **Self-healing profile controls**
    - Maintenance mode, kill switches and profile-level disablement can be automatic inside
      policy bounds.
    - Use a last-known-good profile artifact and a bounded rollback.
    - Implemented bounded disablement, maintenance and kill-switch 503 gates,
      last-known-good config/profile restore and cooldown-controlled rollback.

14. **Secret and credential lifecycle**
    - Resolve secret references from approved providers.
    - Test credentials before publication.
    - Rotate and revoke safely, with a dry-run and rollback plan.
    - Implemented env:// reference validation, non-reversible fingerprints, approved
      rotate/revoke/rollback, upstream credential tests and reference-only audit state.

15. **Realtime UI controls**
    - Replace 30-second polling with SSE/WebSocket updates for health, routes, experiments
      and replay status where useful.
    - Keep mutations confirmation-based and policy-gated.
    - Implemented an SSE snapshot stream and browser confirmation gates for
      kill-switch, rollback, revoke and destructive profile/experiment mutations.

## External implementation evidence

- [LiteLLM model discovery](https://docs.litellm.ai/docs/proxy/model_discovery)
- [LiteLLM wildcard discovery PR](https://github.com/BerriAI/litellm/pull/50374)
- [LiteLLM health-check routing](https://docs.litellm.ai/docs/proxy/health_check_routing)
- [LiteLLM cost map](https://docs.litellm.ai/docs/proxy/model_cost_map)
- [CompatCanary probes](https://github.com/CognizenOrg/compatcanary/blob/main/src/probes.js)
- [CompatCanary scanner](https://github.com/CognizenOrg/compatcanary/blob/main/src/scanner.js)
- [modelcanary shadow/canary/rollback](https://github.com/rchintala13/modelcanary)
- [Arbr control-plane architecture](https://github.com/project-arbr/arbr-control-plane/blob/main/ARCHITECTURE.md)
- [Argo Rollouts analysis](https://github.com/argoproj/argo-rollouts/blob/master/docs/features/analysis.md)
- [Promptfoo assertions](https://github.com/promptfoo/promptfoo/blob/main/src/assertions/index.ts)
- [Braintrust online scoring](https://docs.braintrust.dev/evaluate/score-online)
- [Langfuse alerts](https://langfuse.com/docs/observability/features/alerts)
- [Langfuse retention](https://langfuse.com/docs/administration/data-retention)
- [Langfuse data deletion](https://langfuse.com/docs/administration/data-deletion)
- [Self-healing LLM gateway](https://github.com/osho-m/self-healing-llm-gateway)
- [Free pool health CLI](https://github.com/0xzr/freellmpool)

These references support the automation patterns; they do not prove that every reviewed
project is production-ready or that its policy semantics are suitable for Governor.

## Human gates

The following decisions should remain explicit:

- adding a new provider or credential source;
- changing residency, privacy, or retention policy;
- changing paid spend ceilings;
- changing evaluator meaning or labels;
- promoting a model or profile beyond shadow/canary within a production policy;
- banning a model for a reason that cannot be derived automatically;
- any action that can create external side effects or consume account funds.

The routine action can be automatic once these gates are approved and encoded.
