# ADR-0010: Catalog reconciliation and quarantine

Status: accepted · 2026-11-28

## Context

9Router catalog membership and model capabilities can change independently of Governor
configuration. Existing refresh/sync behavior updates the catalog and durable model rows,
but a newly discovered or materially changed model could become routable without a separate
approval state.

## Decision

- Compare each live catalog snapshot with the last known model fingerprint.
- Reconcile additions, removals and identity/class/capability/provider/context drift.
- Put additions, removals and drift into a catalog-excluded state until explicitly approved.
- Preserve the first catalog snapshot as a baseline rather than quarantining every known model
  on initial startup.
- Preserve manual admin bans separately from catalog quarantine.
- Exclude quarantined, removed and manually banned models from live routing and liveness sweeps.
- Expose reconciliation status plus approve/quarantine actions in the admin API and UI.
- Persist exclusion reason and state through the existing `models.excluded` fields.

## Consequences

Catalog changes become visible before they affect traffic. A changed model cannot silently
replace an approved capability contract. Approved baseline models remain usable, while new or
drifted IDs require explicit approval. Database failure leaves in-memory reconciliation active
and does not fail a client request.
