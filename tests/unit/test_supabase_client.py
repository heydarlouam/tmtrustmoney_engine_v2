"""Tests for the Supabase RPC client.

Every test uses ``httpx.MockTransport`` (or a monkeypatched client constructor)
so no network, no Supabase project and no credentials are required. What is
asserted is the outbound contract — URL, headers, JSON body — and the classified
outcome for each response.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

import httpx
import pytest

from tmtrustmoney_engine.app.lifecycle import Application
from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import EngineState, HealthMonitor
from tmtrustmoney_engine.integrations.supabase.contracts import (
    AdminEventType,
    CloseReason,
    CreateAdminBalanceAdjustment,
    CreateAdminTransactionDecision,
    CreateCancelOrderRequest,
    CreateCloseOrderRequest,
    CreateDepositRequest,
    CreateEngineCloseOrderEvent,
    CreateOrderRequest,
    CreateWithdrawalRequest,
    EnqueueLiquidation,
    RpcName,
    RpcRequest,
)
from tmtrustmoney_engine.integrations.supabase.errors import (
    SupabaseAuthenticationError,
    SupabaseAuthorizationError,
    SupabaseBoundaryError,
    SupabaseError,
    SupabaseNetworkError,
    SupabaseNotFoundError,
    SupabaseProtocolError,
    SupabaseServerError,
    SupabaseTimeoutError,
    SupabaseValidationError,
)
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue
from tmtrustmoney_engine.integrations.supabase.rpc import (
    SUPABASE_HEALTH_CHECK,
    RetryPolicy,
    RpcResult,
    SupabaseClient,
)

SERVICE_KEY = "service-role-secret-key"
SUPABASE_URL = "https://project.supabase.co"
REQUEST_ID = UUID("11111111-1111-4111-8111-111111111111")
ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
ORDER_ID = UUID("33333333-3333-4333-8333-333333333333")

Handler = Callable[[httpx.Request], httpx.Response]


async def _no_sleep(delay: float) -> None:
    """Skip backoff delays in tests."""


def _settings() -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": SUPABASE_URL,
            "TM_SUPABASE_SERVICE_KEY": SERVICE_KEY,
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-test",
        }
    )


def _client(
    handler: Handler,
    *,
    monitor: HealthMonitor | None = None,
    retry: RetryPolicy | None = None,
    service_key: str = SERVICE_KEY,
) -> SupabaseClient:
    return SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(service_key),
        transport=httpx.MockTransport(handler),
        retry=retry if retry is not None else RetryPolicy(backoff_seconds=0.0),
        monitor=monitor,
        sleep=_no_sleep,
    )


def _close_request() -> CreateEngineCloseOrderEvent:
    return CreateEngineCloseOrderEvent(
        request_id=REQUEST_ID, order_id=ORDER_ID, close_reason=CloseReason.STOP_LOSS
    )


def _run_with_client(
    handler: Handler,
    *,
    monitor: HealthMonitor | None = None,
    retry: RetryPolicy | None = None,
    call: Callable[[SupabaseClient], Awaitable[object]] | None = None,
) -> object:
    """Start a client, run one call, and always stop it."""

    client = _client(handler, monitor=monitor, retry=retry)

    async def scenario() -> object:
        await client.start()
        try:
            return await (call or (lambda c: c.call(_close_request())))(client)
        finally:
            await client.stop()

    return asyncio.run(scenario())


class _Recorder:
    """Records the requests a mocked Supabase transport received."""

    def __init__(self, *responses: httpx.Response | BaseException | Handler) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self._responses[min(len(self.requests), len(self._responses)) - 1]
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return response(request)
        return response

    @property
    def bodies(self) -> list[str]:
        return [request.content.decode() for request in self.requests]

    @property
    def arguments(self) -> list[dict[str, JsonValue]]:
        return [json.loads(body) for body in self.bodies]


def _response(
    status_code: int, *, payload: object = None, text: str | None = None
) -> httpx.Response:
    if text is not None:
        return httpx.Response(status_code, text=text)
    return httpx.Response(status_code, json=payload)


# --------------------------------------------------------------------------- #
# Successful calls and exact mapping
# --------------------------------------------------------------------------- #


def test_successful_call_posts_the_exact_rpc_url_headers_and_body() -> None:
    recorder = _Recorder(_response(200, payload={"id": "event-1"}))

    result = _run_with_client(recorder)

    assert isinstance(result, RpcResult)
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{SUPABASE_URL}/rest/v1/rpc/create_engine_close_order_event_v2"
    assert request.headers["apikey"] == SERVICE_KEY
    assert request.headers["authorization"] == f"Bearer {SERVICE_KEY}"
    assert request.headers["content-type"] == "application/json"
    assert recorder.arguments == [
        {
            "p_request_id": "11111111-1111-4111-8111-111111111111",
            "p_order_id": "33333333-3333-4333-8333-333333333333",
            "p_close_reason": "stop_loss",
        }
    ]


def test_successful_call_returns_payload_and_durable_id() -> None:
    recorder = _Recorder(_response(200, payload=[{"id": "event-1"}, {"id": "event-2"}]))

    result = _run_with_client(recorder)

    assert isinstance(result, RpcResult)
    assert result.rpc is RpcName.CREATE_ENGINE_CLOSE_ORDER_EVENT
    assert result.attempts == 1
    assert result.request_id == REQUEST_ID
    assert result.rows() == ({"id": "event-1"}, {"id": "event-2"})
    assert result.first_row() == {"id": "event-1"}


def test_single_object_payload_is_one_row() -> None:
    result = _run_with_client(_Recorder(_response(200, payload={"id": "event-1"})))

    assert isinstance(result, RpcResult)
    assert result.rows() == ({"id": "event-1"},)


def test_empty_success_payload_is_returned_as_none() -> None:
    result = _run_with_client(_Recorder(httpx.Response(204)))

    assert isinstance(result, RpcResult)
    assert result.payload is None
    with pytest.raises(SupabaseProtocolError):
        result.first_row()


def test_liquidation_payload_is_sent_as_jsonb_without_floats() -> None:
    recorder = _Recorder(_response(200, payload={"id": "liq-1"}))
    request = EnqueueLiquidation(
        request_id=REQUEST_ID,
        account_id=ACCOUNT_ID,
        payload={"reason": "margin_call", "amount": Decimal("10.25")},
    )

    result = _run_with_client(recorder, call=lambda client: client.call(request))

    assert isinstance(result, RpcResult)
    # jsonb decimals are JSON numbers; a string value would keep its quotes.
    assert '"p_payload":{"reason":"margin_call","amount":10.25}' in recorder.bodies[0]
    assert '"10.25"' not in recorder.bodies[0]
    assert str(recorder.requests[0].url).endswith("/rpc/enqueue_liquidation_v2")


def test_result_rows_reject_a_scalar_payload() -> None:
    recorder = _Recorder(_response(200, payload=True))

    result = _run_with_client(recorder)

    assert isinstance(result, RpcResult)
    with pytest.raises(SupabaseProtocolError):
        result.rows()


def test_result_rows_reject_non_object_rows() -> None:
    result = _run_with_client(_Recorder(_response(200, payload=[1, 2])))

    assert isinstance(result, RpcResult)
    with pytest.raises(SupabaseProtocolError):
        result.rows()


# --------------------------------------------------------------------------- #
# Retry policy
# --------------------------------------------------------------------------- #


def test_transient_server_error_is_retried_with_identical_body_and_id() -> None:
    recorder = _Recorder(
        _response(503, payload={"message": "unavailable"}),
        _response(200, payload={"id": "event-1"}),
    )

    result = asyncio.run(_call(recorder))

    assert result.attempts == 2
    assert len(recorder.requests) == 2
    assert recorder.bodies[0] == recorder.bodies[1]
    assert recorder.arguments[0]["p_request_id"] == recorder.arguments[1]["p_request_id"]
    assert result.request_id == REQUEST_ID


async def _call(recorder: _Recorder) -> RpcResult:
    client = _client(recorder)
    await client.start()
    try:
        return await client.call(_close_request())
    finally:
        await client.stop()


def test_retry_budget_is_bounded() -> None:
    recorder = _Recorder(_response(500, payload={"message": "boom"}))
    client = _client(recorder, retry=RetryPolicy(max_attempts=2, backoff_seconds=0.0))

    async def scenario() -> None:
        await client.start()
        try:
            await client.call(_close_request())
        finally:
            await client.stop()

    with pytest.raises(SupabaseServerError):
        asyncio.run(scenario())
    assert len(recorder.requests) == 2


def test_timeout_is_retried_and_classified() -> None:
    recorder = _Recorder(httpx.ReadTimeout("slow"))

    with pytest.raises(SupabaseTimeoutError):
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=2, backoff_seconds=0.0))
    assert len(recorder.requests) == 2


def test_network_failure_is_classified_and_retried() -> None:
    recorder = _Recorder(httpx.ConnectError("dns"))

    with pytest.raises(SupabaseNetworkError):
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=2, backoff_seconds=0.0))
    assert len(recorder.requests) == 2


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (400, SupabaseValidationError),
        (401, SupabaseAuthenticationError),
        (403, SupabaseAuthorizationError),
        (404, SupabaseNotFoundError),
        (422, SupabaseValidationError),
    ],
)
def test_non_retryable_errors_are_not_retried(
    status_code: int, expected: type[SupabaseError]
) -> None:
    recorder = _Recorder(_response(status_code, payload={"code": "P0001", "message": "refused"}))

    with pytest.raises(expected):
        _run_with_client(recorder)
    assert len(recorder.requests) == 1


def test_malformed_success_response_is_not_retried() -> None:
    recorder = _Recorder(_response(200, text="not json"))

    with pytest.raises(SupabaseProtocolError):
        _run_with_client(recorder)
    assert len(recorder.requests) == 1


@dataclass(frozen=True, slots=True)
class _NonIdempotentRequest(RpcRequest):
    """A request without a durable id; used only to prove the retry guard."""

    rpc: ClassVar[RpcName] = RpcName.ENQUEUE_LIQUIDATION

    def arguments(self) -> dict[str, JsonValue]:
        return {"p_account_id": str(ACCOUNT_ID)}


def test_non_idempotent_requests_are_never_retried() -> None:
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))

    with pytest.raises(SupabaseServerError):
        _run_with_client(recorder, call=lambda client: client.call(_NonIdempotentRequest()))
    assert len(recorder.requests) == 1


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #


class _BlockingTransport(httpx.AsyncBaseTransport):
    """Transport that never answers, so a call can be cancelled mid-flight."""

    def __init__(self) -> None:
        self.attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def test_cancellation_propagates_and_is_not_retried() -> None:
    transport = _BlockingTransport()
    client = SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(SERVICE_KEY),
        transport=transport,
        retry=RetryPolicy(backoff_seconds=0.0),
        sleep=_no_sleep,
    )

    async def scenario() -> None:
        await client.start()
        task = asyncio.create_task(client.call(_close_request()))
        await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        finally:
            await client.stop()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scenario())
    assert transport.attempts == 1


def test_call_before_start_is_rejected() -> None:
    client = _client(_Recorder(_response(200, payload={})))

    with pytest.raises(RuntimeError, match="not started"):
        asyncio.run(client.call(_close_request()))
    assert client.is_started is False


def test_start_twice_is_rejected() -> None:
    client = _client(_Recorder(_response(200, payload={})))

    async def scenario() -> None:
        await client.start()
        try:
            await client.start()
        finally:
            await client.stop()

    with pytest.raises(RuntimeError, match="already started"):
        asyncio.run(scenario())


def test_stop_is_idempotent_and_closes_the_client() -> None:
    recorder = _Recorder(_response(200, payload={}))
    client = _client(recorder)

    async def scenario() -> bool:
        await client.start()
        await client.call(_close_request())
        await client.stop()
        started_after_stop = client.is_started
        await client.stop()
        return started_after_stop

    assert asyncio.run(scenario()) is False
    with pytest.raises(RuntimeError, match="not started"):
        asyncio.run(client.call(_close_request()))


def test_stop_before_start_is_safe() -> None:
    client = _client(_Recorder(_response(200, payload={})))

    asyncio.run(client.stop())

    assert client.is_started is False


def test_startup_failure_leaves_no_open_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**kwargs: object) -> httpx.AsyncClient:
        raise RuntimeError("cannot create http client")

    monkeypatch.setattr(httpx, "AsyncClient", boom)
    client = _client(_Recorder(_response(200, payload={})))

    with pytest.raises(RuntimeError, match="cannot create http client"):
        asyncio.run(client.start())

    assert client.is_started is False
    asyncio.run(client.stop())


def test_application_rolls_back_the_client_when_a_later_component_fails() -> None:
    client = _client(_Recorder(_response(200, payload={})))

    class FailingComponent:
        async def start(self) -> None:
            raise RuntimeError("later component failed")

        async def stop(self) -> None:
            raise AssertionError("a component that never started must not be stopped")

    application = Application(_settings(), components=(client, FailingComponent()))

    with pytest.raises(RuntimeError, match="later component failed"):
        asyncio.run(application.start())

    assert client.is_started is False


def test_invalid_construction_is_rejected() -> None:
    with pytest.raises(ValueError, match="blank"):
        SupabaseClient(url=SUPABASE_URL, service_key=Secret.from_value("  "))
    with pytest.raises(ValueError, match="line breaks"):
        SupabaseClient(url=SUPABASE_URL, service_key=Secret.from_value("key\ninjected"))
    with pytest.raises(ValueError, match="timeout"):
        SupabaseClient(
            url=SUPABASE_URL, service_key=Secret.from_value(SERVICE_KEY), timeout_seconds=0
        )
    with pytest.raises(ValueError, match="timeout"):
        SupabaseClient(
            url=SUPABASE_URL,
            service_key=Secret.from_value(SERVICE_KEY),
            health_timeout_seconds=0,
        )
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError, match="backoff"):
        RetryPolicy(backoff_seconds=-1)
    with pytest.raises(ValueError, match="backoff"):
        RetryPolicy(backoff_seconds=float("nan"))


def test_retry_backoff_grows_and_is_zero_by_default_policy_scale() -> None:
    assert RetryPolicy(backoff_seconds=0.0).delay_before(2) == 0.0
    assert RetryPolicy(backoff_seconds=0.1).delay_before(2) == pytest.approx(0.1)
    assert RetryPolicy(backoff_seconds=0.1).delay_before(3) == pytest.approx(0.2)
    assert RetryPolicy(backoff_seconds=0.1).delay_before(4) == pytest.approx(0.4)


# --------------------------------------------------------------------------- #
# Health and secrecy
# --------------------------------------------------------------------------- #


def _monitor() -> HealthMonitor:
    monitor = HealthMonitor(required_checks=(SUPABASE_HEALTH_CHECK,))
    monitor.set_state(EngineState.RUNNING)
    return monitor


def test_successful_call_reports_a_healthy_supabase_check() -> None:
    monitor = _monitor()

    _run_with_client(_Recorder(_response(200, payload={})), monitor=monitor)

    snapshot = monitor.snapshot()
    assert snapshot.checks[SUPABASE_HEALTH_CHECK].healthy is True
    assert snapshot.ready is True


def test_failed_call_reports_an_unhealthy_supabase_check() -> None:
    monitor = _monitor()

    with pytest.raises(SupabaseValidationError):
        _run_with_client(
            _Recorder(_response(400, payload={"message": "rejected"})),
            monitor=monitor,
        )

    snapshot = monitor.snapshot()
    assert snapshot.checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert snapshot.state is EngineState.DEGRADED
    assert snapshot.ready is False


def test_health_check_probes_the_rest_root() -> None:
    recorder = _Recorder(_response(200, payload={}))

    _run_with_client(recorder, call=lambda client: client.check_health())

    assert len(recorder.requests) == 1
    assert recorder.requests[0].method == "GET"
    assert str(recorder.requests[0].url) == f"{SUPABASE_URL}/rest/v1/"


def test_health_check_failure_is_classified() -> None:
    monitor = _monitor()

    with pytest.raises(SupabaseAuthenticationError):
        _run_with_client(
            _Recorder(_response(401, payload={"message": "invalid api key"})),
            monitor=monitor,
            call=lambda client: client.check_health(),
        )

    assert monitor.snapshot().checks[SUPABASE_HEALTH_CHECK].healthy is False


def test_health_check_timeout_is_classified() -> None:
    client = _client(_Recorder(httpx.ConnectTimeout("timeout")))

    async def scenario() -> None:
        await client.start()
        try:
            await client.check_health()
        finally:
            await client.stop()

    with pytest.raises(SupabaseTimeoutError):
        asyncio.run(scenario())


def test_health_check_network_failure_is_classified() -> None:
    client = _client(_Recorder(httpx.ConnectError("dns")))

    async def scenario() -> None:
        await client.start()
        try:
            await client.check_health()
        finally:
            await client.stop()

    with pytest.raises(SupabaseNetworkError):
        asyncio.run(scenario())


def test_health_check_before_start_is_rejected() -> None:
    client = _client(_Recorder(_response(200)))

    with pytest.raises(RuntimeError, match="not started"):
        asyncio.run(client.check_health())


def test_failures_never_log_or_expose_the_service_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder(_response(401, payload={"message": "invalid api key"}))

    with caplog.at_level(logging.DEBUG), pytest.raises(SupabaseAuthenticationError) as excinfo:
        _run_with_client(recorder)

    assert SERVICE_KEY not in caplog.text
    assert SERVICE_KEY not in str(excinfo.value)
    assert SERVICE_KEY not in recorder.bodies[0]


def test_success_does_not_log_the_service_key(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        _run_with_client(_Recorder(_response(200, payload={})))

    assert SERVICE_KEY not in caplog.text


# --------------------------------------------------------------------------- #
# Response decoding: numbers stay exact
# --------------------------------------------------------------------------- #


def test_failed_client_close_is_logged_without_losing_the_client_state(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client(_Recorder(_response(200, payload={})))

    async def failing_close(*args: object, **kwargs: object) -> None:
        raise RuntimeError("connection teardown failed")

    async def scenario() -> None:
        await client.start()
        monkeypatch.setattr(httpx.AsyncClient, "aclose", failing_close)
        try:
            await client.stop()
        finally:
            await client.stop()

    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(RuntimeError, match="connection teardown failed"),
    ):
        asyncio.run(scenario())

    assert client.is_started is False
    assert any(record.getMessage() == "supabase client close failed" for record in caplog.records)
    assert SERVICE_KEY not in caplog.text


def test_fractional_response_numbers_decode_as_decimal() -> None:
    result = _run_with_client(
        _Recorder(_response(200, text='{"size": 0.25, "price": 1e3, "total": -10.500}'))
    )

    assert isinstance(result, RpcResult)
    assert isinstance(result.payload, dict)
    assert result.payload["size"] == Decimal("0.25")
    assert isinstance(result.payload["size"], Decimal)
    assert result.payload["price"] == Decimal("1000")
    assert result.payload["total"] == Decimal("-10.500")


def test_response_string_numbers_stay_strings() -> None:
    result = _run_with_client(_Recorder(_response(200, text='{"amount": "0.25"}')))

    assert isinstance(result, RpcResult)
    assert isinstance(result.payload, dict)
    assert result.payload["amount"] == "0.25"
    assert isinstance(result.payload["amount"], str)


def test_response_integers_booleans_and_null_are_preserved() -> None:
    result = _run_with_client(
        _Recorder(_response(200, text='{"count": 3, "open": true, "closed": false, "x": null}'))
    )

    assert isinstance(result, RpcResult)
    assert result.payload == {"count": 3, "open": True, "closed": False, "x": None}
    assert isinstance(result.payload, dict)
    assert type(result.payload["count"]) is int
    assert result.payload["open"] is True
    assert result.payload["x"] is None


def test_response_nested_structures_keep_decimals() -> None:
    result = _run_with_client(
        _Recorder(_response(200, text='[{"positions": [{"size": 0.5}, {"size": -1.25}]}]'))
    )

    assert isinstance(result, RpcResult)
    row = result.first_row()
    positions = row["positions"]
    assert isinstance(positions, list)
    first = positions[0]
    assert isinstance(first, dict)
    assert first["size"] == Decimal("0.5")
    assert isinstance(first["size"], Decimal)


def test_non_standard_json_constants_are_rejected_without_a_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = _Recorder(_response(200, text='{"size": NaN}'))
    monitor = _monitor()

    with caplog.at_level(logging.ERROR), pytest.raises(SupabaseProtocolError) as excinfo:
        _run_with_client(recorder, monitor=monitor)

    error = excinfo.value
    assert len(recorder.requests) == 1
    assert error.attempts == 1
    assert error.possibly_committed is True
    assert "constant" in error.message
    assert monitor.snapshot().checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert any(record.getMessage() == "supabase rpc failed" for record in caplog.records)


# --------------------------------------------------------------------------- #
# Outcome certainty
# --------------------------------------------------------------------------- #


def test_connection_failure_before_send_is_not_possibly_committed() -> None:
    recorder = _Recorder(httpx.ConnectError("dns"))

    with pytest.raises(SupabaseNetworkError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=1, backoff_seconds=0.0))

    error = excinfo.value
    assert error.attempts == 1
    assert error.possibly_committed is False
    assert error.requires_reconciliation is False


def test_connect_timeout_is_not_possibly_committed() -> None:
    recorder = _Recorder(httpx.ConnectTimeout("no connection"))

    with pytest.raises(SupabaseTimeoutError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=1, backoff_seconds=0.0))

    assert excinfo.value.attempts == 1
    assert excinfo.value.possibly_committed is False


def test_read_timeout_after_send_is_possibly_committed() -> None:
    recorder = _Recorder(httpx.ReadTimeout("lost response"))

    with pytest.raises(SupabaseTimeoutError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=1, backoff_seconds=0.0))

    error = excinfo.value
    assert error.attempts == 1
    assert error.possibly_committed is True
    assert error.requires_reconciliation is True
    assert "reconcile by request id" in str(error)


def test_server_error_is_possibly_committed() -> None:
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))

    with pytest.raises(SupabaseServerError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=1, backoff_seconds=0.0))

    assert excinfo.value.possibly_committed is True
    assert excinfo.value.http_status == 503


def test_validation_rejection_is_not_possibly_committed() -> None:
    recorder = _Recorder(_response(400, payload={"message": "rejected"}))

    with pytest.raises(SupabaseValidationError) as excinfo:
        _run_with_client(recorder)

    assert excinfo.value.attempts == 1
    assert excinfo.value.possibly_committed is False


def test_retry_exhaustion_reports_the_attempt_count() -> None:
    recorder = _Recorder(_response(500, payload={"message": "boom"}))

    with pytest.raises(SupabaseServerError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=3, backoff_seconds=0.0))

    assert len(recorder.requests) == 3
    assert excinfo.value.attempts == 3
    assert excinfo.value.possibly_committed is True
    assert "attempts 3" in str(excinfo.value)


def test_success_after_a_retry_reports_the_successful_attempt() -> None:
    recorder = _Recorder(
        _response(503, payload={"message": "unavailable"}),
        _response(200, text='{"size": 0.25}'),
    )

    result = _run_with_client(recorder)

    assert isinstance(result, RpcResult)
    assert result.attempts == 2
    assert isinstance(result.payload, dict)
    assert result.payload["size"] == Decimal("0.25")


# --------------------------------------------------------------------------- #
# Retry safety guard
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _RetrySafeWithoutId(RpcRequest):
    """Declares itself retry-safe but carries no durable identifier."""

    rpc: ClassVar[RpcName] = RpcName.ENQUEUE_LIQUIDATION
    retry_safe: ClassVar[bool] = True

    def arguments(self) -> dict[str, JsonValue]:
        return {"p_account_id": str(ACCOUNT_ID)}


def test_retry_safe_request_without_a_durable_id_is_never_retried() -> None:
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))

    with pytest.raises(SupabaseServerError):
        _run_with_client(recorder, call=lambda client: client.call(_RetrySafeWithoutId()))

    assert len(recorder.requests) == 1


# --------------------------------------------------------------------------- #
# Timeouts, body bounds and Retry-After
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_per_call_timeouts_are_rejected(timeout: float) -> None:
    recorder = _Recorder(_response(200, payload={}))

    with pytest.raises(ValueError, match="timeout_seconds"):
        _run_with_client(
            recorder, call=lambda client: client.call(_close_request(), timeout_seconds=timeout)
        )

    assert recorder.requests == []


def test_valid_positive_per_call_timeout_is_accepted() -> None:
    recorder = _Recorder(_response(200, payload={}))

    result = _run_with_client(
        recorder, call=lambda client: client.call(_close_request(), timeout_seconds=2.5)
    )

    assert isinstance(result, RpcResult)
    assert len(recorder.requests) == 1


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -5.0])
def test_invalid_constructor_timeouts_are_rejected(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        SupabaseClient(
            url=SUPABASE_URL,
            service_key=Secret.from_value(SERVICE_KEY),
            timeout_seconds=timeout,
        )


def test_oversized_error_body_is_truncated_before_diagnosis() -> None:
    oversized = json.dumps({"code": "P0001", "message": "x" * 200_000})
    recorder = _Recorder(_response(500, text=oversized))

    with pytest.raises(SupabaseServerError) as excinfo:
        _run_with_client(recorder, retry=RetryPolicy(max_attempts=1, backoff_seconds=0.0))

    error = excinfo.value
    assert error.code == "P0001"
    assert len(error.message) <= 303
    assert len(str(error)) < 500


def test_retry_after_is_honoured_for_rate_limits() -> None:
    delays: list[float] = []

    async def sleeper(delay: float) -> None:
        delays.append(delay)

    recorder = _Recorder(
        httpx.Response(429, headers={"Retry-After": "2"}, json={"message": "slow down"}),
        _response(200, payload={}),
    )
    client = SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(SERVICE_KEY),
        transport=httpx.MockTransport(recorder),
        retry=RetryPolicy(backoff_seconds=0.0),
        sleep=sleeper,
    )

    async def scenario() -> RpcResult:
        await client.start()
        try:
            return await client.call(_close_request())
        finally:
            await client.stop()

    result = asyncio.run(scenario())

    assert result.attempts == 2
    assert delays == [2.0]


def test_retry_after_is_capped_and_ignored_when_invalid() -> None:
    for header, expected in (("999", 30.0), ("-1", 0.0), ("later", 0.0)):
        delays: list[float] = []

        async def sleeper(delay: float, _delays: list[float] = delays) -> None:
            _delays.append(delay)

        recorder = _Recorder(
            httpx.Response(429, headers={"Retry-After": header}, json={"message": "limited"}),
            _response(200, payload={}),
        )
        client = SupabaseClient(
            url=SUPABASE_URL,
            service_key=Secret.from_value(SERVICE_KEY),
            transport=httpx.MockTransport(recorder),
            retry=RetryPolicy(backoff_seconds=0.0),
            sleep=sleeper,
        )

        async def scenario(client: SupabaseClient = client) -> None:
            await client.start()
            try:
                await client.call(_close_request())
            finally:
                await client.stop()

        asyncio.run(scenario())
        assert delays == [expected], header


# --------------------------------------------------------------------------- #
# Health on protocol failures
# --------------------------------------------------------------------------- #


def test_malformed_success_cannot_leave_health_falsely_healthy() -> None:
    monitor = _monitor()

    with pytest.raises(SupabaseProtocolError):
        _run_with_client(_Recorder(_response(200, text="not json")), monitor=monitor)

    snapshot = monitor.snapshot()
    assert snapshot.checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert snapshot.ready is False
    assert snapshot.state is EngineState.DEGRADED


def test_shape_errors_report_the_commit_as_possibly_committed() -> None:
    result = _run_with_client(_Recorder(_response(200, payload=[1, 2])))

    assert isinstance(result, RpcResult)
    with pytest.raises(SupabaseProtocolError) as excinfo:
        result.rows()

    assert excinfo.value.attempts == result.attempts
    assert excinfo.value.possibly_committed is True


# --------------------------------------------------------------------------- #
# User-context boundary across every documented model
# --------------------------------------------------------------------------- #


def _user_context_requests() -> list[RpcRequest]:
    return [
        CreateOrderRequest(
            request_id=REQUEST_ID,
            symbol="BTCUSDT",
            side="buy",
            order_type="market",
            size=Decimal("1"),
            client_request_id="client-1",
        ),
        CreateCancelOrderRequest(request_id=REQUEST_ID, order_id=ORDER_ID),
        CreateCloseOrderRequest(request_id=REQUEST_ID, order_id=ORDER_ID),
        CreateWithdrawalRequest(
            request_id=REQUEST_ID,
            amount=Decimal("10"),
            network="TRC20",
            destination_address="TAddress",
            description="payout",
        ),
        CreateAdminTransactionDecision(
            request_id=REQUEST_ID,
            transaction_id=ORDER_ID,
            event_type=AdminEventType.DEPOSIT_APPROVAL,
        ),
        CreateAdminBalanceAdjustment(
            request_id=REQUEST_ID, user_id=ORDER_ID, delta=Decimal("-1"), reason="fix"
        ),
        CreateDepositRequest(
            request_id=REQUEST_ID,
            amount=Decimal("10"),
            wallet_id=ACCOUNT_ID,
            transaction_hash="0xabc",
            description="deposit",
        ),
    ]


@pytest.mark.parametrize("operation", _user_context_requests(), ids=lambda item: item.rpc.value)
def test_every_user_context_request_is_refused_before_any_http_call(
    operation: RpcRequest,
) -> None:
    recorder = _Recorder(_response(200, payload={}))

    with pytest.raises(SupabaseBoundaryError):
        _run_with_client(recorder, call=lambda client: client.call(operation))

    assert recorder.requests == []


# --------------------------------------------------------------------------- #
# An unreadable body after an HTTP exchange (I-1)
# --------------------------------------------------------------------------- #


class _GarbageBody(httpx.AsyncByteStream):
    """Streams bytes that are not valid gzip, without decoding at construction."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"not gzip"


