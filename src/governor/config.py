"""Configuration: YAML file (behaviour) + environment (secrets, DSNs).

Load with ``load_config()``. The YAML path defaults to ``config/governor.yaml`` and can be
overridden with ``GOVERNOR_CONFIG``.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

ModelClass = Literal["chat", "decision", "combo", "router", "alias", "preset", "batch", "special"]
Pattern = Literal["single", "cascade", "critique"]


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = Field(default=20140, ge=1, le=65535)
    rewrite_model_field: bool = True
    max_request_body_bytes: int = Field(default=8 * 1024 * 1024, ge=1024)


class UpstreamConfig(BaseModel):
    name: str = "9router"
    base_url: str = "http://zidan:20122/v1"
    connect_timeout_s: float = 5
    read_timeout_s: float = 300
    catalog_refresh_s: int = 900


class CatalogRule(BaseModel):
    model_config = {"populate_by_name": True}

    cls: ModelClass = Field(alias="class")
    id_regex: str | None = None
    owned_by: str | None = None


class TierConfig(BaseModel):
    default: Literal["free", "paid"] = "free"
    paid_prefixes: list[str] = Field(default_factory=list)


class CatalogConfig(BaseModel):
    rules: list[CatalogRule] = Field(default_factory=lambda: [CatalogRule(**{"class": "chat"})])
    tiers: TierConfig = Field(default_factory=TierConfig)
    free_suffixes: list[str] = Field(default_factory=lambda: [":free", "-free"])


class Requirements(BaseModel):
    tools: bool = False
    vision: bool = False
    min_context: int = 0
    search: bool = False
    reasoning: bool = False
    pdf: bool = False
    text2image: bool = False
    systemone: bool = False


class Weights(BaseModel):
    quality: float = Field(default=0.5, ge=0.0, le=1.0)
    reliability: float = Field(default=0.25, ge=0.0, le=1.0)
    latency: float = Field(default=0.15, ge=0.0, le=1.0)
    cost: float = Field(default=0.10, ge=0.0, le=1.0)


class ProfileConfig(BaseModel):
    description: str = ""
    requires: Requirements = Field(default_factory=Requirements)
    pattern: Pattern = "single"
    allow_paid: bool = False
    reasoning_effort: str | None = None
    weights: Weights = Field(default_factory=Weights)


class HeuristicConfidenceConfig(BaseModel):
    vision: float = 0.95
    agentic: float = 0.95
    debug: float = 0.90
    review: float = 0.90
    code_edit: float = 0.85
    code_gen: float = 0.85
    chat: float = 0.75


class DecisionConfig(BaseModel):
    enabled: bool = True
    timeout_ms: int = 1200
    cache_ttl_s: int = 600
    hard_prompt_tokens: int = 30000
    confidence_threshold: float = 0.6
    route_integration: Literal["off", "task_scores", "shadow", "canary"] = "task_scores"
    task_score_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    canary_percent: float = Field(default=0.0, ge=0.0, le=1.0)
    canary_model_id: str = ""
    canary_minimum_samples: int = Field(default=100, ge=1)
    canary_rollback_failure_rate: float = Field(default=0.20, ge=0.0, le=1.0)
    canary_rollback_window_s: int = Field(default=3600, ge=60)
    canary_stages: list[float] = Field(default_factory=lambda: [0.01, 0.05, 0.10, 0.25, 0.50, 1.0])
    canary_minimum_exposure: int = Field(default=100, ge=1)
    canary_auto_promote: bool = False
    canary_require_human_approval: bool = True
    shadow_sample_rate: float = Field(default=0.01, ge=0.0, le=1.0)
    shadow_budget_per_hour: int = Field(default=100, ge=0)
    shadow_budget_window_s: int = Field(default=3600, ge=60)
    shadow_ttl_s: int = Field(default=3600, ge=60)
    shadow_timeout_s: float = Field(default=15.0, gt=0)
    shadow_max_tokens: int = Field(default=128, ge=1, le=1024)
    shadow_allowed_profiles: list[str] = Field(
        default_factory=lambda: [
            "coder",
            "coder-high",
            "vision",
            "research",
            "long-context",
            "reasoning",
            "document",
        ]
    )
    heuristic_confidence: HeuristicConfidenceConfig = Field(
        default_factory=HeuristicConfidenceConfig
    )
    chain: list[str] = Field(default_factory=list)


class CircuitConfig(BaseModel):
    failure_threshold: int = 3
    open_for_s: int = 300


class HealthConfig(BaseModel):
    liveness_interval_s: int = 600
    active_set_size: int = 12
    full_sweep_interval_s: int = 1800
    sweep_concurrency: int = 8
    full_sweep_batch_size: int = 64
    pool_sweep_timeout_s: float = 5
    pool_sweep_initial_delay_s: int = 5
    capability_probe_on_discovery: bool = True
    capability_tool_probe_max_tokens: int = 64
    capability_vision_probe_max_tokens: int = 64
    circuit: CircuitConfig = Field(default_factory=CircuitConfig)
    quota_cooldown_default_s: int = 3600
    dead_recheck_s: int = 86400


class RoutingConfig(BaseModel):
    ttft_deadline_s: float = 25
    max_fallbacks: int = 3
    exploration_rate: float = 0.05
    session_pin_ttl_s: int = 7200
    context_safety_margin: float = 1.15
    prompt_chars_per_token: float = 3.5
    session_key_chars: int = 16
    decision_prompt_chars: int = 2000
    verified_capability_bonus: float = 0.05
    client_retry_ttl_s: int = 90


class EvalsConfig(BaseModel):
    schedule_cron: str = "30 3 * * *"
    top_k_per_profile: int = Field(default=8, ge=1, le=32)
    sandbox_timeout_s: int = Field(default=60, ge=1)
    replay_timeout_s: int = Field(default=300, ge=1)
    replay_concurrency: int = Field(default=2, ge=1)
    replay_max_models: int = Field(default=8, ge=1)


class StorageConfig(BaseModel):
    request_log_retention_days: int = Field(default=30, ge=1)
    route_trace_retention_days: int = Field(default=30, ge=1)
    probe_retention_days: int = Field(default=90, ge=1)
    health_event_retention_days: int = Field(default=30, ge=1)
    score_snapshot_retention_days: int = Field(default=365, ge=1)
    route_outcome_retention_days: int = Field(default=365, ge=1)
    shadow_evidence_retention_days: int = Field(default=30, ge=1)
    experiment_transition_retention_days: int = Field(default=365, ge=1)
    eval_retention_days: int = Field(default=365, ge=1)
    purge_interval_s: int = Field(default=86400, ge=60)


class RealtimeConfig(BaseModel):
    sse_interval_s: float = Field(default=2.0, ge=0.5)
    sse_keepalive_s: float = Field(default=15.0, ge=1.0)


class AlertConfig(BaseModel):
    stale_catalog_s: int = Field(default=3600, ge=60)
    recent_route_window_s: int = Field(default=600, ge=60)
    notification_interval_s: int = Field(default=300, ge=30)
    notification_cooldown_s: int = Field(default=300, ge=30)
    notification_timeout_s: float = Field(default=5.0, gt=0)


class ScoringConfig(BaseModel):
    bayesian_prior_count: int = 5
    eval_half_life_h: float = 168
    reliability_half_life_h: float = 6
    latency_window_h: float = 24
    ttft_budget_s: float = 8
    tokens_per_s_budget: float = 80
    recompute_interval_s: int = 60
    snapshot_interval_s: int = 900
    score_ttl_s: int = 600
    recalibration_min_samples: int = Field(default=30, ge=1)
    prior_version: str = "prior-v1"
    policy_version: str = "policy-v1"
    verified_model_prices: dict[str, dict[str, float]] = Field(default_factory=dict)
    unknown_paid_cost_score: float = Field(default=0.3, ge=0.0, le=1.0)
    verified_cost_reference_usd_per_million: float = Field(default=40.0, gt=0.0)


class ProfileControlConfig(BaseModel):
    maintenance: bool = False
    kill_switch: bool = False
    disabled_profiles: list[str] = Field(default_factory=list)
    maximum_disabled_profiles: int = Field(default=3, ge=0)
    rollback_cooldown_s: int = Field(default=300, ge=30)


class CostConfig(BaseModel):
    price_metadata_max_age_s: int = Field(default=86400, ge=60)
    quota_metadata_max_age_s: int = Field(default=300, ge=60)
    daily_paid_spend_usd: float = Field(default=0.0, ge=0.0)
    paid_spend_human_approved: bool = False
    paid_spend_approved_by: str = ""
    estimated_output_tokens: int = Field(default=512, ge=1)


class GovernorConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    upstream: UpstreamConfig = Field(default_factory=UpstreamConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    profiles: dict[str, ProfileConfig] = Field(default_factory=dict)
    priors: dict[str, dict[str, float]] = Field(default_factory=dict)
    decision: DecisionConfig = Field(default_factory=DecisionConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    evals: EvalsConfig = Field(default_factory=EvalsConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    alerts: AlertConfig = Field(default_factory=AlertConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    cost: CostConfig = Field(default_factory=CostConfig)
    controls: ProfileControlConfig = Field(default_factory=ProfileControlConfig)
    realtime: RealtimeConfig = Field(default_factory=RealtimeConfig)


class Secrets(BaseSettings):
    """Secrets and connection strings, read from env / .env only."""

    model_config = SettingsConfigDict(env_prefix="GOVERNOR_", env_file=".env", extra="ignore")

    upstream_api_key: str = ""
    api_keys: str = ""  # comma-separated keys clients must present; empty = no auth (LAN only)
    database_url: str = "postgresql+asyncpg://governor:governor@latitude:5432/governor"
    database_url_sync: str = "postgresql://governor:governor@latitude:5432/governor"
    redis_url: str = "redis://latitude:6379/3"
    redis_prefix: str = "gov"
    alert_webhook_url: str = ""
    upstream_api_key_ref: str = "env://GOVERNOR_UPSTREAM_API_KEY"
    api_keys_ref: str = "env://GOVERNOR_API_KEYS"
    database_url_ref: str = "env://GOVERNOR_DATABASE_URL"
    database_url_sync_ref: str = "env://GOVERNOR_DATABASE_URL_SYNC"
    redis_url_ref: str = "env://GOVERNOR_REDIS_URL"
    redis_prefix_ref: str = "env://GOVERNOR_REDIS_PREFIX"
    alert_webhook_url_ref: str = "env://GOVERNOR_ALERT_WEBHOOK_URL"

    def client_keys(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}

    def redis_key(self, *parts: str) -> str:
        prefix = self.redis_prefix.strip().strip(":")
        components = [prefix, *(part.strip().strip(":") for part in parts if part.strip())]
        return ":".join(component for component in components if component)


DEFAULT_CONFIG_PATH = Path("config/governor.yaml")


def load_config(path: str | Path | None = None) -> GovernorConfig:
    p = Path(path) if path else Path(os.environ.get("GOVERNOR_CONFIG") or DEFAULT_CONFIG_PATH)
    with p.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return GovernorConfig.model_validate(raw)


def validate_governor_config(raw: dict[str, Any]) -> tuple[str, ...]:
    """Validate schema and cross-field invariants; never infer missing policy."""
    issues: list[str] = []
    try:
        cfg = GovernorConfig.model_validate(raw)
    except ValidationError as exc:
        for error in exc.errors():
            location = ".".join(str(item) for item in error["loc"])
            issues.append(f"{location}: {error['msg']}")
        catalog_raw = raw.get("catalog")
        if isinstance(catalog_raw, dict):
            rules_raw = catalog_raw.get("rules")
            if isinstance(rules_raw, list):
                for rule_index, rule in enumerate(rules_raw):
                    if not isinstance(rule, dict):
                        continue
                    pattern = rule.get("id_regex")
                    if isinstance(pattern, str):
                        try:
                            re.compile(pattern)
                        except re.error as regex_exc:
                            issues.append(
                                f"catalog.rules[{rule_index}.id_regex]: invalid regex: {regex_exc}"
                            )
        decision_raw = raw.get("decision")
        if isinstance(decision_raw, dict):
            chain = decision_raw.get("chain")
            if isinstance(chain, list):
                duplicate = sorted(
                    model_id
                    for model_id in set(chain)
                    if isinstance(model_id, str) and chain.count(model_id) > 1
                )
                if duplicate:
                    issues.append("decision.chain: duplicate model IDs: " + ", ".join(duplicate))
        return tuple(sorted(set(issues)))

    for rule_index, rule in enumerate(cfg.catalog.rules):
        if rule.id_regex:
            try:
                re.compile(rule.id_regex)
            except re.error as exc:
                issues.append(f"catalog.rules[{rule_index}.id_regex]: invalid regex: {exc}")

    for profile_name, profile in cfg.profiles.items():
        weight = profile.weights
        total = weight.quality + weight.reliability + weight.latency + weight.cost
        if abs(total - 1.0) > 1e-6:
            issues.append(
                f"profiles.{profile_name}.weights: weights must sum to 1.0 (got {total:.3f})"
            )

    duplicate_decision_models = sorted(
        model_id for model_id in set(cfg.decision.chain) if cfg.decision.chain.count(model_id) > 1
    )
    if duplicate_decision_models:
        issues.append(
            "decision.chain: duplicate model IDs: " + ", ".join(duplicate_decision_models)
        )

    if cfg.routing.max_fallbacks < 0:
        issues.append("routing.max_fallbacks: must be non-negative")
    if cfg.health.circuit.failure_threshold < 1:
        issues.append("health.circuit.failure_threshold: must be at least 1")
    if cfg.health.circuit.open_for_s < 1:
        issues.append("health.circuit.open_for_s: must be at least 1")
    if cfg.routing.ttft_deadline_s <= 0:
        issues.append("routing.ttft_deadline_s: must be positive")
    if not cfg.scoring.prior_version.strip():
        issues.append("scoring.prior_version: must be non-empty")
    if not cfg.scoring.policy_version.strip():
        issues.append("scoring.policy_version: must be non-empty")
    if cfg.cost.paid_spend_human_approved:
        if cfg.cost.daily_paid_spend_usd <= 0:
            issues.append("cost.daily_paid_spend_usd: must be positive when spend is approved")
        if not cfg.cost.paid_spend_approved_by.strip():
            issues.append("cost.paid_spend_approved_by: required for paid spend approval")
    unknown_disabled_profiles = sorted(
        profile_name
        for profile_name in cfg.controls.disabled_profiles
        if profile_name not in cfg.profiles
    )
    if unknown_disabled_profiles:
        issues.append(
            "controls.disabled_profiles: unknown profiles: " + ", ".join(unknown_disabled_profiles)
        )
    if len(set(cfg.controls.disabled_profiles)) > cfg.controls.maximum_disabled_profiles:
        issues.append("controls.disabled_profiles: exceeds maximum_disabled_profiles")
    canary_stages = cfg.decision.canary_stages
    if (
        not canary_stages
        or any(stage < 0.0 or stage > 1.0 for stage in canary_stages)
        or canary_stages != sorted(set(canary_stages))
    ):
        issues.append("decision.canary_stages: stages must be non-empty, unique and ascending")
    unknown_shadow_profiles = sorted(
        profile_name
        for profile_name in cfg.decision.shadow_allowed_profiles
        if profile_name not in cfg.profiles
    )
    if unknown_shadow_profiles:
        issues.append(
            "decision.shadow_allowed_profiles: unknown profiles: "
            + ", ".join(unknown_shadow_profiles)
        )

    for profile_name, priors in cfg.priors.items():
        for pattern, prior in priors.items():
            if prior < 0.0 or prior > 1.0:
                issues.append(f"priors.{profile_name}.{pattern}: prior must be between 0 and 1")

    return tuple(sorted(set(issues)))
