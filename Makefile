.PHONY: install fmt lint type test check coverage run snapshot probe-decision validate-config live-smoke up down db-init

install:
	uv sync

fmt:
	uv run ruff format src tests scripts
	uv run ruff check --fix src tests scripts

lint:
	uv run ruff format --check src tests scripts
	uv run ruff check src tests scripts

type:
	uv run mypy

test:
	uv run pytest -q

# The gate every change must pass (Copilot: run this before saying a task is done)
check: lint type test

coverage:
	uv run --with coverage python -m coverage erase
	uv run --with coverage python -m coverage run -m pytest -q
	uv run --with coverage python -m coverage report -m

run:
	uv run governor

snapshot:
	uv run python scripts/snapshot_models.py

probe-decision:
	uv run python scripts/probe_decision_model.py

validate-config:
	uv run python scripts/validate_config.py

live-smoke:
	GOVERNOR_LIVE_TESTS=1 uv run pytest -q tests/test_e2e_live.py

up:
	docker compose up -d --build

down:
	docker compose down

db-init:
	psql "$${GOVERNOR_DATABASE_URL_SYNC}" -f migrations/0001_init.sql