def _undecodable_response(request: httpx.Request) -> httpx.Response:
    """A 2xx whose declared compression cannot be decoded."""
    return httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=_GarbageBody(), request=request
    )


def test_undecodable_response_is_an_ambiguous_protocol_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    monitor = _monitor()
    recorder = _Recorder(_undecodable_response)

    with caplog.at_level(logging.ERROR), pytest.raises(SupabaseProtocolError) as excinfo:
        _run_with_client(recorder, monitor=monitor)

    error = excinfo.value
    assert error.attempts == 1
    assert error.possibly_committed is True
    assert error.requires_reconciliation is True
    assert isinstance(error.__cause__, httpx.DecodingError)
    assert len(recorder.requests) == 1  # a decoding failure is never retried

    snapshot = monitor.snapshot()
    assert snapshot.checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert snapshot.state is EngineState.DEGRADED
    assert snapshot.ready is False

    failures = [record for record in caplog.records if record.getMessage() == "supabase rpc failed"]
    assert len(failures) == 1
    assert failures[0].possibly_committed is True  # type: ignore[attr-defined]
    assert SERVICE_KEY not in caplog.text


def test_undecodable_health_probe_is_classified_and_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    monitor = _monitor()
    recorder = _Recorder(_undecodable_response)

    with caplog.at_level(logging.ERROR), pytest.raises(SupabaseProtocolError) as excinfo:
        _run_with_client(recorder, monitor=monitor, call=lambda client: client.check_health())

    error = excinfo.value
    assert error.attempts == 1
    # A probe commits nothing, so the outcome is unambiguous.
    assert error.possibly_committed is False
    assert error.requires_reconciliation is False
    assert isinstance(error.__cause__, httpx.DecodingError)
    assert len(recorder.requests) == 1
    assert monitor.snapshot().checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert any(record.getMessage() == "supabase rpc failed" for record in caplog.records)


