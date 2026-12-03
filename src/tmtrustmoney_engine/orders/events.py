"""Typed V2 order-event parsing and deterministic execution request ids.

Phase 5.4A. The live ``claim_order_events_v2`` returns ``SETOF order_events``;
the table's primary key is ``id``, which this parser maps to the internal
``event_id``. The remaining assumed row keys (``request_id``, ``user_id``,
``event_type``, ``order_id``, ``payload``) are documented assumptions pinned in
D-029; the unconfirmed per-row column set remains an open question (Q-007).
This module defines the typed parser that turns one claimed row into an
immutable, validated order event model:

- ``PlaceOrderEvent`` — a ``place_order`` event (new order); the payload mirrors
  the confirmed ``create_order_request_v2`` arguments;
- ``CancelOrderEvent`` — a ``cancel_order`` event; targets an existing order id;
- ``CloseOrderEvent`` — a ``close_order`` event; targets an existing order id and
  carries either an explicit automatic close reason (``take_profit`` /
  ``stop_loss``) or none (manual close, payload ``{}``).

The operation is decided by the event type and the order id only: nothing is ever
inferred from ``exit_price`` / ``close_reason`` / any other traded field. Event
payloads are validated strictly; a malformed event is rejected with a stable
``OrderEventReason``.

Unknown top-level row columns are preserved by the claim parser and are ignored
here, never rejected.

Deterministic execution request ids: a retry of the same logical execution must
reuse the same durable id, so the id is a UUIDv5 over the order id under the
fixed documented namespace ``EXECUTION_REQUEST_NAMESPACE`` — never a freshly
generated random UUID. See D-029.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import cast
from uuid import UUID, uuid5

from tmtrustmoney_engine.domain.models import CloseReason, OrderSide, OrderType

# --------------------------------------------------------------------------- #
# Stable errors
# --------------------------------------------------------------------------- #


class OrderEventReason(StrEnum):
    """Stable, machine-readable reason codes for malformed order events."""

    MISSING_EVENT_ID = "missing_event_id"
    INVALID_EVENT_ID = "invalid_event_id"
    MISSING_REQUEST_ID = "missing_request_id"
    INVALID_REQUEST_ID = "invalid_request_id"
    MISSING_USER_ID = "missing_user_id"
    INVALID_USER_ID = "invalid_user_id"
    MISSING_EVENT_TYPE = "missing_event_type"
    UNSUPPORTED_EVENT_TYPE = "unsupported_event_type"
    MISSING_ORDER_ID = "missing_order_id"
    INVALID_ORDER_ID = "invalid_order_id"
    UNEXPECTED_ORDER_ID = "unexpected_order_id"
    MALFORMED_PAYLOAD = "malformed_payload"
    UNKNOWN_PAYLOAD_FIELD = "unknown_payload_field"
    INVALID_PAYLOAD_FIELD = "invalid_payload_field"


class OrderEventError(ValueError):
    """Raised when an order event cannot be parsed.

    ``reason`` is a stable ``OrderEventReason`` code; the human-readable
    ``message`` follows the project convention (lowercase, names the field and
    the rule, never echoes values).
    """

    def __init__(self, reason: OrderEventReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


# --------------------------------------------------------------------------- #
# Typed event models
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class OrderEvent:
    """Base for all parsed order events: identity fields shared by every type."""

    event_id: UUID
    request_id: UUID
    user_id: UUID


@dataclass(frozen=True, slots=True)
class PlaceOrderEvent(OrderEvent):
    """A ``place_order`` event: a new-order request.

    The payload mirrors the confirmed ``create_order_request_v2`` arguments.
    ``order_id`` is always ``None``: a place event does not target an existing
    order. ``pending_price`` / ``take_profit`` / ``stop_loss`` are nullable.
    """

    symbol: str
    side: OrderSide
    order_type: OrderType
    size: Decimal
    pending_price: Decimal | None
    take_profit: Decimal | None
    stop_loss: Decimal | None
    client_request_id: str
    order_id: None = None


@dataclass(frozen=True, slots=True)
class CancelOrderEvent(OrderEvent):
    """A ``cancel_order`` event: cancels the order ``order_id``.

    The payload must be empty ``{}``; no close reason is involved.
    """

    order_id: UUID


@dataclass(frozen=True, slots=True)
class CloseOrderEvent(OrderEvent):
    """A ``close_order`` event: closes the order ``order_id``.

    The payload is either empty ``{}`` (manual close, ``close_reason`` is
    ``CloseReason.MANUAL``) or contains exactly ``close_reason`` with the value
    ``take_profit`` / ``stop_loss`` (automatic close). A payload close reason of
    ``manual`` is rejected: manual closes carry an empty payload.
    """

    order_id: UUID
    close_reason: CloseReason


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #

# Claim row keys from the order-event claim RPC. The live
# ``claim_order_events_v2`` returns ``SETOF order_events`` whose primary key is
# ``id`` — mapped to the internal ``event_id``; the remaining keys are assumed
# and pinned in D-029 (Q-007 remains open for unconfirmed columns).
_ROW_ID = "id"
_ROW_REQUEST_ID = "request_id"
_ROW_USER_ID = "user_id"
_ROW_EVENT_TYPE = "event_type"
_ROW_ORDER_ID = "order_id"
_ROW_PAYLOAD = "payload"

_PLACE_PAYLOAD_KEYS = frozenset(
    {
        "symbol",
        "side",
        "order_type",
        "size",
        "pending_price",
        "take_profit",
        "stop_loss",
        "client_request_id",
    }
)
_CLOSE_PAYLOAD_KEYS = frozenset({"close_reason"})

_KNOWN_EVENT_TYPES = frozenset({"place_order", "cancel_order", "close_order"})


def parse_order_event(record: Mapping[str, object]) -> OrderEvent:
    """Parse one claimed order-event row into a typed, validated event.

    The operation is decided by ``event_type`` alone; ``order_id`` and the
    payload are validated per type. Never infers anything from ``exit_price``,
    ``close_reason`` or any other traded field.

    Raises:
        TypeError: if ``record`` is not a ``Mapping``.
        OrderEventError: with a stable ``OrderEventReason`` when a required row
            field is missing or invalid, the event type is unsupported, or the
            payload does not match the confirmed per-type shape.
    """
    if not isinstance(record, Mapping):
        raise TypeError("record must be a Mapping")

    event_type = _require_event_type(record)
    event_id = _require_uuid_field(
        record,
        _ROW_ID,
        OrderEventReason.MISSING_EVENT_ID,
        OrderEventReason.INVALID_EVENT_ID,
    )
    request_id = _require_uuid_field(
        record,
        _ROW_REQUEST_ID,
        OrderEventReason.MISSING_REQUEST_ID,
        OrderEventReason.INVALID_REQUEST_ID,
    )
    user_id = _require_uuid_field(
        record,
        _ROW_USER_ID,
        OrderEventReason.MISSING_USER_ID,
        OrderEventReason.INVALID_USER_ID,
    )

    if event_type == "place_order":
        return _parse_place(record, event_id, request_id, user_id)
    if event_type == "cancel_order":
        return _parse_cancel(record, event_id, request_id, user_id)
    return _parse_close(record, event_id, request_id, user_id)


def parse_order_events(records: Sequence[Mapping[str, object]]) -> tuple[OrderEvent, ...]:
    """Parse a claimed batch of order-event rows, preserving order."""
    return tuple(parse_order_event(record) for record in records)


def _require_event_type(record: Mapping[str, object]) -> str:
    raw = record.get(_ROW_EVENT_TYPE)
    if raw is None:
        raise OrderEventError(
            OrderEventReason.MISSING_EVENT_TYPE, "event_type is required"
        )
    if not isinstance(raw, str) or raw not in _KNOWN_EVENT_TYPES:
        raise OrderEventError(
            OrderEventReason.UNSUPPORTED_EVENT_TYPE,
            "event_type must be one of place_order, cancel_order, close_order",
        )
    return raw


def _require_uuid_field(
    record: Mapping[str, object],
    key: str,
    missing_reason: OrderEventReason,
    invalid_reason: OrderEventReason,
) -> UUID:
    raw = record.get(key)
    if raw is None:
        raise OrderEventError(missing_reason, f"{key} is required")
    if not isinstance(raw, str):
        raise OrderEventError(invalid_reason, f"{key} must be a UUID string")
    try:
        return UUID(raw)
    except ValueError:
        raise OrderEventError(
            invalid_reason, f"{key} must be a UUID string"
        ) from None


def _require_payload(record: Mapping[str, object]) -> Mapping[str, object]:
    raw = record.get(_ROW_PAYLOAD)
    if not isinstance(raw, Mapping):
        raise OrderEventError(
            OrderEventReason.MALFORMED_PAYLOAD, "payload must be a JSON object"
        )
    return raw


def _reject_unknown_keys(
    payload: Mapping[str, object], allowed: frozenset[str], label: str
) -> None:
    unknown = set(payload) - allowed
    if unknown:
        raise OrderEventError(
            OrderEventReason.UNKNOWN_PAYLOAD_FIELD,
            f"{label} payload contains unknown fields",
        )


def _coerce_decimal(value: object, name: str) -> Decimal:
    """Coerce a decoded JSON number to ``Decimal`` (int or Decimal only)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    raise OrderEventError(
        OrderEventReason.INVALID_PAYLOAD_FIELD,
        f"{name} must be a JSON number",
    )


