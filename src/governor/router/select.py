"""Route selection: primary + fallbacks.

Rules (docs/ROUTING.md §4.3):
1. Hard filter: profile requirements, request features (vision/tools/context), health routable.
2. Session pin: if the session's pinned model is still routable, use it (cache + consistency).
3. Otherwise highest score; with probability exploration_rate pick a promising
   under-observed model instead (never for coder-high).
4. Fallbacks: next best, preferring a *different provider* first, then a different family,
   so one provider outage cannot take out the whole chain.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Route:
    profile: str
    primary: str
    fallbacks: list[str] = field(default_factory=list)
    pattern: str = "single"
    reason: str = ""  # human-readable, logged and returned in x-governor-reason


# TODO(P1-T3): implement select_route(...)