# --------------------------------------------------------------------------- #
# A response nested too deeply for the parser (I-2)
# --------------------------------------------------------------------------- #


def test_deeply_nested_success_is_a_protocol_failure_without_a_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    monitor = _monitor()
    recorder = _Recorder(_response(200, text="[" * 50_000 + "]" * 50_000))

    with caplog.at_level(logging.ERROR), pytest.raises(SupabaseProtocolError) as excinfo:
        _run_with_client(recorder, monitor=monitor)

    error = excinfo.value
    assert error.attempts == 1
    assert error.possibly_committed is True
    assert error.requires_reconciliation is True
    assert len(recorder.requests) == 1
    assert monitor.snapshot().checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert any(record.getMessage() == "supabase rpc failed" for record in caplog.records)


# --------------------------------------------------------------------------- #
# Retry safety is bound to the id actually sent (I-3)
# --------------------------------------------------------------------------- #

OTHER_ID = UUID("44444444-4444-4444-8444-444444444444")


@dataclass(frozen=True, slots=True)
class _DeclaredId(RpcRequest):
    """A retry-safe request whose declared and wire ids can be varied."""

    rpc: ClassVar[RpcName] = RpcName.ENQUEUE_LIQUIDATION
    retry_safe: ClassVar[bool] = True

    request_id: UUID | None = REQUEST_ID
    wire: str | None = None

    def arguments(self) -> dict[str, JsonValue]:
        arguments: dict[str, JsonValue] = {"p_account_id": str(ACCOUNT_ID)}
        if self.wire is not None:
            arguments["p_request_id"] = self.wire
        return arguments


