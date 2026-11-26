"""Passive telemetry: one row per upstream leg into request_log (async, batched, never blocks
the request path), plus Prometheus metrics.

Signals recorded per leg: profile, route_id, model_id, task_type, decision source, pattern,
leg role (primary/fallback/draft/critic/escalation), status, failure class, ttft_ms,
total_ms, prompt/completion tokens, tokens/s, finish_reason, tool_json_valid, truncated,
client_retry (set later: same session + same last user message within 90 s marks the
previous route unsatisfactory).

Metrics: governor_requests_total{profile,model,outcome}, governor_ttft_seconds{model},
governor_fallbacks_total{profile}, governor_model_state{model,state}.
"""

# TODO(P1-T5): request_log writer (asyncio.Queue -> batch insert every 1 s or 100 rows)
# TODO(P2-T5): Prometheus metrics
