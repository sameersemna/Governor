"""HTTP API.

openai.py  POST /v1/chat/completions (stream + non-stream), passes tools/tool_choice/
           response_format/reasoning_effort through unchanged. Adds headers:
           x-governor-model, x-governor-route-id, x-governor-fallbacks, x-governor-reason.
admin.py   /governor/models (rankings + health), /governor/models/{id}/ban|unban|pin,
           /governor/probe/{id}, /governor/routes/{route_id}, /metrics.
"""
