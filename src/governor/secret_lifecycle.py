"""P4-T14 approved secret-reference lifecycle helpers."""

from __future__ import annotations

import hashlib
import re

SECRET_REFERENCE_RE = re.compile(r"^env://[A-Z][A-Z0-9_]*$")


def validate_secret_reference(reference: str) -> tuple[str, ...]:
    if not reference.startswith("env://"):
        return ("reference: must use env://<ENV_VAR_NAME>",)
    if SECRET_REFERENCE_RE.fullmatch(reference) is None:
        return ("reference: invalid environment variable name",)
    return ()


def secret_fingerprint(value: str) -> str:
    if not value:
        return ""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def secret_rotation_allowed(
    *,
    new_reference: str,
    approved: bool,
    approved_by: str,
) -> bool:
    if not approved or not approved_by.strip():
        return False
    return validate_secret_reference(new_reference) == ()
