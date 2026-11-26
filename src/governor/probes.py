"""Active probes. Free-tier quotas are precious: keep probes tiny and rare.

liveness     {"messages":[{"role":"user","content":"Reply with OK"}],"max_tokens":1}
             active set every health.liveness_interval_s; full pool once per day, staggered,
             concurrency health.sweep_concurrency.
capability   on discovery of a new model id, verify declared flags:
             tools  -> one forced function call, arguments must parse as JSON
             vision -> tests/fixtures/probe_image.png (text "GOV 42"), answer must contain 42
             Result stored as capabilities.verified_* (declared stays as 9Router reported).
             Note: all kimchi/* models declare tools=false; the probe decides for real.

Every probe writes a probe_results row and feeds health.on_success / on_failure.
"""

# TODO(P1-T6): liveness probes + scheduler wiring
# TODO(P2-T2): capability probes
