"""Refresh tests/fixtures/9router_models.json from the live upstream and print a summary.

    uv run python scripts/snapshot_models.py            # writes the fixture
    uv run python scripts/snapshot_models.py --dry-run  # summary only

Uses GOVERNOR_UPSTREAM_API_KEY and config/governor.yaml (upstream.base_url).
After refreshing, run `make test`: test_catalog.py pins counts on purpose, so update them
deliberately when the pool changes.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import httpx

from governor.catalog import parse_models
from governor.config import Secrets, load_config

FIXTURE = Path("tests/fixtures/9router_models.json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    key = Secrets().upstream_api_key
    headers = {"authorization": f"Bearer {key}"} if key else {}
    r = httpx.get(cfg.upstream.base_url.rstrip("/") + "/models", headers=headers, timeout=30)
    r.raise_for_status()
    payload = r.json()

    models = parse_models(payload, cfg.catalog)
    print(f"{len(models)} models")
    for cls, n in Counter(m.cls for m in models).most_common():
        print(f"  {cls:9s} {n}")
    print("decision models:", [m.id for m in models if m.cls == "decision"])

    if not args.dry_run:
        FIXTURE.write_text(json.dumps(payload))
        print(f"wrote {FIXTURE}")


if __name__ == "__main__":
    main()
