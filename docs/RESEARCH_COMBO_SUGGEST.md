## Live catalog facts

I queried `http://zidan:20122/v1/models` and found **626 live entries**; the repository snapshot contains 625.

Relevant capability counts:

- **452** chat-routable models declare tools
- **275** chat-routable models declare reasoning
- **95** chat-routable models declare search
- **144** chat-routable models support at least 1M context
- **88** support 1,048,576 context
- **24** chat-routable models declare PDF support
- **40** declare audio input
- **65** declare video input
- **9** declare image output
- **119** chat-routable entries are classified as free
- No embedding, reranking, transcription, text-to-speech, or video-generation entries were found
- Guard/safety entries exist, but are currently cataloged as `special`, so Governor should not route them as chat

These are declared capabilities, not proof that every upstream call succeeds.

## My ranked recommendations

| Rank | Pseudo-model | Candidate pool | Assessment |
|---|---|---:|---|
| 1 | `agent` | 452 chat/tool models | General-purpose tool agents, distinct from coding-only `coder` |
| 2 | `research` | 95 chat/search models | Web/search synthesis; strongest capability-gap candidate |
| 3 | `long-context` | 144 models at 1M+ context | Useful for repositories, transcripts, and large documents |
| 4 | `reasoning` | 275 reasoning models | General mathematical, planning, and analytical reasoning |
| 5 | `document` | 24 PDF/chat models | PDFs, OCR, extraction, and document analysis |
| 6 | `fast` / `cheap` | 119 free chat models | Separate latency and cost objectives |
| 7 | `audio-chat` / `video-chat` | 40 / 65 models | Only after media-input protocol tests |

### Highest-confidence next profiles

1. **`agent`**
   - Require `tools=true`
   - Permit single or cascade patterns
   - Preserve tool-call state across retries
   - Do not replay side-effecting tools during escalation

2. **`research`**
   - Require declared search capability
   - Combine search and synthesis when possible
   - Expose sources and search attempts
   - Do not assume the cataloged Sonar models are usable merely because `/sonar` appears in their names

3. **`long-context`**
   - Require at least 1M context for the profile
   - Route based on actual prompt size rather than only model preference
   - A separate 128K tier would overlap `coder-high`

4. **`reasoning`**
   - Require `reasoning=true`
   - Keep effort levels configurable
   - Use outcome and latency evidence because `coder-high` already overlaps this pool

5. **`document`**
   - Require PDF or verified document/OCR support
   - Prefer models combining PDF, vision, and large context
   - Candidate examples include Gemini, Claude, Mistral, and Muse models

### Deferred profiles

- **`safety/moderate`**: only 3 guard/safety entries, currently `special`, and no verified moderation endpoint was found.
- **`embed/text`**: no live embedding entries found.
- **`rerank`**: no live reranking entries found.
- **`audio/transcribe`** and **`audio/speak`**: no TTS or transcription entries found.
- **`image/edit`** or **`video/generate`**: no verified edit or video-output capability found.

## Evidence from real implementations

GitHub and documentation support the distinction between these profile types:

- LiteLLM separates aliases, model groups, routing groups, fallback groups, and deployment IDs: [name resolution](https://docs.litellm.ai/docs/router/learn/names)
- RouteLLM implements pseudo-model names such as `router-<router>-<threshold>` and explicitly limits itself to first-turn routing: [controller implementation](https://github.com/lm-sys/RouteLLM/blob/main/routellm/controller.py)
- Claude Code Router separates default, background, planning, long-context, web-search, and image scenarios: [routing configuration](https://github.com/musistudio/claude-code-router/blob/c73fe0d4/docs/docs/server/config/routing.md)
- vLLM Semantic Router separates Chat, Responses, Images, native System One, and backend `api_format`; capability support is still backend-specific: [protocol compatibility](https://github.com/vllm-project/semantic-router/blob/main/website/docs/installation/protocol-compatibility.md)
- Open-source gateways such as [FreeLLMAPI-Extended](https://github.com/SeyhmusKaya/freellmapi-extended) and [mini-llm-gateway](https://github.com/yyykf/mini-llm-gateway) demonstrate health-aware fallback, weighted routing, aliases, and cooldowns.

Stack Overflow contributed less independent architecture evidence. The useful findings were provider-qualified model names and image URL accessibility, not a validated automatic-routing algorithm: [LiteLLM provider qualification](https://stackoverflow.com/questions/79111773/litellm-badrequesterror-llm-provider-not-provided-pass-in-the-llm-provider-you), [vision image URL handling](https://stackoverflow.com/questions/79563033/passing-image-in-google-drive-to-multimodal-llm).

## My recommendation

Build in this order:

1. `agent`
2. `research`
3. `long-context`
4. `reasoning`
5. `document`

Defer embeddings, reranking, speech, and moderation until 9Router exposes verified endpoint support and `chat`-class candidates. Fast and cheap should be separate routing policies, and cheap should not be claimed until verified cost data exists.