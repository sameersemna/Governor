"""Call Governor's OpenAI-compatible endpoints."""

from __future__ import annotations

import argparse
import json

import httpx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:14407/v1")
    parser.add_argument("--model", default="coder")
    parser.add_argument("--prompt", default="Reply with exactly: hello from Governor")
    parser.add_argument("--stream", action="store_true")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    with httpx.Client(timeout=30) as client:
        models = client.get(f"{base_url}/models")
        print("GET /models:", models.status_code)
        print(json.dumps(models.json(), indent=2)[:4000])

        body = {
            "model": args.model,
            "messages": [{"role": "user", "content": args.prompt}],
            "stream": args.stream,
        }
        response = client.post(f"{base_url}/chat/completions", json=body)
        print("POST /chat/completions:", response.status_code)
        print(response.text[:4000])


if __name__ == "__main__":
    main()
