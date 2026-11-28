"""Validate Governor configuration without starting the service."""

from __future__ import annotations

import argparse
import json
import sys

import yaml

from governor.config import validate_governor_config


def main() -> int:
    parser = argparse.ArgumentParser(prog="validate-governor-config")
    parser.add_argument(
        "path",
        nargs="?",
        default="config/governor.yaml",
        help="Governor YAML configuration path",
    )
    args = parser.parse_args()
    try:
        with open(args.path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError) as exc:
        print(json.dumps({"valid": False, "issues": [f"yaml: {exc}"]}))
        return 1
    if not isinstance(raw, dict):
        print(json.dumps({"valid": False, "issues": ["root: configuration must be a mapping"]}))
        return 1
    issues = validate_governor_config(raw)
    result = {"valid": not issues, "issues": list(issues)}
    print(json.dumps(result, sort_keys=True))
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
