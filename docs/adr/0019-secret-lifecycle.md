# ADR-0019: Secret lifecycle

Status: accepted · 2026-11-28

## Context

Governor uses upstream API keys and infrastructure connection strings. Secret values
must never be returned in APIs, logs or durable audit records.

## Decision

- Secret references use `env://<ENV_VAR_NAME>` and are resolved only inside the process.
- Lifecycle status stores reference, short fingerprint, test status and approval metadata.
  Raw secret values are never persisted or included in history.
- Rotation and revoke require explicit approval and an audit record.
- Credential tests can verify presence and, for the upstream key, real model-list access.
- Rollback restores the previous reference and requires a fresh credential test.

## Consequences

Operators can inspect and rotate credential references without exposing values. Failed
or revoked credentials degrade predictably and remain recoverable by reference rollback.
