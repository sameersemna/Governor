# ADR-0013: Retention and purge

Status: accepted · 2026-11-28

## Context

Governor stores request legs, route traces, probe results, health events, scores, outcomes
and evaluation data in Postgres. Storage.retention was configured but no bounded purge job
removed expired operational records.

## Decision

- Add separate retention windows for request logs, route traces, probes, health events,
  score snapshots, route outcomes and eval records.
- Run purge on a configurable scheduler interval.
- Delete only records older than the cutoff for that data class.
- Delete eval results before eval runs to preserve foreign-key correctness.
- Expose manual purge/status APIs and a Settings UI status surface.
- Persist the last purge status and summary in process state.

## Consequences

Data lifecycle is bounded and auditable. Purge remains an off-request background operation
and database failure is logged without affecting client requests. Legal holds or longer
archive requirements require a separate audit/hold policy.
