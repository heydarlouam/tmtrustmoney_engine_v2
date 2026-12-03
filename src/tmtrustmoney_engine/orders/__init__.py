"""Order processing.

Turns claimed order events into validated executions against current market
state and account state. This is the only package allowed to drive the order
state machine.

Phase 5.3 added the structural order validator (``validation.py``): a pure,
synchronous, stateless component that validates an incoming ``Order`` against a
resolved ``Instrument`` and the current ``MarketState``. It performs no I/O
and mutates nothing.

Phase 5.4A added the typed V2 order-event parsing (``events.py``): immutable
``PlaceOrderEvent`` / ``CancelOrderEvent`` / ``CloseOrderEvent`` models with
strict payload validation and stable ``OrderEventError`` reasons, plus the
deterministic ``execution_request_id`` (UUIDv5) helper.
"""

from tmtrustmoney_engine.orders.events import (
    EXECUTION_REQUEST_NAMESPACE,
    CancelOrderEvent,
    CloseOrderEvent,
    OrderEvent,
    OrderEventError,
    OrderEventReason,
    PlaceOrderEvent,
    execution_request_id,
    parse_order_event,
    parse_order_events,
)
from tmtrustmoney_engine.orders.validation import (
    OrderValidationError,
    OrderValidationReason,
    QuoteSide,
    execution_quote_side,
    is_step_multiple,
    validate_order,
)

__all__ = [
    "EXECUTION_REQUEST_NAMESPACE",
    "CancelOrderEvent",
    "CloseOrderEvent",
    "OrderEvent",
    "OrderEventError",
    "OrderEventReason",
    "OrderValidationError",
    "OrderValidationReason",
    "PlaceOrderEvent",
    "QuoteSide",
    "execution_quote_side",
    "execution_request_id",
    "is_step_multiple",
    "parse_order_event",
    "parse_order_events",
    "validate_order",
]
