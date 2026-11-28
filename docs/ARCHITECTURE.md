# Architecture

## 1. Context

```mermaid
flowchart LR
  subgraph Clients
    CP[GitHub Copilot / Kilo Code / Claude Code / scripts]
  end
  subgraph zidan
    GOV[Governor :20140]
    NR[9Router :20122]
  end
  subgraph latitude
    PG[(PostgreSQL)]
    RD[(Redis)]
  end
  CP -- "OpenAI API: model=<Governor profile>" --> GOV
  GOV -- "OpenAI API: model=<exact upstream id>" --> NR
  NR --> P1[cl / gemini / nvidia / openrouter / kc / oc / cf / ollama / kimchi / ...]
  GOV --- RD
  GOV --- PG
```

Governor is a **client** of 9Router (reads `/v1/models`, calls `/v1/chat/completions` with
exact model ids) and a **server** of the OpenAI API to your tools. 9Router keeps doing what
it is good at: provider auth, format translation, quotas, token saving. Governor adds what
9Router doesn't have: a measured, task-aware ranking and multi-model patterns.

## 2. Components

```mermaid
flowchart TB
  subgraph Request path
    API[api/openai.py] --> FEAT[router/features]
    FEAT --> DEC[router/decision<br/>Jev/Clef, timeout, cache<br/>→ heuristic fallback]
    DEC --> SEL[router/select<br/>filter → pin → score → fallbacks]
    SEL --> PAT[router/patterns<br/>single / cascade / critique]
    PAT --> UP[upstream.py]
  end
  subgraph Background - APScheduler
    CAT[catalog refresh 15 min]
    LIVE[liveness probes: active set]
    SWEEP[daily sweep: whole pool]
    CAP[capability probes: new models]
    SCORE[score recompute 60 s]
    EVAL[nightly evals]
  end
  subgraph State
    RD[(Redis: health, scores,<br/>pins, decision cache)]
    PG[(Postgres: models, probes,<br/>request_log, evals, snapshots)]
  end
  UP -. telemetry queue .-> TEL[telemetry writer] --> PG
  PAT --> HEALTH[health state machine] --> RD
  SEL --> RD
  DEC --> RD
  CAT --> PG
  LIVE --> HEALTH
  SWEEP --> HEALTH
  CAP --> PG
  SCORE --> PG
  SCORE --> RD
  EVAL --> PG
```

| Component | Responsibility | Fails how |
|---|---|---|
| `catalog` | Parse/classify `/v1/models`; diff against DB (new/removed models) | Keeps last good catalog |
| `health` | State machine per model (healthy/degraded/open/half-open/cooldown/dead) | In-memory if Redis down |
| `router/features` | Cheap request facts (images, tools, tokens, session) | Pure, can't fail |
| `router/decision` | Task type + complexity from decision model | Timeout → heuristics |
| `router/scoring` | Per profile × task_type scores, materialised to Redis | Stale scores used |
| `router/select` | Primary + diverse fallbacks, session pin, exploration | Static priors if no scores |
| `router/patterns` | single / cascade / critique execution | Falls back to single |
| `probes` | Liveness, capability verification | Skipped, logged |
| `telemetry` | request_log rows + Prometheus | Drops rows, never blocks |
| `evals` | Nightly verifiable tasks on top-K | Next night |

## 3. Request lifecycle (profile `coder`, pattern `single`, streaming)

```mermaid
sequenceDiagram
  participant C as Client
  participant G as Governor
  participant R as Redis
  participant J as Jev (via 9Router)
  participant U as 9Router
  C->>G: POST /v1/chat/completions {model:"coder", stream:true}
  G->>G: features (images? tools? ~tokens, session key)
  G->>R: session pin? decision cache?
  alt not cached
    G->>J: typed questions (≤1.2 s)
    J-->>G: task_type=debug, complexity=normal
  end
  G->>R: ZREVRANGE gov:score:coder:debug + health states
  G->>G: select primary + fallbacks
  G->>U: model=ps/laguna-s-2.1 stream
  alt fails before first byte (429/5xx/TTFT deadline)
    G->>R: health update (cooldown/open)
    G->>U: model=<fallback 1>
  end
  U-->>G: SSE chunks
  G-->>C: SSE chunks (model field = "coder", header x-governor-model)
  G--)G: enqueue request_log row
```

## 4. Key decisions

See `docs/adr/`:

- ADR-0001 Python + FastAPI
- ADR-0002 Postgres (durable) + Redis (hot state)
- ADR-0003 Decision models via 9Router + heuristic fallback; never block on them
- ADR-0004 Route only to concrete `chat` models; ignore combos/auto-routers/aliases
- ADR-0005 No fallback after the first streamed byte

## 5. Deployment

Docker Compose on **zidan** (next to 9Router, so upstream latency is loopback). Postgres and
Redis are the existing instances on **latitude** (DB `governor`, Redis DB index 3). Port
`20140`. Clients point at `http://zidan:20140/v1` with one of the public profiles:
`coder`, `coder-high`, `vision`, `text2image`, `systemone`, `agent`, `research`,
`long-context`, `reasoning`, or `document`. See `docs/OPERATIONS.md`.
