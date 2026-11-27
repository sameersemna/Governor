#!/usr/bin/env bash
set -uo pipefail

BASE_URL="${GOVERNOR_BASE_URL:-http://127.0.0.1:20140}"
API_KEY="${GOVERNOR_API_KEY:-}"
MODELS=(coder coder-high vision)
TIMEOUT="${GOVERNOR_TEST_TIMEOUT:-180}"

if [[ "$#" -gt 0 ]]; then
  MODELS=("$@")
fi

BASE_URL="${BASE_URL%/}"
if [[ "$BASE_URL" != */v1 ]]; then
  BASE_URL="${BASE_URL}/v1"
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "error: curl is required" >&2
  exit 2
fi
if ! command -v jq >/dev/null 2>&1; then
  echo "error: jq is required" >&2
  exit 2
fi

AUTH_ARGS=()
if [[ -n "$API_KEY" ]]; then
  AUTH_ARGS=(-H "Authorization: Bearer ${API_KEY}")
fi

echo "Checking Governor API: ${BASE_URL}"
if ! curl --fail --silent --show-error --max-time 30 \
  "${AUTH_ARGS[@]}" \
  "${BASE_URL}/models" | jq .; then
  echo "error: cannot list models at ${BASE_URL}/models" >&2
  exit 1
fi

FAILED=0
for MODEL in "${MODELS[@]}"; do
  echo
  echo "Testing ${MODEL}..."

  RESPONSE_FILE=$(mktemp)
  HEADERS_FILE=$(mktemp)
  HTTP_STATUS=$(curl --silent --show-error --max-time "$TIMEOUT" \
    -D "$HEADERS_FILE" \
    -o "$RESPONSE_FILE" \
    -w "%{http_code}" \
    -H "Content-Type: application/json" \
    "${AUTH_ARGS[@]}" \
    -d "{
      \"model\":\"${MODEL}\",
      \"messages\":[{\"role\":\"user\",\"content\":\"Reply with exactly: ${MODEL} ready\"}],
      \"stream\":false,
      \"max_tokens\":1
    }" \
    "${BASE_URL}/chat/completions")

  echo "HTTP ${HTTP_STATUS}"
  grep -iE '^x-governor-(model|route-id|fallbacks|reason):' "$HEADERS_FILE" | tr -d '\r' || true
  jq . "$RESPONSE_FILE" 2>/dev/null || cat "$RESPONSE_FILE"

  if [[ "$HTTP_STATUS" != "200" ]]; then
    FAILED=1
  fi

  rm -f "$RESPONSE_FILE" "$HEADERS_FILE"
done

exit "$FAILED"
