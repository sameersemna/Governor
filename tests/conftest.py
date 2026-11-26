from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from governor.catalog import UpstreamModel, parse_models
from governor.config import GovernorConfig, load_config
from tests.fakes.fake_upstream import FakeUpstream

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    live_skip = pytest.mark.skip(reason="live test; set GOVERNOR_LIVE_TESTS=1")
    postgres_skip = pytest.mark.skip(
        reason="Postgres test; set GOVERNOR_TEST_DATABASE_URL",
    )
    for item in items:
        if "live" in item.keywords and os.environ.get("GOVERNOR_LIVE_TESTS") != "1":
            item.add_marker(live_skip)
        if "postgres" in item.keywords and not os.environ.get("GOVERNOR_TEST_DATABASE_URL"):
            item.add_marker(postgres_skip)


@pytest.fixture(scope="session")
def cfg() -> GovernorConfig:
    return load_config(ROOT / "config" / "governor.yaml")


@pytest.fixture(scope="session")
def models_payload() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "9router_models.json").read_text())
    return data


@pytest.fixture(scope="session")
def catalog(cfg: GovernorConfig, models_payload: dict[str, Any]) -> list[UpstreamModel]:
    return parse_models(models_payload, cfg.catalog)


@pytest.fixture
def fake_upstream() -> FakeUpstream:
    return FakeUpstream()