def _require_positive_decimal(value: object, name: str) -> Decimal:
    dec = _coerce_decimal(value, name)
    if not dec.is_finite() or dec <= 0:
        raise OrderEventError(
            OrderEventReason.INVALID_PAYLOAD_FIELD,
            f"{name} must be a positive finite number",
        )
    return dec


def _optional_positive_decimal(value: object, name: str) -> Decimal | None:
    if value is None:
        return None
    return _require_positive_decimal(value, name)


def _require_non_empty_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OrderEventError(
            OrderEventReason.INVALID_PAYLOAD_FIELD,
            f"{name} must be a non-empty string",
        )
    return value


def _require_enum_member(enum_cls: type[StrEnum], value: object, name: str) -> StrEnum:
    if not isinstance(value, str):
        raise OrderEventError(
            OrderEventReason.INVALID_PAYLOAD_FIELD,
            f"{name} must be a string enum value",
        )
    try:
        return enum_cls(value)
    except ValueError:
        raise OrderEventError(
            OrderEventReason.INVALID_PAYLOAD_FIELD,
            f"{name} is not a supported value",
        ) from None


def _parse_place(
    record: Mapping[str, object], event_id: UUID, request_id: UUID, user_id: UUID
) -> PlaceOrderEvent:
    raw_order_id = record.get(_ROW_ORDER_ID)
    if raw_order_id is not None:
        raise OrderEventError(
            OrderEventReason.UNEXPECTED_ORDER_ID,
            "place_order event must not carry an order_id",
        )

    payload = _require_payload(record)
    _reject_unknown_keys(payload, _PLACE_PAYLOAD_KEYS, "place_order")

    return PlaceOrderEvent(
        event_id=event_id,
        request_id=request_id,
        user_id=user_id,
        symbol=_require_non_empty_string(payload.get("symbol"), "symbol"),
        side=cast(OrderSide, _require_enum_member(OrderSide, payload.get("side"), "side")),
        order_type=cast(
            OrderType, _require_enum_member(OrderType, payload.get("order_type"), "order_type")
        ),
        size=_require_positive_decimal(payload.get("size"), "size"),
        pending_price=_optional_positive_decimal(payload.get("pending_price"), "pending_price"),
        take_profit=_optional_positive_decimal(payload.get("take_profit"), "take_profit"),
        stop_loss=_optional_positive_decimal(payload.get("stop_loss"), "stop_loss"),
        client_request_id=_require_non_empty_string(
            payload.get("client_request_id"), "client_request_id"
        ),
    )


