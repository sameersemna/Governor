#!/usr/bin/env bash
set -uo pipefail

BASE_URL="${GOVERNOR_SMOKE_BASE_URL:-http://127.0.0.1:14407/v1}"
VISION_IMAGE="${GOVERNOR_SMOKE_VISION_IMAGE:-evals/assets/gov42.png}"

echo "Governor models:"
curl --fail --silent --show-error --max-time 30 "${BASE_URL}/models" | jq .

PROFILES=("coder" "coder-high" "vision")
for MODEL in "${PROFILES[@]}"; do
  echo "Testing ${MODEL} (non-stream, max_tokens 1):"
  curl --silent --show-error --max-time 180 \
    -H "Content-Type: application/json" \
    -d "{
      \"model\":\"${MODEL}\",
      \"messages\":[{\"role\":\"user\",\"content\":\"Reply with exactly: ${MODEL} ready\"}],
      \"stream\":false,
      \"max_tokens\":1
    }" \
    "${BASE_URL}/chat/completions" | jq .
done

echo "Testing coder (stream):"
curl --silent --show-error --no-buffer --max-time 180 \
  -H "Content-Type: application/json" \
  -d '{
    "model":"coder",
    "messages":[{"role":"user","content":"Reply with exactly: hello"}],
    "stream":true,
    "max_tokens":1
  }' \
  "${BASE_URL}/chat/completions"

if [[ -f "${VISION_IMAGE}" ]] && command -v base64 >/dev/null 2>&1; then
  echo "Testing vision:"
  IMAGE_DATA=$(base64 -w0 "${VISION_IMAGE}")
  curl --silent --show-error --max-time 180 \
    -H "Content-Type: application/json" \
    -d "{
      \"model\":\"vision\",
      \"messages\":[
        {\"role\":\"user\",\"content\":[
          {\"type\":\"text\",\"text\":\"Read the number in this image\"},
          {\"type\":\"input_image\",\"image_url\":\"data:image/png;base64,${IMAGE_DATA}\"}
        ]}
      ],
      \"stream\":false,
      \"max_tokens\":1
    }" \
    "${BASE_URL}/chat/completions" | jq .
fi
