"""Structural order validation.

Validates an incoming ``Order`` against a resolved ``Instrument`` and the
current ``MarketState`` before any execution decision is made (Phase 5.3).
Pure, synchronous and stateless: the caller supplies the resolved instrument
(or an explicit missing-instrument result), the market state and the UTC clock,
so the validator performs no I/O and mutates nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from tmtrustmoney_engine.domain.models import Instrument, Order, OrderSide, OrderType
from tmtrustmoney_engine.state.market_state import MarketState


class OrderValidationReason(StrEnum):
    """Stable, machine-readable reason codes for rejected orders."""

    UNKNOWN_INSTRUMENT = "unknown_instrument"
    INSTRUMENT_DISABLED = "instrument_disabled"
    SYMBOL_MISMATCH = "symbol_mismatch"
    UNSUPPORTED_SYMBOL = "unsupported_symbol"
    QUOTE_MISSING = "quote_missing"
    QUOTE_STALE = "quote_stale"
    QUOTE_SYMBOL_MISMATCH = "quote_symbol_mismatch"
    SIZE_NOT_POSITIVE = "size_not_positive"
    SIZE_BELOW_MIN = "size_below_min"
    SIZE_ABOVE_MAX = "size_above_max"
    SIZE_NOT_STEP_MULTIPLE = "size_not_step_multiple"
    UNSUPPORTED_SIDE = "unsupported_side"
    UNSUPPORTED_ORDER_TYPE = "unsupported_order_type"
    SL_TP_DIRECTION_BUY = "sl_tp_direction_buy"
    SL_TP_DIRECTION_SELL = "sl_tp_direction_sell"


class OrderValidationError(ValueError):
    """Raised when an order fails structural validation.

    ``reason`` is a stable ``OrderValidationReason`` code; the human-readable
    ``message`` follows the project convention (lowercase, names the field and
    the rule, never echoes values).
    """

    def __init__(self, reason: OrderValidationReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _require_aware_utc(value: object, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a timezone-aware datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise TypeError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)



class QuoteSide(StrEnum):
    """Which side of the book an execution uses."""

    BID = "bid"
    ASK = "ask"


def execution_quote_side(position_side: OrderSide, *, closing: bool) -> QuoteSide:
    """Map a position side and open/close intent to the execution quote side.

    Confirmed TrustMoney rule (Phase 5.3):

    - opening a long (buy) fills at the ask;
    - opening a short (sell) fills at the bid;
    - closing a long (buy) position executes as a sell, filling at the bid;
    - closing a short (sell) position executes as a buy, filling at the ask.

    ``position_side`` is the side of the *position* being opened or closed, not
    the direction of the closing order. This is a pure mapping used to validate
    market-execution prerequisites; it performs no execution and computes no
    fill.
    """
    if position_side is OrderSide.BUY:
        return QuoteSide.BID if closing else QuoteSide.ASK
    if position_side is OrderSide.SELL:
        return QuoteSide.ASK if closing else QuoteSide.BID
    raise TypeError("position_side must be an OrderSide")


def is_step_multiple(size: Decimal, step_size: Decimal) -> bool:
    """True when ``size`` is an exact integer multiple of ``step_size``.

    ``Decimal`` arithmetic only; no float conversion. The boundary is exact,
    so ``Decimal("0.015") % Decimal("0.01") == Decimal("0.005")`` is not a
    multiple while ``Decimal("0.02") % Decimal("0.01") == Decimal("0.00")`` is.
    """
    return size % step_size == 0


def validate_order(
    order: Order,
    *,
    instrument: Instrument | None,
    quote_state: MarketState,
    now: datetime | None = None,
) -> None:
    """Validate ``order`` structurally against ``instrument`` and ``quote_state``.

    Args:
        order: the order to validate (must be an ``Order``).
        instrument: the resolved instrument for ``order.symbol``, or ``None``
            to report an explicit missing-instrument result (unknown instrument).
        quote_state: the current ``MarketState``; used only for market orders.
        now: the UTC clock used for quote freshness. Required when validating a
            market order; must be timezone-aware and is normalised to UTC.
            Ignored for non-market orders.

    Raises:
        TypeError: if an argument has the wrong runtime type, or ``now`` is
            naive or not a datetime.
        OrderValidationError: with a stable ``OrderValidationReason`` when the
            order fails structural validation.

    The function is pure and stateless: it never mutates ``order``,
    ``instrument``, ``quote_state`` or any quote, and performs no I/O.

    The validator never infers open/close intent from persisted order fields
    (``close_reason``/``exit_price``/``closed_at``): those are not authoritative.
    Authoritative discrimination is deferred until the order-event contract
    explicitly provides it, so no quote-side mapping is performed here.
    """
    if not isinstance(order, Order):
        raise TypeError("order must be an Order")
    if instrument is not None and not isinstance(instrument, Instrument):
        raise TypeError("instrument must be an Instrument or None")
    if not isinstance(quote_state, MarketState):
        raise TypeError("quote_state must be a MarketState")
    utc_now = _require_aware_utc(now, "now") if now is not None else None

    if instrument is None:
        raise OrderValidationError(
            OrderValidationReason.UNKNOWN_INSTRUMENT,
            f"instrument {order.symbol} is unknown",
        )
    if not instrument.enabled:
        raise OrderValidationError(
            OrderValidationReason.INSTRUMENT_DISABLED,
            f"instrument {order.symbol} is disabled",
        )
    if order.symbol != instrument.symbol:
        raise OrderValidationError(
            OrderValidationReason.SYMBOL_MISMATCH,
            f"order symbol {order.symbol} does not match instrument {instrument.symbol}",
        )

    if not isinstance(order.side, OrderSide):
        raise OrderValidationError(
            OrderValidationReason.UNSUPPORTED_SIDE, "side must be an OrderSide"
        )
    if not isinstance(order.order_type, OrderType):
        raise OrderValidationError(
            OrderValidationReason.UNSUPPORTED_ORDER_TYPE, "order_type must be an OrderType"
        )

    _validate_size(order, instrument)
    _validate_sl_tp(order)

    if order.order_type is OrderType.MARKET:
        _validate_market_quote(order, quote_state, utc_now)


def _validate_size(order: Order, instrument: Instrument) -> None:
    if not order.size.is_finite() or order.size <= 0:
        raise OrderValidationError(
            OrderValidationReason.SIZE_NOT_POSITIVE, "size must be positive"
        )
    if order.size < instrument.min_size:
        raise OrderValidationError(
            OrderValidationReason.SIZE_BELOW_MIN,
            f"size {order.size} is below min_size {instrument.min_size}",
        )
    if order.size > instrument.max_size:
        raise OrderValidationError(
            OrderValidationReason.SIZE_ABOVE_MAX,
            f"size {order.size} exceeds max_size {instrument.max_size}",
        )
    if not is_step_multiple(order.size, instrument.step_size):
        raise OrderValidationError(
            OrderValidationReason.SIZE_NOT_STEP_MULTIPLE,
            f"size {order.size} is not a multiple of step_size {instrument.step_size}",
        )


def _validate_sl_tp(order: Order) -> None:
    """Enforce the confirmed directional SL/TP relationships.

    Buy: stop_loss < entry < take_profit. Sell: take_profit < entry <
    stop_loss. Only checked when a reliable reference price (``entry_price``)
    is present; without it the relationship cannot be evaluated and is skipped.
    No minimum-distance rule is applied (not confirmed).
    """
    entry = order.entry_price
    if entry is None:
        return

    if order.side is OrderSide.BUY:
        if order.stop_loss is not None and order.stop_loss >= entry:
            raise OrderValidationError(
                OrderValidationReason.SL_TP_DIRECTION_BUY,
                "stop_loss must be below entry for a buy order",
            )
        if order.take_profit is not None and order.take_profit <= entry:
            raise OrderValidationError(
                OrderValidationReason.SL_TP_DIRECTION_BUY,
                "take_profit must be above entry for a buy order",
            )
    elif order.side is OrderSide.SELL:
        if order.stop_loss is not None and order.stop_loss <= entry:
            raise OrderValidationError(
                OrderValidationReason.SL_TP_DIRECTION_SELL,
                "stop_loss must be above entry for a sell order",
            )
        if order.take_profit is not None and order.take_profit >= entry:
            raise OrderValidationError(
                OrderValidationReason.SL_TP_DIRECTION_SELL,
                "take_profit must be below entry for a sell order",
            )


def _validate_market_quote(
    order: Order, quote_state: MarketState, now: datetime | None
) -> None:
    """Validate the market-execution quote prerequisite.

    Order of checks, each with a distinct reason: unsupported symbol, missing
    quote, stale quote, then a final symbol consistency check on the fresh
    quote. Freshness and availability are delegated to the existing
    ``MarketState`` semantics (never duplicated or weakened here).

    Side availability is guaranteed by the ``MarketQuote`` domain model: bid
    and ask are mandatory, finite, positive Decimals validated at construction
    (``MarketQuote.__post_init__``), so they are not checked or duplicated here.
    """
    if order.symbol not in quote_state.supported_symbols:
        raise OrderValidationError(
            OrderValidationReason.UNSUPPORTED_SYMBOL,
            f"unsupported symbol: {order.symbol}",
        )
    if not quote_state.has_quote(order.symbol):
        raise OrderValidationError(
            OrderValidationReason.QUOTE_MISSING,
            f"price feed has no quote for {order.symbol}",
        )
    if now is None:
        raise TypeError("now is required when validating a market order")
    if not quote_state.is_fresh(order.symbol, now):
        raise OrderValidationError(
            OrderValidationReason.QUOTE_STALE,
            f"quote for {order.symbol} is stale",
        )
    quote = quote_state.fresh_quote(order.symbol, now)
    assert quote is not None
    if quote.symbol != order.symbol:
        raise OrderValidationError(
            OrderValidationReason.QUOTE_SYMBOL_MISMATCH,
            f"quote symbol {quote.symbol} does not match order symbol {order.symbol}",
        )
    # The ``MarketQuote`` domain model itself guarantees both sides: bid and
    # ask are mandatory, finite, positive Decimals validated at construction.
    # This validator therefore does not check optional quote sides, and it does
    # not invoke ``execution_quote_side``: that pure helper maps the required
    # side only when a caller explicitly supplies the open/close intent, which
    # cannot be inferred from persisted order fields in this phase.