def _parse_cancel(
    record: Mapping[str, object], event_id: UUID, request_id: UUID, user_id: UUID
) -> CancelOrderEvent:
    order_id = _require_uuid_field(
        record,
        _ROW_ORDER_ID,
        OrderEventReason.MISSING_ORDER_ID,
        OrderEventReason.INVALID_ORDER_ID,
    )
    payload = _require_payload(record)
    if payload:
        raise OrderEventError(
            OrderEventReason.INVALID_PAYLOAD_FIELD,
            "cancel_order payload must be empty",
        )
    return CancelOrderEvent(
        event_id=event_id, request_id=request_id, user_id=user_id, order_id=order_id
    )


def _parse_close(
    record: Mapping[str, object], event_id: UUID, request_id: UUID, user_id: UUID
) -> CloseOrderEvent:
    order_id = _require_uuid_field(
        record,
        _ROW_ORDER_ID,
        OrderEventReason.MISSING_ORDER_ID,
        OrderEventReason.INVALID_ORDER_ID,
    )
    payload = _require_payload(record)
    _reject_unknown_keys(payload, _CLOSE_PAYLOAD_KEYS, "close_order")

    if "close_reason" not in payload:
        close_reason = CloseReason.MANUAL
    else:
        # Only automatic close reasons are allowed in the payload; a manual close
        # carries an empty payload (the confirmed SQL contracts). Any other value
        # (including "manual"/"liquidation" or JSON null) is rejected.
        raw_reason = payload["close_reason"]
        if raw_reason not in (
            CloseReason.TAKE_PROFIT.value,
            CloseReason.STOP_LOSS.value,
        ):
            raise OrderEventError(
                OrderEventReason.INVALID_PAYLOAD_FIELD,
                "close_reason must be take_profit or stop_loss",
            )
        close_reason = CloseReason(raw_reason)

    return CloseOrderEvent(
        event_id=event_id,
        request_id=request_id,
        user_id=user_id,
        order_id=order_id,
        close_reason=close_reason,
    )

# --------------------------------------------------------------------------- #
# Deterministic execution request id (UUIDv5, never a fresh random UUID)
# --------------------------------------------------------------------------- #

# Fixed, documented namespace for execution request ids (D-029). UUIDv5 over the
# canonical string form of the order id: the same order id always yields the
# same execution request id, across retries and across process restarts.
EXECUTION_REQUEST_NAMESPACE = UUID("b2f6a8f0-9a1c-4d2e-8b3f-7c4d5e6f7a8b")


def execution_request_id(order_id: UUID) -> UUID:
    """The deterministic execution request id for ``order_id`` (UUIDv5)."""
    if not isinstance(order_id, UUID):
        raise TypeError("order_id must be a UUID")
    return uuid5(EXECUTION_REQUEST_NAMESPACE, str(order_id))
