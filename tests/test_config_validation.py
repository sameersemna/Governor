"""P4-T2 configuration validation tests."""

from __future__ import annotations

from governor.config import GovernorConfig, validate_governor_config


def test_current_governor_config_is_valid(cfg: GovernorConfig) -> None:
    issues = validate_governor_config(cfg.model_dump(mode="python"))
    assert issues == ()


def test_config_validation_rejects_invalid_weight_sum_regex_and_duplicate_chain(
    cfg: GovernorConfig,
) -> None:
    raw = cfg.model_dump(mode="python")
    raw["server"]["port"] = 0
    raw["profiles"]["coder"]["weights"]["quality"] = 2.0
    raw["profiles"]["coder"]["weights"]["reliability"] = 2.0
    raw["profiles"]["coder"]["weights"]["latency"] = 2.0
    raw["profiles"]["coder"]["weights"]["cost"] = 2.0
    raw["catalog"]["rules"][0]["id_regex"] = "["
    raw["decision"]["chain"] = [
        "oc/jev-1.13-free",
        "oc/jev-1.13-free",
    ]

    issues = validate_governor_config(raw)

    assert any("server.port" in issue for issue in issues)
    assert any("weights" in issue for issue in issues)
    assert any("catalog.rules" in issue for issue in issues)
    assert any("decision.chain" in issue for issue in issues)


def test_config_validation_rejects_unordered_canary_stages(
    cfg: GovernorConfig,
) -> None:
    raw = cfg.model_dump(mode="python")
    raw["decision"]["canary_stages"] = [0.10, 0.01, 0.10]

    issues = validate_governor_config(raw)

    assert any("canary_stages" in issue for issue in issues)


def test_config_validation_rejects_paid_spend_approval_without_limit(
    cfg: GovernorConfig,
) -> None:
    raw = cfg.model_dump(mode="python")
    raw["cost"]["paid_spend_human_approved"] = True
    raw["cost"]["daily_paid_spend_usd"] = 0.0
    raw["cost"]["paid_spend_approved_by"] = ""

    issues = validate_governor_config(raw)

    assert any("daily_paid_spend_usd" in issue for issue in issues)
    assert any("paid_spend_approved_by" in issue for issue in issues)
