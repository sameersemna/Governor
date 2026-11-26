"""Routing: request features -> candidate filter -> decision -> scoring -> pattern execution.

Modules:
    features   Cheap deterministic request features (images? tools? tokens? session key)
    decision   Typed task classification via System One models (Jev/Clef) + heuristic fallback
    scoring    Rank candidates per profile/task from priors, evals, telemetry, health
    select     Choose primary + diverse fallback list; session pinning; exploration
    patterns   Execute single / cascade / critique
"""
