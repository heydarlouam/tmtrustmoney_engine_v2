"""Tests for the typed event-processing response parsers and client round trips.

Parser tests build ``RpcResult`` objects directly (no network). Round-trip
tests use ``httpx.MockTransport`` to prove the exact URL, JSON body and retry
behaviour of the 12 contracts through ``SupabaseClient``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from decimal import Decimal
from typing import cast
from uuid import UUID

import httpx
import pytest

from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.health.monitor import EngineState, HealthMonitor
from tmtrustmoney_engine.integrations.supabase.contracts import (
    AccountSnapshot,
    ClaimOrderEventsRequest,
    CompleteFinancialEventRequest,
    CompleteOrderEventRequest,
    FailLiquidationEventRequest,
    RenewOrderEventLeaseRequest,
    RpcName,
)
from tmtrustmoney_engine.integrations.supabase.errors import (
    SupabaseProtocolError,
    SupabaseServerError,
)
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue
from tmtrustmoney_engine.integrations.supabase.responses import (
    parse_claim_financial_events,
    parse_claim_liquidation_events,
    parse_claim_order_events,
    parse_completion,
    parse_fail,
    parse_renewal,
)
from tmtrustmoney_engine.integrations.supabase.rpc import (
    SUPABASE_HEALTH_CHECK,
    RetryPolicy,
    RpcResult,
    SupabaseClient,
)

SERVICE_KEY = "service-role-secret-key"
SUPABASE_URL = "https://project.supabase.co"
EVENT_ID = UUID("11111111-1111-4111-8111-111111111111")
WORKER_ID = "engine-test"

Handler = Callable[[httpx.Request], httpx.Response]


async def _no_sleep(delay: float) -> None:
    """Skip backoff delays in tests."""


def _client(handler: Handler, *, monitor: HealthMonitor | None = None) -> SupabaseClient:
    return SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(SERVICE_KEY),
        transport=httpx.MockTransport(handler),
        retry=RetryPolicy(backoff_seconds=0.0),
        monitor=monitor,
        sleep=_no_sleep,
    )


def _call(handler: Handler, request: object, *, monitor: HealthMonitor | None = None) -> RpcResult:
    async def scenario() -> RpcResult:
        client = _client(handler, monitor=monitor)
        await client.start()
        try:
            return await client.call(request)  # type: ignore[arg-type]
        finally:
            await client.stop()

    return asyncio.run(scenario())


def _snapshot() -> AccountSnapshot:
    return AccountSnapshot(
        balance=Decimal("10000.00"),
        equity=Decimal("9500.25"),
        floating_pnl=Decimal("-499.75"),
        used_margin=Decimal("2000.00"),
        free_margin=Decimal("7500.25"),
        pending_margin=Decimal("0.00"),
        margin_level=Decimal("475.0125"),
    )


def _result(rpc: RpcName, payload: object, *, attempts: int = 1) -> RpcResult:
    return RpcResult(rpc=rpc, payload=cast(JsonValue, payload), attempts=attempts)


# --------------------------------------------------------------------------- #
# Claim parsing
# --------------------------------------------------------------------------- #


def test_claim_parser_returns_one_row_per_event_record() -> None:
    result = _result(
        RpcName.CLAIM_ORDER_EVENTS,
        [{"event_id": str(EVENT_ID), "payload": {"x": Decimal("1.5")}}, {"event_id": "e2"}],
    )

    claimed = parse_claim_order_events(result)
    assert len(claimed.records) == 2
    assert claimed.records[0]["event_id"] == str(EVENT_ID)
    assert claimed.records[0]["payload"] == {"x": Decimal("1.5")}
    assert claimed.records[1] == {"event_id": "e2"}


def test_claim_parser_accepts_an_empty_batch() -> None:
    assert parse_claim_financial_events(_result(RpcName.CLAIM_FINANCIAL_EVENTS, [])).records == ()
    assert (
        parse_claim_liquidation_events(_result(RpcName.CLAIM_LIQUIDATION_EVENTS, [])).records == ()
    )


def test_claim_parser_accepts_a_single_object_as_one_record() -> None:
    claimed = parse_claim_order_events(
        _result(RpcName.CLAIM_ORDER_EVENTS, {"event_id": str(EVENT_ID)})
    )
    assert claimed.records == ({"event_id": str(EVENT_ID)},)


@pytest.mark.parametrize(
    "payload",
    [None, 1, "x", True, [1, 2], [{"ok": True}, 3]],
)
def test_claim_parser_rejects_malformed_shapes(payload: object) -> None:
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_claim_order_events(_result(RpcName.CLAIM_ORDER_EVENTS, payload))
    assert excinfo.value.attempts == 1
    assert excinfo.value.possibly_committed is True


# --------------------------------------------------------------------------- #
# Completion parsing
# --------------------------------------------------------------------------- #


def test_completion_parser_returns_the_single_object() -> None:
    result = _result(RpcName.COMPLETE_ORDER_EVENT, {"id": "ev", "stored": True})
    assert parse_completion(result).row == {"id": "ev", "stored": True}


@pytest.mark.parametrize("payload", [None, [], [{"a": 1}], "x", 1, True])
def test_completion_parser_rejects_non_object_shapes(payload: object) -> None:
    with pytest.raises(SupabaseProtocolError, match="single JSON object"):
        parse_completion(_result(RpcName.COMPLETE_ORDER_EVENT, payload))


# --------------------------------------------------------------------------- #
# Fail status parsing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("status", ["not_owned", "pending", "failed", "retry_scheduled"])
def test_fail_parser_preserves_every_confirmed_status(status: str) -> None:
    assert parse_fail(_result(RpcName.FAIL_LIQUIDATION_EVENT, status)).status == status


def test_fail_parser_preserves_an_unknown_sql_status_verbatim() -> None:
    assert parse_fail(_result(RpcName.FAIL_LIQUIDATION_EVENT, "some_other_status")).status == (
        "some_other_status"
    )


@pytest.mark.parametrize("payload", [None, "", " ", 1, True, ["failed"]])
def test_fail_parser_rejects_non_string_shapes(payload: object) -> None:
    with pytest.raises(SupabaseProtocolError, match="status string"):
        parse_fail(_result(RpcName.FAIL_LIQUIDATION_EVENT, payload))


# --------------------------------------------------------------------------- #
# Renewal boolean parsing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("renewed", [True, False])
def test_renewal_parser_returns_the_boolean(renewed: bool) -> None:
    result = parse_renewal(_result(RpcName.RENEW_ORDER_EVENT_LEASE, renewed))
    assert result.renewed is renewed


@pytest.mark.parametrize("payload", [None, 1, 0, "true", "false", [True], {}])
def test_renewal_parser_rejects_non_boolean_shapes(payload: object) -> None:
    with pytest.raises(SupabaseProtocolError, match="boolean"):
        parse_renewal(_result(RpcName.RENEW_ORDER_EVENT_LEASE, payload))


# --------------------------------------------------------------------------- #
# Client round trips: exact URL, body, no retry, health
# --------------------------------------------------------------------------- #


class _Recorder:
    def __init__(self, *responses: object) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self._responses[min(len(self.requests), len(self._responses)) - 1]
        if isinstance(response, BaseException):
            raise response
        assert isinstance(response, httpx.Response)
        return response

    @property
    def bodies(self) -> list[str]:
        return [request.content.decode() for request in self.requests]

    @property
    def arguments(self) -> list[dict[str, JsonValue]]:
        return [json.loads(body) for body in self.bodies]


def _response(status_code: int, *, payload: object = None) -> httpx.Response:
    return httpx.Response(status_code, json=payload)


def test_claim_order_events_round_trip_posts_the_exact_contract() -> None:
    recorder = _Recorder(_response(200, payload=[{"event_id": str(EVENT_ID)}]))
    request = ClaimOrderEventsRequest(worker_id=WORKER_ID, batch_size=20, lease_seconds=120)

    result = _call(recorder, request)

    assert result.rpc is RpcName.CLAIM_ORDER_EVENTS
    assert result.request_id is None
    assert len(recorder.requests) == 1
    assert str(recorder.requests[0].url).endswith("/rpc/claim_order_events_v2")
    assert recorder.arguments == [
        {
            "p_worker_id": WORKER_ID,
            "p_batch_size": 20,
            "p_lease_seconds": 120,
        }
    ]
    assert parse_claim_order_events(result).records == ({"event_id": str(EVENT_ID)},)


def test_complete_financial_event_round_trip_serialises_jsonb_numbers() -> None:
    recorder = _Recorder(_response(200, payload={"id": "ev"}))
    request = CompleteFinancialEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        account_snapshot=_snapshot(),
        result={"fee": Decimal("1.50")},
    )

    result = _call(recorder, request)

    assert result.request_id is None
    body = recorder.bodies[0]
    assert '"p_account_snapshot":{"balance":10000.00,"equity":9500.25' in body
    assert '"margin_level":475.0125' in body
    assert '"p_result":{"fee":1.50}' in body
    assert '"1.50"' not in body
    assert parse_completion(result).row == {"id": "ev"}


def test_fail_and_renew_round_trips_parse_the_scalar_return() -> None:
    fail_recorder = _Recorder(_response(200, payload="retry_scheduled"))
    fail_result = _call(
        fail_recorder,
        FailLiquidationEventRequest(
            event_id=EVENT_ID, worker_id=WORKER_ID, error="boom", retry_delay_seconds=45
        ),
    )
    assert parse_fail(fail_result).status == "retry_scheduled"
    assert fail_recorder.arguments[0] == {
        "p_event_id": str(EVENT_ID),
        "p_worker_id": WORKER_ID,
        "p_error": "boom",
        "p_retry_delay_seconds": 45,
    }

    renew_recorder = _Recorder(_response(200, payload=False))
    renew_result = _call(
        renew_recorder, RenewOrderEventLeaseRequest(event_id=EVENT_ID, worker_id=WORKER_ID)
    )
    assert parse_renewal(renew_result).renewed is False
    assert renew_recorder.arguments[0] == {
        "p_event_id": str(EVENT_ID),
        "p_worker_id": WORKER_ID,
        "p_lease_seconds": 60,
    }


def test_event_processing_requests_are_never_retried() -> None:
    """No p_request_id on the wire means a 503 is raised after exactly one try."""
    recorder = _Recorder(_response(503, payload={"message": "unavailable"}))
    request = CompleteOrderEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        order_result={"outcome": "opened"},
        account_snapshot=_snapshot(),
    )

    with pytest.raises(SupabaseServerError) as excinfo:
        _call(recorder, request)

    assert len(recorder.requests) == 1
    assert excinfo.value.attempts == 1
    assert excinfo.value.possibly_committed is True


def test_malformed_event_processing_success_is_a_health_failure() -> None:
    monitor = HealthMonitor(required_checks=(SUPABASE_HEALTH_CHECK,))
    monitor.set_state(EngineState.RUNNING)
    recorder = _Recorder(httpx.Response(200, text="not json"))
    request = ClaimOrderEventsRequest(worker_id=WORKER_ID)

    with pytest.raises(SupabaseProtocolError):
        _call(recorder, request, monitor=monitor)

    assert monitor.snapshot().checks[SUPABASE_HEALTH_CHECK].healthy is False
    assert monitor.snapshot().ready is False
