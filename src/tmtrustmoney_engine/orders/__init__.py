"""Order processing.

Turns claimed order events into validated executions against current market
state and account state. This is the only package allowed to drive the order
state machine.

Phase 5.3 added the structural order validator (``validation.py``): a pure,
synchronous, stateless component that validates an incoming ``Order`` against a
resolved ``Instrument`` and the current ``MarketState``. It performs no I/O
and mutates nothing.
"""

from tmtrustmoney_engine.orders.validation import (
    OrderValidationError,
    OrderValidationReason,
    QuoteSide,
    execution_quote_side,
    is_step_multiple,
    validate_order,
)

__all__ = [
    "OrderValidationError",
    "OrderValidationReason",
    "QuoteSide",
    "execution_quote_side",
    "is_step_multiple",
    "validate_order",
]
