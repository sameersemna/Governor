from __future__ import annotations

import httpx
import pytest

from governor.errors import FailureClass, classify_exception, classify_status, retry_after_s


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, "", None),
        (429, "", FailureClass.QUOTA),
        (400, "Daily quota exceeded", FailureClass.QUOTA),
        (401, "", FailureClass.AUTH),
        (404, "model not found", FailureClass.NOT_FOUND),
        (400, "This model's maximum context length is 128000", FailureClass.CONTEXT),
        (422, "bad tools schema", FailureClass.BAD_REQUEST),
        (502, "", FailureClass.SERVER),
    ],
)
def test_classify_status(status: int, body: str, expected: FailureClass | None) -> None:
    assert classify_status(status, body) == expected


def test_classify_exception() -> None:
    assert classify_exception(httpx.ReadTimeout("t")) == FailureClass.TIMEOUT
    assert classify_exception(httpx.ConnectError("c")) == FailureClass.NETWORK
    assert classify_exception(ValueError("x")) == FailureClass.PROTOCOL


def test_retry_after() -> None:
    assert retry_after_s({"retry-after": "120"}, 3600) == 120
    assert retry_after_s({}, 3600) == 3600
    assert retry_after_s({"retry-after": "soon"}, 60) == 60


def test_410_is_not_found_model_fault() -> None:
    assert classify_status(410) == FailureClass.NOT_FOUND
