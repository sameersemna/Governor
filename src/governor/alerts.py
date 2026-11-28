"""Governor operational alert evaluation and bounded webhook delivery."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class AlertStatus:
    name: str
    severity: str
    active: bool
    detail: str


def evaluate_governor_alerts(state: Any, *, now: float | None = None) -> list[AlertStatus]:
    current = time.time() if now is None else now
    cfg = getattr(state, "cfg", None)
    alert_cfg = getattr(cfg, "alerts", None)
    stale_catalog_s = (
        int(getattr(alert_cfg, "stale_catalog_s", 3600)) if alert_cfg is not None else 3600
    )
    recent_window_s = (
        int(getattr(alert_cfg, "recent_route_window_s", 600)) if alert_cfg is not None else 600
    )

    alerts: list[AlertStatus] = []
    catalog_loaded_at = float(getattr(state, "catalog_loaded_at", 0.0) or 0.0)
    if catalog_loaded_at > 0 and current - catalog_loaded_at > stale_catalog_s:
        alerts.append(
            AlertStatus(
                name="catalog-stale",
                severity="warning",
                active=True,
                detail="model catalog snapshot is older than the configured stale threshold",
            )
        )

    quarantined_value: object = getattr(state, "quarantined_models", set())
    quarantined: set[str] = (
        {str(item) for item in quarantined_value if isinstance(item, str)}
        if isinstance(quarantined_value, (set, frozenset, list, tuple))
        else set()
    )
    alerts.append(
        AlertStatus(
            name="catalog-quarantine",
            severity="warning",
            active=bool(quarantined),
            detail=(
                f"{len(quarantined)} catalog model(s) are quarantined"
                if quarantined
                else "no catalog models are quarantined"
            ),
        )
    )

    route_decisions = getattr(state, "route_decisions", {}) or {}
    route_legs = getattr(state, "route_legs", {}) or {}
    no_candidates = 0
    fallback_exhaustion = 0
    midstream_protocol = 0
    for route_id, legs in route_legs.items():
        decision = route_decisions.get(route_id, {})
        created_at = float(decision.get("created_at", 0.0) or 0.0)
        if created_at and current - created_at > recent_window_s:
            continue
        for leg in legs if isinstance(legs, list) else []:
            if not isinstance(leg, dict):
                continue
            status = str(leg.get("status") or "")
            failure = str(leg.get("failure") or "")
            if status == "no_candidates" or failure == "no_candidates":
                no_candidates += 1
            if status == "upstream_failed" or failure == "upstream_failed":
                fallback_exhaustion += 1
            if failure == "protocol" or status == "protocol_error":
                midstream_protocol += 1

    decision_timeouts = 0
    for decision in route_decisions.values():
        if not isinstance(decision, dict):
            continue
        created_at = float(decision.get("created_at", 0.0) or 0.0)
        if created_at and current - created_at > recent_window_s:
            continue
        if decision.get("timeout") is True:
            decision_timeouts += 1

    alerts.extend(
        [
            AlertStatus(
                name="no-candidates",
                severity="critical",
                active=no_candidates > 0,
                detail=f"{no_candidates} no-candidate route leg(s) in the recent window",
            ),
            AlertStatus(
                name="fallback-exhaustion",
                severity="critical",
                active=fallback_exhaustion > 0,
                detail=f"{fallback_exhaustion} upstream-failed route leg(s) in the recent window",
            ),
            AlertStatus(
                name="decision-timeouts",
                severity="warning",
                active=decision_timeouts > 0,
                detail=f"{decision_timeouts} decision timeout(s) in the recent window",
            ),
            AlertStatus(
                name="midstream-protocol",
                severity="critical",
                active=midstream_protocol > 0,
                detail=f"{midstream_protocol} midstream protocol failure(s) in the recent window",
            ),
        ]
    )
    return alerts


async def send_alert_webhook(
    url: str,
    alerts: list[AlertStatus],
    *,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    active = [alert for alert in alerts if alert.active]
    if not url or not active:
        return False
    payload = {
        "alerts": [
            {
                "name": alert.name,
                "severity": alert.severity,
                "active": alert.active,
                "detail": alert.detail,
            }
            for alert in active
        ]
    }
    async with httpx.AsyncClient(
        transport=transport,
        timeout=timeout_s,
    ) as client:
        response = await client.post(url, json=payload)
        return 200 <= response.status_code < 300
