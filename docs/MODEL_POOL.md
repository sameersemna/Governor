# Upstream model pool (9Router snapshot, 2026-11-26)

Source: `tests/fixtures/9router_models.json` (625 entries from `GET http://zidan:20122/v1/models`).
Regenerate the snapshot with `make snapshot`; tables below came from `governor.catalog`.

## What 9Router gives us

Every entry has a rich `capabilities` object (vision, tools, reasoning, pdf, search,
`contextWindow`, `maxOutput`, `thinkingFormat`, …) plus `context_length`,
`max_completion_tokens` and often `thinking_levels`. Governor uses these as **declared**
capabilities and verifies tools/vision with probes (P2-T2). Things to watch:

- All `kimchi/*` models declare `tools: false`, so they are excluded from `coder` until a
  probe proves otherwise.
- `combo` entries (`free-*`) are 9Router's own fallback chains. Routing to them would hide
  which model answered, so Governor never uses them (ADR-0004).
- 16 auto-routers (`kimchi/auto`, `cl/openrouter/fusion`, `kc/kilo-auto/free`, `cu/default`, …)
  are opaque for the same reason.
- 75 `:batch` variants are batch-API entries, not interactive.

## Classification

| Class | Count | Routed? |
|---|---|---|
| `chat` | 455 | yes |
| `batch` | 75 | no |
| `special` | 33 | no |
| `alias` | 18 | no |
| `router` | 16 | no |
| `combo` | 14 | no |
| `preset` | 8 | no |
| `decision` | 6 | decision client only |

### Chat models by provider prefix

| Prefix | Chat models | Tier (config) | tools | vision |
|---|---|---|---|---|
| `cl` | 356 | paid 335, free 21 | 356 | 160 |
| `openrouter` | 19 | free 19 | 19 | 5 |
| `nvidia` | 14 | free 14 | 11 | 4 |
| `kimchi` | 11 | free 11 | 0 | 9 |
| `kc` | 11 | free 11 | 11 | 3 |
| `cf` | 10 | free 10 | 10 | 1 |
| `gemini` | 9 | free 9 | 9 | 9 |
| `oc` | 9 | free 9 | 9 | 5 |
| `cu` | 7 | free 7 | 7 | 7 |
| `ollama` | 3 | free 3 | 3 | 0 |
| `ps` | 2 | free 2 | 2 | 0 |
| `agnes` | 2 | free 2 | 2 | 2 |
| `mistral` | 1 | free 1 | 1 | 0 |
| `groq` | 1 | free 1 | 1 | 0 |

### Profile candidate pools (static filter, before health)

| Profile | Candidates | Distinct families |
|---|---|---|
| `coder` | 106 | 76 |
| `coder-high` | 441 | 372 |
| `vision` | 49 | 40 |
| `text2image` | 9 | 9 |
| `systemone` | 6 | 3 |
| `agent` | 106 | 76 |
| `research` | 15 | 15 |
| `long-context` | 25 | 25 |
| `reasoning` | 81 | 59 |
| `document` | 10 | 10 |

### Same model, several providers (top families among chat models)

- `nemotron-3-ultra-550b-a55b` ×6: `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nvidia/nemotron-3-ultra-550b-a55b`, `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`, `cl/nvidia/nemotron-3-ultra-550b-a55b`, `cl/nvidia/nemotron-3-ultra-550b-a55b:free`, `kc/nvidia/nemotron-3-ultra-550b-a55b:free`
- `nemotron-3.5-lightning` ×6: `openrouter/nvidia/nemotron-3.5-lightning:free`, `cl/nvidia/nemotron-3.5-lightning`, `cl/nvidia/nemotron-3.5-lightning:free`, `cl/nvidia/nemotron-3.5-lightning-free`, `kc/nvidia/nemotron-3.5-lightning:free`, `oc/nemotron-3.5-lightning-free`
- `nemotron-3-nano-omni-30b-a3b-reasoning` ×5: `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `nvidia/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, `cl/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, `kc/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`
- `nemotron-3.5-super-vl` ×5: `openrouter/nvidia/nemotron-3.5-super-vl:free`, `cl/nvidia/nemotron-3.5-super-vl`, `cl/nvidia/nemotron-3.5-super-vl:free`, `cl/cline-free/nemotron-3.5-super-vl`, `kc/nvidia/nemotron-3.5-super-vl:free`
- `gemma-4-31b-it` ×4: `gemini/gemma-4-31b-it`, `openrouter/google/gemma-4-31b-it:free`, `cl/google/gemma-4-31b-it`, `cl/google/gemma-4-31b-it:free`
- `laguna-xs-2.1` ×4: `nvidia/poolside/laguna-xs-2.1`, `ps/laguna-xs-2.1`, `openrouter/poolside/laguna-xs-2.1:free`, `cl/poolside/laguna-xs-2.1:free`
- `nemotron-3-super-120b-a12b` ×4: `nvidia/nvidia/nemotron-3-super-120b-a12b`, `openrouter/nvidia/nemotron-3-super-120b-a12b:free`, `cl/nvidia/nemotron-3-super-120b-a12b`, `cl/nvidia/nemotron-3-super-120b-a12b:free`
- `muse-spark-1.3` ×4: `cl/meta/muse-spark-1.3-contributor`, `cl/meta/muse-spark-1.3`, `cl/cline-free/muse-spark-1.3-contributor`, `oc/muse-spark-1.3-contributor-free`
- `laguna-s-2.1` ×3: `ps/laguna-s-2.1`, `openrouter/poolside/laguna-s-2.1:free`, `cl/poolside/laguna-s-2.1:free`
- `gemma-4-26b-a4b-it` ×3: `openrouter/google/gemma-4-26b-a4b-it:free`, `cl/google/gemma-4-26b-a4b-it`, `cl/google/gemma-4-26b-a4b-it:free`

### Decision models

- `openrouter/typesafe/jev-1.13`
- `ollama/clef`
- `ollama/clef-flash`
- `ollama/clef:cloud`
- `cf/@cf/cloudflare/clef-flash`
- `oc/jev-1.13-free`

## Implications

- `coder` (free + tools) has ~106 candidates across 76 families. Plenty of choice, but most
  are free tiers with quotas, so health/cooldown tracking matters more than raw ranking.
- `cl` dominates (356 chat models, mostly assumed paid), including the strongest coders
  (Claude 5.5, GPT-5.2-codex, Qwen3-coder). That's why `coder-high` allows paid models.
  The pragmatic default assumes only `cl` is paid; verified billing for other prefixes
  is still pending real account/provider data.
- The same family is often offered by 3–6 providers (e.g. nemotron-3-ultra). Fallback
  selection prefers a different provider before a different family, so a provider outage
  doesn't take down the whole chain.
- Decision models available: two Jev 1.13 routes (`oc/`, `openrouter/`) and four Clef
  routes (`ollama/`, `cf/`). P2-T1 verified that they use the native System One
  `/v1/systemone` endpoint rather than normal chat completions.
- Capability pseudo-model pools are free-only chat routes:
  `agent` requires tools, `research` requires search, `long-context` requires at least
  1,048,576 context, `reasoning` requires declared reasoning, and `document` requires PDF
  support. The snapshot-based static candidate counts are listed above; health and live
  probes further reduce the usable pool per request.