@dataclass(frozen=True, slots=True)
class _UndeclaredId(RpcRequest):
    """Retry-safe on paper, but the object declares no ``request_id``."""

    rpc: ClassVar[RpcName] = RpcName.ENQUEUE_LIQUIDATION
    retry_safe: ClassVar[bool] = True

    wire: str | None = None

    def arguments(self) -> dict[str, JsonValue]:
        arguments: dict[str, JsonValue] = {"p_account_id": str(ACCOUNT_ID)}
        if self.wire is not None:
            arguments["p_request_id"] = self.wire
        return arguments


@pytest.mark.parametrize(
    "operation",
    [
        _DeclaredId(request_id=UUID(int=0), wire=str(UUID(int=0))),
        _DeclaredId(request_id=REQUEST_ID, wire=None),
        _DeclaredId(request_id=REQUEST_ID, wire=str(OTHER_ID)),
        _DeclaredId(request_id=REQUEST_ID, wire="not-a-uuid"),
        _UndeclaredId(wire=str(REQUEST_ID)),
    ],
    ids=["nil-uuid", "absent-from-wire", "mismatched", "malformed-wire", "no-declared-id"],
)
def test_retry_requires_the_declared_id_to_be_the_wire_id(operation: RpcRequest) -> None:
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))

    with pytest.raises(SupabaseServerError):
        _run_with_client(recorder, call=lambda client: client.call(operation))

    assert len(recorder.requests) == 1


def test_matching_declared_and_wire_ids_are_still_retried_byte_identically() -> None:
    request = _DeclaredId(request_id=REQUEST_ID, wire=str(REQUEST_ID))
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))

    with pytest.raises(SupabaseServerError) as excinfo:
        _run_with_client(recorder, call=lambda client: client.call(request))

    assert excinfo.value.attempts == 3
    assert len(recorder.requests) == 3
    assert len(set(recorder.bodies)) == 1


def test_result_reports_the_wire_id_even_when_the_attribute_disagrees() -> None:
    result = _run_with_client(
        _Recorder(_response(200, payload={})),
        call=lambda client: client.call(_DeclaredId(request_id=REQUEST_ID, wire=str(OTHER_ID))),
    )

    assert isinstance(result, RpcResult)
    assert result.request_id == OTHER_ID
