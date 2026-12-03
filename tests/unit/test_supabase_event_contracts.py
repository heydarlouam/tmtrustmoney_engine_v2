"""Tests for the engine event-processing RPC contracts (Phase 3).

Pins the 12 confirmed RPC names, authentication contexts, ``p_*`` argument
mappings and the JSONB Decimal/number serialisation rules. A change here must
come from the confirmed SQL contracts, not from a guess.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest

from tmtrustmoney_engine.integrations.supabase.contracts import (
    MAX_BATCH_SIZE,
    MAX_LEASE_SECONDS,
    MAX_RETRY_DELAY_SECONDS,
    MIN_BATCH_SIZE,
    MIN_LEASE_SECONDS,
    MIN_RETRY_DELAY_SECONDS,
    AccountSnapshot,
    ClaimFinancialEventsRequest,
    ClaimLiquidationEventsRequest,
    ClaimOrderEventsRequest,
    CompleteFinancialEventRequest,
    CompleteLiquidationEventRequest,
    CompleteOrderEventRequest,
    FailFinancialEventRequest,
    FailLiquidationEventRequest,
    FailOrderEventRequest,
    FailStatus,
    RenewFinancialEventLeaseRequest,
    RenewLiquidationEventLeaseRequest,
    RenewOrderEventLeaseRequest,
    RpcAuthContext,
    RpcName,
    contract_for,
    durable_request_id,
    request_identifier,
)
from tmtrustmoney_engine.integrations.supabase.json_codec import (
    JsonCodecError,
    encode_json,
)

EVENT_ID = UUID("11111111-1111-4111-8111-111111111111")
WORKER_ID = "engine-1"


def _snapshot(margin_level: Decimal | None = Decimal("475.0125")) -> AccountSnapshot:
    return AccountSnapshot(
        balance=Decimal("10000.00"),
        equity=Decimal("9500.25"),
        floating_pnl=Decimal("-499.75"),
        used_margin=Decimal("2000.00"),
        free_margin=Decimal("7500.25"),
        pending_margin=Decimal("0.00"),
        margin_level=margin_level,
    )


EVENT_PROCESSING_NAMES = {
    RpcName.CLAIM_ORDER_EVENTS,
    RpcName.COMPLETE_ORDER_EVENT,
    RpcName.FAIL_ORDER_EVENT,
    RpcName.RENEW_ORDER_EVENT_LEASE,
    RpcName.CLAIM_FINANCIAL_EVENTS,
    RpcName.COMPLETE_FINANCIAL_EVENT,
    RpcName.FAIL_FINANCIAL_EVENT,
    RpcName.RENEW_FINANCIAL_EVENT_LEASE,
    RpcName.CLAIM_LIQUIDATION_EVENTS,
    RpcName.COMPLETE_LIQUIDATION_EVENT,
    RpcName.FAIL_LIQUIDATION_EVENT,
    RpcName.RENEW_LIQUIDATION_EVENT_LEASE,
}


def test_all_twelve_event_processing_rpcs_are_engine_context_and_documented() -> None:
    for name in EVENT_PROCESSING_NAMES:
        contract = contract_for(name)
        assert contract.context is RpcAuthContext.ENGINE
        assert contract.arguments_documented is True


def test_claim_contracts_declare_the_event_relation() -> None:
    assert contract_for(RpcName.CLAIM_ORDER_EVENTS).returns == "order_events"
    assert contract_for(RpcName.CLAIM_FINANCIAL_EVENTS).returns == "financial_events"
    assert contract_for(RpcName.CLAIM_LIQUIDATION_EVENTS).returns == "liquidation_events"


def test_claim_order_events_maps_every_documented_argument() -> None:
    request = ClaimOrderEventsRequest(worker_id=WORKER_ID, batch_size=25, lease_seconds=120)

    assert request.arguments() == {
        "p_worker_id": WORKER_ID,
        "p_batch_size": 25,
        "p_lease_seconds": 120,
    }
    assert request.rpc is RpcName.CLAIM_ORDER_EVENTS


def test_claim_financial_and_liquidation_events_map_the_same_shape() -> None:
    financial = ClaimFinancialEventsRequest(worker_id=WORKER_ID)
    liquidation = ClaimLiquidationEventsRequest(worker_id=WORKER_ID)

    expected = {
        "p_worker_id": WORKER_ID,
        "p_batch_size": 10,
        "p_lease_seconds": 60,
    }
    assert financial.arguments() == expected
    assert liquidation.arguments() == expected
    assert financial.rpc is RpcName.CLAIM_FINANCIAL_EVENTS
    assert liquidation.rpc is RpcName.CLAIM_LIQUIDATION_EVENTS


def test_complete_order_event_maps_every_documented_argument() -> None:
    request = CompleteOrderEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        order_result={"outcome": "opened", "order_id": str(EVENT_ID)},
        account_snapshot=_snapshot(),
    )

    arguments = request.arguments()
    assert arguments["p_event_id"] == str(EVENT_ID)
    assert arguments["p_worker_id"] == WORKER_ID
    assert arguments["p_order_result"] == {"outcome": "opened", "order_id": str(EVENT_ID)}
    assert arguments["p_account_snapshot"] == {
        "balance": Decimal("10000.00"),
        "equity": Decimal("9500.25"),
        "floating_pnl": Decimal("-499.75"),
        "used_margin": Decimal("2000.00"),
        "free_margin": Decimal("7500.25"),
        "pending_margin": Decimal("0.00"),
        "margin_level": Decimal("475.0125"),
    }
    assert request.rpc is RpcName.COMPLETE_ORDER_EVENT


def test_complete_financial_event_orders_snapshot_before_result() -> None:
    request = CompleteFinancialEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        account_snapshot=_snapshot(),
        result={"fee": Decimal("1.50")},
    )

    arguments = request.arguments()
    assert list(arguments) == [
        "p_event_id",
        "p_worker_id",
        "p_account_snapshot",
        "p_result",
    ]
    assert arguments["p_result"] == {"fee": Decimal("1.50")}
    assert request.rpc is RpcName.COMPLETE_FINANCIAL_EVENT


def test_complete_liquidation_event_maps_result_then_snapshot() -> None:
    request = CompleteLiquidationEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        liquidation_result={"outcome": "liquidated", "orders": [{"id": "o1"}]},
        account_snapshot=_snapshot(),
    )

    assert list(request.arguments()) == [
        "p_event_id",
        "p_worker_id",
        "p_liquidation_result",
        "p_account_snapshot",
    ]
    assert request.rpc is RpcName.COMPLETE_LIQUIDATION_EVENT


@pytest.mark.parametrize(
    "request_type",
    [FailOrderEventRequest, FailFinancialEventRequest, FailLiquidationEventRequest],
)
def test_fail_requests_map_every_documented_argument(request_type: type) -> None:
    request = request_type(
        event_id=EVENT_ID, worker_id=WORKER_ID, error="boom", retry_delay_seconds=45
    )

    assert request.arguments() == {
        "p_event_id": str(EVENT_ID),
        "p_worker_id": WORKER_ID,
        "p_error": "boom",
        "p_retry_delay_seconds": 45,
    }
    assert request.arguments()["p_retry_delay_seconds"] == 45


@pytest.mark.parametrize(
    "request_type",
    [
        RenewOrderEventLeaseRequest,
        RenewFinancialEventLeaseRequest,
        RenewLiquidationEventLeaseRequest,
    ],
)
def test_renew_requests_map_every_documented_argument(request_type: type) -> None:
    request = request_type(event_id=EVENT_ID, worker_id=WORKER_ID, lease_seconds=90)

    assert request.arguments() == {
        "p_event_id": str(EVENT_ID),
        "p_worker_id": WORKER_ID,
        "p_lease_seconds": 90,
    }


def test_fail_status_constants_are_the_confirmed_sql_values() -> None:
    assert [status.value for status in FailStatus] == [
        "not_owned",
        "pending",
        "failed",
        "retry_scheduled",
    ]


def test_event_id_is_serialised_as_canonical_uuid_text() -> None:
    event_id = UUID("0f3a7c9e-2f6b-4d1a-9e8c-6a5b4c3d2e1f")
    request = RenewOrderEventLeaseRequest(event_id=event_id, worker_id=WORKER_ID)

    assert request.arguments()["p_event_id"] == "0f3a7c9e-2f6b-4d1a-9e8c-6a5b4c3d2e1f"


def test_argument_mapping_is_order_independent_over_the_wire() -> None:
    a = CompleteFinancialEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        account_snapshot=_snapshot(),
        result={"fee": Decimal("1.50")},
    )
    b = CompleteFinancialEventRequest(
        result={"fee": Decimal("1.50")},
        account_snapshot=_snapshot(),
        worker_id=WORKER_ID,
        event_id=EVENT_ID,
    )

    assert encode_json(a.arguments()) == encode_json(b.arguments())


@pytest.mark.parametrize(
    "worker_id",
    ["", " ", "eng ine", "eng!ne", "e" * 65, 42, True, None],
)
def test_invalid_worker_ids_are_rejected(worker_id: object) -> None:
    with pytest.raises(ValueError):
        ClaimOrderEventsRequest(worker_id=cast(str, worker_id))


def test_valid_worker_ids_are_accepted() -> None:
    for worker_id in ("engine-1", "Engine_2.0", "A", "a" * 64, "T" * 64):
        assert ClaimOrderEventsRequest(worker_id=worker_id).arguments()["p_worker_id"] == worker_id


@pytest.mark.parametrize("batch_size", [0, MIN_BATCH_SIZE - 1, MAX_BATCH_SIZE + 1, 10000])
def test_batch_size_outside_sql_bounds_is_rejected(batch_size: int) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        ClaimOrderEventsRequest(worker_id=WORKER_ID, batch_size=batch_size)


@pytest.mark.parametrize(
    "batch_size",
    [True, False, "10", 10.0, None],
)
def test_batch_size_must_be_an_int_not_a_bool_str_float_or_none(batch_size: object) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        ClaimOrderEventsRequest(worker_id=WORKER_ID, batch_size=cast(int, batch_size))


@pytest.mark.parametrize("batch_size", [MIN_BATCH_SIZE, 25, MAX_BATCH_SIZE])
def test_batch_size_at_the_sql_bounds_is_accepted(batch_size: int) -> None:
    request = ClaimOrderEventsRequest(worker_id=WORKER_ID, batch_size=batch_size)
    assert request.arguments()["p_batch_size"] == batch_size


@pytest.mark.parametrize("lease_seconds", [0, MIN_LEASE_SECONDS - 1, MAX_LEASE_SECONDS + 1])
def test_lease_seconds_outside_sql_bounds_is_rejected(lease_seconds: int) -> None:
    with pytest.raises(ValueError, match="lease_seconds"):
        RenewOrderEventLeaseRequest(
            event_id=EVENT_ID, worker_id=WORKER_ID, lease_seconds=lease_seconds
        )


@pytest.mark.parametrize("lease_seconds", [True, False, "60", 60.0, None])
def test_lease_seconds_must_be_an_int(lease_seconds: object) -> None:
    with pytest.raises(ValueError, match="lease_seconds"):
        RenewOrderEventLeaseRequest(
            event_id=EVENT_ID, worker_id=WORKER_ID, lease_seconds=cast(int, lease_seconds)
        )


@pytest.mark.parametrize("lease_seconds", [MIN_LEASE_SECONDS, 60, MAX_LEASE_SECONDS])
def test_lease_seconds_at_the_sql_bounds_is_accepted(lease_seconds: int) -> None:
    request = RenewOrderEventLeaseRequest(
        event_id=EVENT_ID, worker_id=WORKER_ID, lease_seconds=lease_seconds
    )
    assert request.arguments()["p_lease_seconds"] == lease_seconds


@pytest.mark.parametrize("delay", [-1, -100])
def test_fail_order_and_liquidation_retry_delay_negative_is_rejected(delay: int) -> None:
    for request_type in (FailOrderEventRequest, FailLiquidationEventRequest):
        with pytest.raises(ValueError, match="retry_delay_seconds"):
            request_type(
                event_id=EVENT_ID,
                worker_id=WORKER_ID,
                error="e",
                retry_delay_seconds=delay,
            )


@pytest.mark.parametrize("delay", [True, False, "30", 30.0, None])
def test_fail_order_and_liquidation_retry_delay_must_be_an_int_not_a_bool_str_float_or_none(
    delay: object,
) -> None:
    for request_type in (FailOrderEventRequest, FailLiquidationEventRequest):
        with pytest.raises(ValueError, match="retry_delay_seconds"):
            request_type(
                event_id=EVENT_ID,
                worker_id=WORKER_ID,
                error="e",
                retry_delay_seconds=cast(int, delay),
            )


def test_retry_delay_defaults_to_30_for_all_fail_requests() -> None:
    for request_type in (
        FailOrderEventRequest,
        FailFinancialEventRequest,
        FailLiquidationEventRequest,
    ):
        request = request_type(event_id=EVENT_ID, worker_id=WORKER_ID, error="e")
        assert request.arguments()["p_retry_delay_seconds"] == 30


def test_fail_requests_accept_retry_delay_at_the_sql_bounds() -> None:
    # Verified against the live SQL: all three fail RPCs accept [1, 3600].
    for request_type, delay in (
        (FailOrderEventRequest, MIN_RETRY_DELAY_SECONDS),
        (FailOrderEventRequest, MAX_RETRY_DELAY_SECONDS),
        (FailFinancialEventRequest, MIN_RETRY_DELAY_SECONDS),
        (FailFinancialEventRequest, MAX_RETRY_DELAY_SECONDS),
        (FailLiquidationEventRequest, MIN_RETRY_DELAY_SECONDS),
        (FailLiquidationEventRequest, MAX_RETRY_DELAY_SECONDS),
    ):
        request = request_type(
            event_id=EVENT_ID, worker_id=WORKER_ID, error="e", retry_delay_seconds=delay
        )
        assert request.arguments()["p_retry_delay_seconds"] == delay


def test_fail_requests_reject_retry_delay_outside_the_sql_bounds() -> None:
    for request_type in (
        FailOrderEventRequest,
        FailFinancialEventRequest,
        FailLiquidationEventRequest,
    ):
        for delay in (0, -1, 3601):
            with pytest.raises(ValueError, match="retry_delay_seconds"):
                request_type(
                    event_id=EVENT_ID,
                    worker_id=WORKER_ID,
                    error="e",
                    retry_delay_seconds=delay,
                )


def test_fail_requests_retry_delay_must_be_an_integer() -> None:
    for request_type in (
        FailOrderEventRequest,
        FailFinancialEventRequest,
        FailLiquidationEventRequest,
    ):
        for delay in (True, False, "30", 30.0, None):
            with pytest.raises(ValueError, match="retry_delay_seconds"):
                request_type(
                    event_id=EVENT_ID,
                    worker_id=WORKER_ID,
                    error="e",
                    retry_delay_seconds=cast(int, delay),
                )


@pytest.mark.parametrize("event_id", ["not-a-uuid", 1, None, True])
def test_event_id_must_be_a_uuid(event_id: object) -> None:
    with pytest.raises(ValueError, match="event_id"):
        RenewOrderEventLeaseRequest(event_id=cast(UUID, event_id), worker_id=WORKER_ID)


def test_fail_error_must_be_a_non_empty_string() -> None:
    with pytest.raises(ValueError, match="error"):
        FailOrderEventRequest(event_id=EVENT_ID, worker_id=WORKER_ID, error="  ")
    with pytest.raises(ValueError, match="error"):
        FailOrderEventRequest(event_id=EVENT_ID, worker_id=WORKER_ID, error=cast(str, 123))


# --------------------------------------------------------------------------- #
# JSONB numerics: numbers, not quoted strings; Decimal preserved; null margin
# --------------------------------------------------------------------------- #


def test_snapshot_decimals_encode_as_unquoted_json_numbers() -> None:
    request = CompleteOrderEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        order_result={},
        account_snapshot=_snapshot(),
    )
    body = encode_json(request.arguments())

    assert '"p_account_snapshot":{"balance":10000.00' in body
    assert '"equity":9500.25' in body
    assert '"floating_pnl":-499.75' in body
    assert '"margin_level":475.0125' in body
    assert '"10000.00"' not in body  # a quoted string would change the stored type
    assert '"9500.25"' not in body


def test_snapshot_margin_level_none_encodes_as_json_null() -> None:
    request = CompleteFinancialEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        account_snapshot=_snapshot(margin_level=None),
        result={},
    )
    body = encode_json(request.arguments())

    assert '"margin_level":null' in body
    assert '"margin_level":"' not in body


def test_decoding_a_sent_snapshot_preserves_decimal_precision() -> None:
    snapshot = _snapshot(margin_level=Decimal("80.50000001"))
    body = encode_json(snapshot.to_json_value())

    decoded = __import__("json").loads(body, parse_float=Decimal)
    assert decoded["equity"] == Decimal("9500.25")
    assert decoded["margin_level"] == Decimal("80.50000001")
    assert isinstance(decoded["equity"], Decimal)
    assert isinstance(decoded["margin_level"], Decimal)


def test_nested_jsonb_numeric_values_keep_their_numeric_types() -> None:
    request = CompleteLiquidationEventRequest(
        event_id=EVENT_ID,
        worker_id=WORKER_ID,
        liquidation_result={
            "outcome": "liquidated",
            "orders": [{"exit_price": Decimal("65000.50"), "pnl": Decimal("-12.25")}],
        },
        account_snapshot=_snapshot(),
    )
    body = encode_json(request.arguments())

    assert '"exit_price":65000.50' in body
    assert '"pnl":-12.25' in body
    assert '"65000.50"' not in body


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("balance", "1.5"),
        ("equity", 1.5),
        ("floating_pnl", 1.5),
        ("used_margin", "100"),
        ("free_margin", 80.5),
        ("pending_margin", True),
    ],
)
def test_snapshot_money_fields_reject_non_decimal_numerics(field: str, bad: object) -> None:
    with pytest.raises(ValueError, match="Decimal"):
        dataclasses.replace(_snapshot(), **{field: bad})  # type: ignore[arg-type]


def test_snapshot_margin_level_rejects_non_decimal_non_none() -> None:
    for bad in (True, "80.5", 80.5, 80):
        with pytest.raises(ValueError, match="margin_level"):
            _snapshot(margin_level=cast(Decimal | None, bad))


def test_snapshot_preserves_unknown_extra_fields_and_nested_decimals() -> None:
    snapshot = AccountSnapshot(
        balance=Decimal("1"),
        equity=Decimal("1"),
        floating_pnl=Decimal("1"),
        used_margin=Decimal("1"),
        free_margin=Decimal("1"),
        pending_margin=Decimal("1"),
        extra={
            "broker": "tm",
            "meta": {"weight": Decimal("0.75"), "flags": [1, True, None]},
        },
    )

    value = snapshot.to_json_value()
    assert value["broker"] == "tm"
    assert value["meta"] == {"weight": Decimal("0.75"), "flags": [1, True, None]}
    body = encode_json(value)
    assert '"weight":0.75' in body
    assert '"0.75"' not in body


def test_snapshot_extra_with_a_reserved_field_is_rejected() -> None:
    with pytest.raises(ValueError, match="dedicated attributes"):
        AccountSnapshot(
            balance=Decimal("1"),
            equity=Decimal("1"),
            floating_pnl=Decimal("1"),
            used_margin=Decimal("1"),
            free_margin=Decimal("1"),
            pending_margin=Decimal("1"),
            extra={"balance": Decimal("9")},
        )


def test_snapshot_extra_rejects_float_at_any_depth() -> None:
    with pytest.raises(JsonCodecError, match="float"):
        AccountSnapshot(
            balance=Decimal("1"),
            equity=Decimal("1"),
            floating_pnl=Decimal("1"),
            used_margin=Decimal("1"),
            free_margin=Decimal("1"),
            pending_margin=Decimal("1"),
            extra={"meta": {"x": 0.5}},
        ).to_json_value()


def test_event_processing_requests_are_immutable() -> None:
    request = ClaimOrderEventsRequest(worker_id=WORKER_ID)

    with pytest.raises(dataclasses.FrozenInstanceError):
        request.worker_id = "other"  # type: ignore[misc]


def test_event_processing_requests_are_never_retry_safe_or_durable() -> None:
    """No ``p_request_id`` exists on the wire, so the client never retries them."""
    requests = (
        ClaimOrderEventsRequest(worker_id=WORKER_ID),
        CompleteOrderEventRequest(
            event_id=EVENT_ID,
            worker_id=WORKER_ID,
            order_result={},
            account_snapshot=_snapshot(),
        ),
        FailOrderEventRequest(event_id=EVENT_ID, worker_id=WORKER_ID, error="e"),
        RenewOrderEventLeaseRequest(event_id=EVENT_ID, worker_id=WORKER_ID),
    )

    for request in requests:
        assert request.retry_safe is False
        assert request_identifier(request) is None
        assert durable_request_id(request.arguments()) is None
