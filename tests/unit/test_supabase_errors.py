"""Tests for the Supabase error taxonomy and HTTP error classification."""

from __future__ import annotations

import json

import pytest

from tmtrustmoney_engine.integrations.supabase.errors import (
    SupabaseAuthenticationError,
    SupabaseAuthorizationError,
    SupabaseBoundaryError,
    SupabaseError,
    SupabaseNetworkError,
    SupabaseNotFoundError,
    SupabaseProtocolError,
    SupabaseRateLimitError,
    SupabaseServerError,
    SupabaseTimeoutError,
    SupabaseValidationError,
    classify_http_error,
)

POSTGREST_ERROR = json.dumps(
    {
        "code": "22023",
        "details": None,
        "hint": None,
        "message": "size must be positive",
    }
)


@pytest.mark.parametrize(
    ("status_code", "expected_type", "expected_retryable"),
    [
        (400, SupabaseValidationError, False),
        (401, SupabaseAuthenticationError, False),
        (403, SupabaseAuthorizationError, False),
        (404, SupabaseNotFoundError, False),
        (409, SupabaseValidationError, False),
        (422, SupabaseValidationError, False),
        (429, SupabaseRateLimitError, True),
        (500, SupabaseServerError, True),
        (502, SupabaseServerError, True),
        (503, SupabaseServerError, True),
        (418, SupabaseError, False),
    ],
)
def test_http_status_classification(
    status_code: int, expected_type: type[SupabaseError], expected_retryable: bool
) -> None:
    error = classify_http_error("enqueue_liquidation_v2", status_code, POSTGREST_ERROR)

    assert type(error) is expected_type
    assert error.retryable is expected_retryable
    assert error.http_status == status_code


def test_postgrest_code_and_message_are_preserved() -> None:
    error = classify_http_error("create_withdrawal_request_v2", 400, POSTGREST_ERROR)

    assert error.code == "22023"
    assert "size must be positive" in str(error)
    assert "create_withdrawal_request_v2" in str(error)


def test_classification_handles_a_non_json_body() -> None:
    error = classify_http_error("health_check", 503, "<html>bad gateway</html>")

    assert isinstance(error, SupabaseServerError)
    assert error.code is None
    assert "HTTP 503" in str(error)


def test_classification_handles_a_json_body_without_error_fields() -> None:
    error = classify_http_error("health_check", 500, "{}")

    assert isinstance(error, SupabaseServerError)
    assert "HTTP 500" in str(error)


def test_classification_handles_a_json_array_body() -> None:
    error = classify_http_error("health_check", 500, "[]")

    assert isinstance(error, SupabaseServerError)


def test_truncated_error_body_keeps_the_code_and_partial_message() -> None:
    truncated = '{"code": "P0001", "message": "' + "x" * 50_000

    error = classify_http_error("enqueue_liquidation_v2", 500, truncated)

    assert error.code == "P0001"
    assert "xxxx" in error.message
    assert len(error.message) <= 303


def test_messages_are_truncated_and_single_line() -> None:
    long_message = json.dumps({"message": "line one\nline two " + "x" * 1000})

    error = classify_http_error("rpc", 500, long_message)

    assert "\n" not in error.message
    assert error.message.endswith("...")
    assert len(error.message) <= 303


def test_retryability_is_a_class_property() -> None:
    assert SupabaseError.retryable is False
    assert SupabaseProtocolError.retryable is False
    assert SupabaseBoundaryError.retryable is False
    assert SupabaseNetworkError.retryable is True
    assert SupabaseTimeoutError.retryable is True
    assert issubclass(SupabaseRateLimitError, SupabaseServerError)


def test_exceptions_never_include_credentials() -> None:
    error = SupabaseAuthenticationError(
        "create_engine_close_order_event_v2", "invalid JWT", http_status=401
    )

    assert "service-role-key" not in str(error)
    assert str(error) == ("create_engine_close_order_event_v2 failed: invalid JWT (http 401)")


def test_exception_str_includes_the_code_when_present() -> None:
    error = SupabaseValidationError("rpc", "bad input", http_status=400, code="22023")

    assert str(error) == "rpc failed: bad input (http 400) (code 22023)"


@pytest.mark.parametrize(
    ("status_code", "possibly_committed"),
    [
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (422, False),
        (429, False),
        (405, True),
        (500, True),
        (502, True),
        (503, True),
    ],
)
def test_commit_certainty_is_classified_from_the_status(
    status_code: int, possibly_committed: bool
) -> None:
    error = classify_http_error("rpc", status_code, "{}", attempts=2)

    assert error.possibly_committed is possibly_committed
    assert error.requires_reconciliation is possibly_committed
    assert error.attempts == 2


def test_errors_default_to_claiming_nothing() -> None:
    error = SupabaseError("rpc", "unknown failure")

    assert error.attempts == 0
    assert error.possibly_committed is False
    assert error.requires_reconciliation is False
    assert error.retry_after is None


def test_retry_after_is_attached_only_to_rate_limits() -> None:
    limited = classify_http_error("rpc", 429, "{}", attempts=1, retry_after=2.0)
    server = classify_http_error("rpc", 503, "{}", attempts=1, retry_after=2.0)

    assert limited.retry_after == 2.0
    assert server.retry_after is None


def test_attempts_and_commit_certainty_appear_in_the_message() -> None:
    error = classify_http_error("enqueue_liquidation_v2", 503, "{}", attempts=3)

    message = str(error)
    assert "(attempts 3)" in message
    assert "reconcile by request id" in message
