# Governor

A self-hosted, OpenAI-compatible **model governor** that sits on top of
[9Router](https://github.com/decolua/9router). It keeps a live, measured ranking of every
upstream model (working? how fast? how good at what?) and serves three virtual models:

| Model | For |
|---|---|
| `coder` | Everyday coding and agent tool loops. Free models, streaming, single best model. |
| `coder-high` | Hard problems. Paid models allowed; may cascade or critique across models. |
| `vision` | Screenshots, UI, diagrams, OCR. |

Point any OpenAI-compatible tool at `http://zidan:20140/v1`, pick `coder`, and Governor
chooses the upstream model for each request, falling back automatically when free-tier
models hit quota or break.

```
client ──► Governor :20140 ──► 9Router :20122 ──► 600+ provider models
              │  ▲
     Redis (hot state)   Postgres (history, evals)   Jev/Clef decision models (via 9Router)
```

## How it decides

1. **Catalog**: reads 9Router `/v1/models`, classifies each entry (chat / decision / combo /
   auto-router / alias / batch / special). Only concrete chat models are routed to.
2. **Health**: per-model state machine (healthy, degraded, circuit open, quota cooldown,
   dead), fed by real traffic and tiny probes.
3. **Decision**: a System One model (Jev/Clef) classifies the task (debug, code_gen,
   agentic, vision_ui, …) and its complexity within 1.2 s; heuristics if that fails.
4. **Score**: quality (priors + evals + passive signals) × reliability × latency × cost,
   per profile and task type.
5. **Execute**: single model with pre-first-byte fallback, or cascade/critique for
   `coder-high`.

## Quick start (dev)

```bash
uv sync
make check          # ruff + mypy --strict + pytest
cp .env.example .env
make run            # serves on :20140
```

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Routing, ranking, health](docs/ROUTING.md)
- [Data model](docs/DATA_MODEL.md)
- [API](docs/API.md)
- [Upstream model pool analysis](docs/MODEL_POOL.md)
- [Roadmap & open questions](docs/ROADMAP.md)
- [Operations](docs/OPERATIONS.md)
- [ADRs](docs/adr/)
- Contributors and coding agents: [AGENTS.md](AGENTS.md)

## Prior art

GitHub Copilot Fusion / Project HydraFusion (single / cascade / critique patterns),
RouteLLM, Arch-Router, LiteLLM router, Bifrost.
