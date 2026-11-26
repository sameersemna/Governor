"""Execution patterns, borrowed from GitHub's HydraFusion design.

single    one model, streamed. Fallback only before first byte.
cascade   cheap model drafts (non-streamed) -> quality gate -> accept or escalate to a stronger
          model. Gate = decision model question "is this draft sufficient? yes/no" plus hard
          checks (non-empty, finish_reason != length, tool-call JSON parses).
critique  drafter -> critic from a *different family* reviews (no tools) -> drafter revises
          once. Used for task_type == review on coder-high only.

Choose the least complex pattern likely to meet the quality bar. Cascade/critique buffer
output; when the client asked for stream=true, the final answer is replayed as SSE chunks.
Every leg has its own timeout and is fully accounted in request_log (one row per leg,
same route_id).
"""

# TODO(P1-T4): single (streaming + non-streaming) with pre-first-byte fallback
# TODO(P3-T2): cascade
# TODO(P3-T3): critique
