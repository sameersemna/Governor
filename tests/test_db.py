"""P1-T5 PostgreSQL repository tests."""

from __future__ import annotations

import os

import pytest

from governor.catalog import parse_models
from governor.config import GovernorConfig
from governor.db import create_database_engine
from governor.db.repositories import CatalogRepository


@pytest.mark.postgres
async def test_catalog_repository_syncs_snapshot(
    cfg: GovernorConfig,
    models_payload: dict[str, object],
) -> None:
    database_url = os.environ.get("GOVERNOR_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("GOVERNOR_TEST_DATABASE_URL is not set")

    engine = create_database_engine(database_url)
    try:
        models = parse_models(models_payload, cfg.catalog)
        repository = CatalogRepository(engine)
        summary = await repository.sync_catalog(
            cfg.upstream.name,
            cfg.upstream.base_url,
            models,
        )
        assert summary.seen == 625
    finally:
        await engine.dispose()
