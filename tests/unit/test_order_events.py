"""Unit tests for the Phase 5.4A typed order-event parser and request ids.

Covers: typed ``place_order`` / ``cancel_order`` / ``close_order`` parsing
(manual vs automatic close), strict payload validation with stable reasons,
malformed top-level row fields, batch parsing, and the deterministic
``execution_request_id`` (UUIDv5) contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from uuid import UUID, uuid5

import pytest

from tmtrustmoney_engine.domain.models import CloseReason, OrderSide, OrderType
from tmtrustmoney_engine.orders.events import (
    EXECUTION_REQUEST_NAMESPACE,
    CancelOrderEvent,
    CloseOrderEvent,
    OrderEventError,
    OrderEventReason,
    PlaceOrderEvent,
    execution_request_id,
    parse_order_event,
    parse_order_events,
)

EVENT_ID = UUID("11111111-1111-4111-8111-111111111111")
REQUEST_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")
ORDER_ID = UUID("44444444-4444-4444-8444-444444444444")
OTHER_ORDER_ID = UUID("55555555-5555-4555-8555-555555555555")


def _base_row(event_type: str) -> dict[str, object]:
    return {
        "id": str(EVENT_ID),
        "request_id": str(REQUEST_ID),
        "user_id": str(USER_ID),
        "event_type": event_type,
    }


def _place_row(**payload_overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "symbol": "XAUUSD",
        "side": "buy",
        "order_type": "market",
        "size": Decimal("0.10"),
        "pending_price": None,
        "take_profit": None,
        "stop_loss": None,
        "client_request_id": "req-1",
    }
    payload.update(payload_overrides)
    return {**_base_row("place_order"), "order_id": None, "payload": payload}


def _cancel_row(payload: Mapping[str, object] | None = None) -> dict[str, object]:
    return {
        **_base_row("cancel_order"),
        "order_id": str(ORDER_ID),
        "payload": {} if payload is None else payload,
    }


def _close_row(payload: Mapping[str, object] | None = None) -> dict[str, object]:
    return {
        **_base_row("close_order"),
        "order_id": str(ORDER_ID),
        "payload": {} if payload is None else payload,
    }


# --------------------------------------------------------------------------- #
# Valid parses
# --------------------------------------------------------------------------- #


def test_parse_place_event_parses_all_confirmed_fields() -> None:
    event = parse_order_event(_place_row())

    assert isinstance(event, PlaceOrderEvent)
    assert event.event_id == EVENT_ID
    assert event.request_id == REQUEST_ID
    assert event.user_id == USER_ID
    assert event.symbol == "XAUUSD"
    assert event.side is OrderSide.BUY
    assert event.order_type is OrderType.MARKET
    assert event.size == Decimal("0.10")
    assert event.pending_price is None
    assert event.take_profit is None
    assert event.stop_loss is None
    assert event.client_request_id == "req-1"
    assert event.order_id is None


def test_parse_place_event_coerces_integer_json_numbers_to_decimal() -> None:
    event = parse_order_event(_place_row(size=1000))
    assert isinstance(event, PlaceOrderEvent)
    assert isinstance(event.size, Decimal)
    assert event.size == Decimal("1000")


def test_parse_place_event_accepts_pending_prices() -> None:
    event = parse_order_event(
        _place_row(
            order_type="limit",
            pending_price=Decimal("2000.00"),
            take_profit=Decimal("2050.00"),
            stop_loss=Decimal("1990.00"),
        )
    )
    assert isinstance(event, PlaceOrderEvent)
    assert event.order_type is OrderType.LIMIT
    assert event.pending_price == Decimal("2000.00")
    assert event.take_profit == Decimal("2050.00")
    assert event.stop_loss == Decimal("1990.00")


def test_parse_cancel_event() -> None:
    event = parse_order_event(_cancel_row())
    assert isinstance(event, CancelOrderEvent)
    assert event.order_id == ORDER_ID
    assert event.event_id == EVENT_ID
    assert event.request_id == REQUEST_ID
    assert event.user_id == USER_ID


def test_parse_close_event_defaults_to_manual_close() -> None:
    event = parse_order_event(_close_row())
    assert isinstance(event, CloseOrderEvent)
    assert event.order_id == ORDER_ID
    assert event.close_reason is CloseReason.MANUAL


@pytest.mark.parametrize("reason", ["take_profit", "stop_loss"])
def test_parse_close_event_parses_automatic_close(reason: str) -> None:
    event = parse_order_event(_close_row({"close_reason": reason}))
    assert isinstance(event, CloseOrderEvent)
    assert event.close_reason is CloseReason(reason)


def test_parse_order_events_preserves_order() -> None:
    events = parse_order_events([_close_row(), _cancel_row(), _place_row()])
    assert len(events) == 3
    assert isinstance(events[0], CloseOrderEvent)
    assert isinstance(events[1], CancelOrderEvent)
    assert isinstance(events[2], PlaceOrderEvent)


@pytest.mark.parametrize("event_type", ["place_order", "cancel_order", "close_order"])
def test_parse_order_event_accepts_exact_live_table_row_shape(event_type: str) -> None:
    # The live ``claim_order_events_v2`` returns ``SETOF order_events`` whose
    # primary key is ``id``; the row carries exactly the documented columns.
    # ``id`` is parsed and mapped to the internal ``event_id``.
    row: dict[str, object] = {
        "id": str(EVENT_ID),
        "request_id": str(REQUEST_ID),
        "user_id": str(USER_ID),
        "event_type": event_type,
        "order_id": None if event_type == "place_order" else str(ORDER_ID),
        "payload": (
            _place_row()["payload"]
            if event_type == "place_order"
            else {}
        ),
    }
    event = parse_order_event(row)
    assert event.event_id == EVENT_ID
    assert event.request_id == REQUEST_ID
    assert event.user_id == USER_ID
    if event_type == "place_order":
        assert isinstance(event, PlaceOrderEvent)
    elif event_type == "cancel_order":
        assert isinstance(event, CancelOrderEvent)
        assert event.order_id == ORDER_ID
    else:
        assert isinstance(event, CloseOrderEvent)
        assert event.order_id == ORDER_ID
        assert event.close_reason is CloseReason.MANUAL


def test_parse_order_event_rejects_non_mapping_record() -> None:
    with pytest.raises(TypeError):
        parse_order_event(["id"])  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Malformed top-level row fields
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("key", "bad", "reason"),
    [
        ("id", None, OrderEventReason.MISSING_EVENT_ID),
        ("id", "not-a-uuid", OrderEventReason.INVALID_EVENT_ID),
        ("id", 123, OrderEventReason.INVALID_EVENT_ID),
        ("request_id", None, OrderEventReason.MISSING_REQUEST_ID),
        ("request_id", "nope", OrderEventReason.INVALID_REQUEST_ID),
        ("user_id", None, OrderEventReason.MISSING_USER_ID),
        ("user_id", "nope", OrderEventReason.INVALID_USER_ID),
    ],
)
def test_parse_order_event_rejects_malformed_identity_fields(
    key: str, bad: object, reason: OrderEventReason
) -> None:
    row = _place_row()
    row[key] = bad
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is reason


def test_parse_order_event_requires_event_type() -> None:
    row = _place_row()
    del row["event_type"]
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.MISSING_EVENT_TYPE


@pytest.mark.parametrize("bad", ["close", "place", "update_order", "", 5])
def test_parse_order_event_rejects_unsupported_event_type(bad: object) -> None:
    row = _place_row()
    row["event_type"] = bad
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.UNSUPPORTED_EVENT_TYPE


# --------------------------------------------------------------------------- #
# Malformed place_order payloads
# --------------------------------------------------------------------------- #


def test_parse_place_event_rejects_unexpected_order_id() -> None:
    row = _place_row()
    row["order_id"] = str(ORDER_ID)
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.UNEXPECTED_ORDER_ID


def test_parse_place_event_rejects_unknown_payload_field() -> None:
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(_place_row(extra="nope"))
    assert excinfo.value.reason is OrderEventReason.UNKNOWN_PAYLOAD_FIELD


def test_parse_place_event_rejects_non_object_payload() -> None:
    row = _place_row()
    row["payload"] = ["not", "mapping"]
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.MALFORMED_PAYLOAD


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("symbol", ""),
        ("symbol", 5),
        ("side", "b"),
        ("side", 1),
        ("order_type", "limit2"),
        ("order_type", True),
        ("size", Decimal("0")),
        ("size", Decimal("-1")),
        ("size", Decimal("NaN")),
        ("size", Decimal("Infinity")),
        ("size", 0.5),
        ("size", True),
        ("size", "0.1"),
        ("pending_price", Decimal("-1")),
        ("pending_price", 0.5),
        ("take_profit", Decimal("0")),
        ("stop_loss", Decimal("Infinity")),
        ("client_request_id", ""),
        ("client_request_id", None),
    ],
)
def test_parse_place_event_rejects_invalid_payload_field(
    key: str, bad: object
) -> None:
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(_place_row(**{key: bad}))
    assert excinfo.value.reason is OrderEventReason.INVALID_PAYLOAD_FIELD


# --------------------------------------------------------------------------- #
# Malformed cancel_order / close_order payloads
# --------------------------------------------------------------------------- #


def test_parse_cancel_event_requires_order_id() -> None:
    row = _cancel_row()
    row["order_id"] = None
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.MISSING_ORDER_ID


def test_parse_cancel_event_rejects_invalid_order_id() -> None:
    row = _cancel_row()
    row["order_id"] = "nope"
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.INVALID_ORDER_ID


@pytest.mark.parametrize("payload", [{"close_reason": "manual"}, {"x": 1}])
def test_parse_cancel_event_rejects_any_non_empty_payload(
    payload: Mapping[str, object],
) -> None:
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(_cancel_row(payload))
    assert excinfo.value.reason is OrderEventReason.INVALID_PAYLOAD_FIELD


def test_parse_close_event_requires_order_id() -> None:
    row = _close_row()
    row["order_id"] = None
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.MISSING_ORDER_ID


def test_parse_close_event_rejects_invalid_order_id() -> None:
    row = _close_row()
    row["order_id"] = "nope"
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(row)
    assert excinfo.value.reason is OrderEventReason.INVALID_ORDER_ID


@pytest.mark.parametrize(
    "payload",
    [
        {"close_reason": "manual"},
        {"close_reason": "liquidation"},
        {"close_reason": "other"},
        {"close_reason": 1},
        {"close_reason": None},
    ],
)
def test_parse_close_event_rejects_invalid_close_reason(
    payload: Mapping[str, object],
) -> None:
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(_close_row(payload))
    assert excinfo.value.reason is OrderEventReason.INVALID_PAYLOAD_FIELD


def test_parse_close_event_rejects_unknown_payload_field() -> None:
    with pytest.raises(OrderEventError) as excinfo:
        parse_order_event(_close_row({"close_reason": "stop_loss", "x": 1}))
    assert excinfo.value.reason is OrderEventReason.UNKNOWN_PAYLOAD_FIELD


# --------------------------------------------------------------------------- #
# Deterministic execution request id
# --------------------------------------------------------------------------- #


def test_execution_request_id_is_deterministic_across_calls() -> None:
    assert execution_request_id(ORDER_ID) == execution_request_id(ORDER_ID)


def test_execution_request_id_differs_between_order_ids() -> None:
    assert execution_request_id(ORDER_ID) != execution_request_id(OTHER_ORDER_ID)


def test_execution_request_id_is_a_uuidv5_over_the_documented_namespace() -> None:
    expected = uuid5(EXECUTION_REQUEST_NAMESPACE, str(ORDER_ID))
    assert execution_request_id(ORDER_ID) == expected
    assert execution_request_id(ORDER_ID).version == 5
    assert isinstance(execution_request_id(ORDER_ID), UUID)


def test_execution_request_id_rejects_non_uuid() -> None:
    with pytest.raises(TypeError):
        execution_request_id("not-a-uuid")  # type: ignore[arg-type]
