"""P1-T7 deployment artifact acceptance tests."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_exposes_governor_health_endpoint() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "EXPOSE 20140" in dockerfile
    assert "/healthz" in dockerfile


def test_compose_runs_governor_env_and_port() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "env_file: .env" in compose
    assert "20140:20140" in compose
    assert "zidan:host-gateway" in compose


def test_operations_contains_real_deployment_commands() -> None:
    operations = (ROOT / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")

    assert "uv run alembic upgrade head" in operations
    assert "docker compose up" in operations
    assert "/v1/models" in operations


def test_smoke_script_covers_models_and_all_profiles() -> None:
    smoke = (ROOT / "scripts" / "smoke.sh").read_text(encoding="utf-8")

    assert "/models" in smoke
    assert '"coder"' in smoke
    assert '"coder-high"' in smoke
    assert '"vision"' in smoke
    assert '"max_tokens":1' in smoke


def test_live_smoke_workflow_and_make_target_exist() -> None:
    workflow = (ROOT / ".github" / "workflows" / "live-smoke.yml").read_text(encoding="utf-8")
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "workflow_dispatch" in workflow
    assert "GOVERNOR_LIVE_TESTS" in workflow
    assert "tests/test_e2e_live.py" in workflow
    assert "live-smoke:" in makefile
