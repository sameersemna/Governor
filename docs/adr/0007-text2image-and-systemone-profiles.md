# ADR-0007: Text2image and System One pseudo-profiles

Status: accepted · 2026-11-28

## Context

9Router mixes chat-completion models with native text-to-image models and native
System One/decision models. Governor already exposes virtual profiles; users need
`text2image` and `systemone` as first-class virtual models.

## Decision

- Add `text2image` to the public `/v1/models` profile list.
- Reclassify image-output chat models as routable `chat` models only when their
  9Router capabilities declare `imageOutput: true`.
- Candidate filtering for `text2image` requires `image_output`; the profile may use
  paid image models.
- Add `systemone` to the public profile list.
- `systemone` routes only catalog `decision` models through the native
  `POST {base}/systemone` surface.
- `systemone` accepts custom `questions` from chat-completion request JSON and falls
  back to task/complexity questions when omitted.
- Chat UI exposes profile-specific controls: image preview/hints for `text2image` and
  JSON question editing for `systemone`.

## Consequences

Both profiles are visible in `/v1/models` and the Chat dropdown. Text2image routes
across concrete image-output chat models. Systemone never routes to general chat
models or combo/alias models, and returns typed native answers without extra routing.
