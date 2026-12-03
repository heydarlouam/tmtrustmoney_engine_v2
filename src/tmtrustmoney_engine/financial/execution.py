"""Pure, deterministic order-execution calculations (Phase 5.4A).

This module is the financial side of execution: it computes the values an
execution decision needs and the account snapshot that results from it. It is
pure and stateless — no I/O, no global state, no randomness — and every money,
price, quantity and result value is ``Decimal`` (D-004). ``float`` is never
used or accepted.

Contents:

- execution-price selection: cross (mid) fills for triggered pending orders and
  the confirmed Bid/Ask mapping (D-028) for market fills;
- the four pending trigger conditions (buy/sell x limit/stop), evaluated against
  the relevant Bid/Ask side with inclusive boundaries — buy limit/stop against
  the ask, sell limit/stop against the bid; the mid is never used to evaluate a
  trigger, and the approved fill price remains the mid (cross);
- margin and commission per the confirmed formulas: commission = ``(size /
  step_size) x 0.40``; margin = ``(size x contract_size x price) / leverage``
  (leverage from the account, never hardcoded);
- the single rounding policy: 8 decimal places, half-up, matching PostgreSQL
  ``numeric`` round semantics; currency snapshot cells are quantised to 2 dp;
- account snapshot formulas (equity, margin level) and the pending-margin
  transfer on fill/reject.

The pending-trigger and price-selection logic is the execution twin of the
structural validator in ``orders/validation.py`` (Phase 5.3): the validator
rejects structurally invalid orders; this module computes fills. The confirmed
Bid/Ask mapping is mirrored here intentionally — ``financial/`` cannot import
``orders/`` (D-008) — and both implementations are covered by tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from tmtrustmoney_engine.domain.models import AccountSnapshot, MarketQuote, OrderSide, OrderType

# --------------------------------------------------------------------------- #
# Constants and stable errors
# --------------------------------------------------------------------------- #

# The single execution rounding policy: 8 decimal places, half-up. This matches
# PostgreSQL ``numeric`` round semantics (round half away from zero for positive
# values; for the negative half, half-up and half-away are identical).
ROUNDING_PRECISION = Decimal("0.00000001")
ROUNDING_MODE = ROUND_HALF_UP

# Currency snapshot cells (balance, equity, floating_pnl, free_margin) are
# quantised to cents; used/pending margin and margin_level keep 8 dp.
MONEY_PRECISION = Decimal("0.01")

# Commission per step-size unit (confirmed rule, Phase 5.4A).
COMMISSION_PER_STEP = Decimal("0.40")

# Percentage factor used to express margin level.
MARGIN_LEVEL_FACTOR = Decimal("100")


class SnapshotCalculationError(ValueError):
    """Raised when an account-snapshot transition violates a confirmed rule."""


# --------------------------------------------------------------------------- #
# Rounding policy
# --------------------------------------------------------------------------- #


def quantize(value: Decimal, precision: Decimal = ROUNDING_PRECISION) -> Decimal:
    """Quantise ``value`` to ``precision`` with the documented half-up mode."""
    if not isinstance(value, Decimal):
        raise TypeError("value must be a Decimal")
    return value.quantize(precision, rounding=ROUNDING_MODE)


def quantize_money(value: Decimal) -> Decimal:
    """Quantise a currency snapshot cell to cents."""
    return quantize(value, MONEY_PRECISION)


def _require_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal")
    return value


def _require_positive_decimal(value: object, name: str) -> Decimal:
    dec = _require_decimal(value, name)
    if not dec.is_finite() or dec <= 0:
        raise ValueError(f"{name} must be a positive finite Decimal")
    return dec


def _require_non_negative_decimal(value: object, name: str) -> Decimal:
    dec = _require_decimal(value, name)
    if not dec.is_finite() or dec < 0:
        raise ValueError(f"{name} must be a non-negative finite Decimal")
    return dec


# --------------------------------------------------------------------------- #
# Commission and margin
# --------------------------------------------------------------------------- #


def commission_for(size: Decimal, step_size: Decimal) -> Decimal:
    """Commission for an order: ``(size / step_size) x 0.40``, 8 dp."""
    size = _require_positive_decimal(size, "size")
    step_size = _require_positive_decimal(step_size, "step_size")
    return quantize((size / step_size) * COMMISSION_PER_STEP)


def margin_for(
    size: Decimal, contract_size: Decimal, price: Decimal, leverage: int
) -> Decimal:
    """Margin required at ``price``: ``(size x contract_size x price) / leverage``.

    ``leverage`` comes from the account (never hardcoded); it must be a positive
    integer. The result is quantised to 8 dp.
    """
    size = _require_positive_decimal(size, "size")
    contract_size = _require_positive_decimal(contract_size, "contract_size")
    price = _require_positive_decimal(price, "price")
    if isinstance(leverage, bool) or not isinstance(leverage, int) or leverage <= 0:
        raise ValueError("leverage must be a positive integer")
    return quantize((size * contract_size * price) / leverage)


# --------------------------------------------------------------------------- #
# Pending trigger conditions (four combinations, inclusive Bid/Ask boundaries)
# --------------------------------------------------------------------------- #


class PendingTriggerKind(StrEnum):
    """The four pending-order trigger combinations."""

    BUY_LIMIT = "buy_limit"
    SELL_LIMIT = "sell_limit"
    BUY_STOP = "buy_stop"
    SELL_STOP = "sell_stop"


class PendingOrderNotTriggeredError(ValueError):
    """Raised when a pending order's trigger condition is not satisfied.

    ``kind`` is the ``PendingTriggerKind`` that did not trigger.
    """

    def __init__(self, kind: PendingTriggerKind) -> None:
        self.kind = kind
        super().__init__(f"pending order {kind.value} not triggered")


@dataclass(frozen=True, slots=True)
class PendingTrigger:
    """One pending trigger condition, evaluated against the relevant Bid/Ask side.

    The mid is never used to evaluate a trigger. Boundaries are inclusive:

    - buy limit triggers when ``ask <= pending_price``;
    - sell limit triggers when ``bid >= pending_price``;
    - buy stop triggers when ``ask >= pending_price``;
    - sell stop triggers when ``bid <= pending_price``.
    """

    kind: PendingTriggerKind

    def is_triggered(
        self, *, bid: Decimal, ask: Decimal, pending_price: Decimal
    ) -> bool:
        bid = _require_positive_decimal(bid, "bid")
        ask = _require_positive_decimal(ask, "ask")
        pending_price = _require_positive_decimal(pending_price, "pending_price")
        if self.kind is PendingTriggerKind.BUY_LIMIT:
            return ask <= pending_price
        if self.kind is PendingTriggerKind.SELL_LIMIT:
            return bid >= pending_price
        if self.kind is PendingTriggerKind.BUY_STOP:
            return ask >= pending_price
        return bid <= pending_price


def pending_trigger_kind(
    order_type: OrderType, side: OrderSide
) -> PendingTriggerKind | None:
    """The pending trigger kind for an order type/side, or ``None`` for market.

    Raises ``TypeError`` for invalid runtime types or an unsupported order type.
    """
    if not isinstance(order_type, OrderType):
        raise TypeError("order_type must be an OrderType")
    if not isinstance(side, OrderSide):
        raise TypeError("side must be an OrderSide")
    if order_type is OrderType.MARKET:
        return None
    side_long = side is OrderSide.BUY
    if order_type is OrderType.LIMIT:
        return (
            PendingTriggerKind.BUY_LIMIT
            if side_long
            else PendingTriggerKind.SELL_LIMIT
        )
    if order_type is OrderType.STOP:
        return (
            PendingTriggerKind.BUY_STOP
            if side_long
            else PendingTriggerKind.SELL_STOP
        )
    raise TypeError(f"unsupported order type: {order_type!r}")


# --------------------------------------------------------------------------- #
# Execution-price selection (cross for pending, Bid/Ask for market)
# --------------------------------------------------------------------------- #


def execution_price(
    quote: MarketQuote,
    *,
    position_side: OrderSide,
    closing: bool,
    order_type: OrderType,
    pending_price: Decimal | None,
) -> Decimal:
    """The fill price for an execution decision.

    - For a pending order (limit/stop) the trigger is evaluated first against the
      relevant Bid/Ask side (buy limit/stop against the ask, sell limit/stop
      against the bid) — the mid is never used to evaluate a trigger. If it is
      not triggered, ``PendingOrderNotTriggeredError`` is raised. A triggered
      pending order fills at the mid (the cross price).
    - For a market order the confirmed Bid/Ask mapping applies (mirrors
      D-028): opening a buy fills at the ask, opening a sell at the bid, closing
      a buy position at the bid, closing a sell position at the ask.

    ``pending_price`` is required for pending orders and must be ``None`` for
    market orders. The function is pure and never mutates ``quote``.
    """
    if not isinstance(quote, MarketQuote):
        raise TypeError("quote must be a MarketQuote")
    kind = pending_trigger_kind(order_type, position_side)
    if kind is not None:
        if pending_price is None:
            raise ValueError("pending_price is required for a pending order")
        if not PendingTrigger(kind).is_triggered(
            bid=quote.bid, ask=quote.ask, pending_price=pending_price
        ):
            raise PendingOrderNotTriggeredError(kind)
        return quote.mid
    if pending_price is not None:
        raise ValueError("pending_price must be None for a market order")
    if closing:
        return quote.ask if position_side is OrderSide.SELL else quote.bid
    return quote.ask if position_side is OrderSide.BUY else quote.bid


# --------------------------------------------------------------------------- #
# Account snapshot formulas and pending-margin transfers
# --------------------------------------------------------------------------- #


def compute_equity(balance: Decimal, floating_pnl: Decimal) -> Decimal:
    """Equity = balance + floating PnL (rounded to cents)."""
    balance = _require_decimal(balance, "balance")
    floating_pnl = _require_decimal(floating_pnl, "floating_pnl")
    return quantize_money(balance + floating_pnl)


def compute_margin_level(equity: Decimal, used_margin: Decimal) -> Decimal | None:
    """Margin level = ``(equity / used_margin) x 100``, 8 dp.

    ``None`` when no margin is in use (``used_margin == 0``): the level is
    undefined, matching the nullable ``p_account_snapshot.margin_level``.
    """
    equity = _require_decimal(equity, "equity")
    used_margin = _require_non_negative_decimal(used_margin, "used_margin")
    if used_margin == 0:
        return None
    return quantize((equity / used_margin) * MARGIN_LEVEL_FACTOR)


def _require_snapshot(snapshot: object) -> AccountSnapshot:
    if not isinstance(snapshot, AccountSnapshot):
        raise TypeError("snapshot must be an AccountSnapshot")
    return snapshot


def apply_pending_fill(
    snapshot: AccountSnapshot, *, margin: Decimal, commission: Decimal
) -> AccountSnapshot:
    """The snapshot after a pending order fills.

    Confirmed transfer (Phase 5.4A): the reserved ``margin`` moves from
    ``pending_margin`` to ``used_margin``, and ``commission`` is deducted from
    the balance. Equity is recomputed from the new balance and the unchanged
    floating PnL; free margin and margin level follow. All currency cells are
    quantised to cents; used/pending margin keep 8 dp.

    Raises ``SnapshotCalculationError`` when the transfer is impossible: margin
    or commission negative, or margin exceeding the pending margin.
    """
    snapshot = _require_snapshot(snapshot)
    margin = _require_non_negative_decimal(margin, "margin")
    commission = _require_non_negative_decimal(commission, "commission")
    if margin > snapshot.pending_margin:
        raise SnapshotCalculationError(
            "margin exceeds the pending margin available for this order"
        )

    new_pending = snapshot.pending_margin - margin
    new_used = snapshot.used_margin + margin
    new_balance = quantize_money(snapshot.balance - commission)
    new_equity = compute_equity(new_balance, snapshot.floating_pnl)
    new_free = quantize_money(new_balance + snapshot.floating_pnl - new_used - new_pending)
    new_margin_level = compute_margin_level(new_equity, new_used)

    return AccountSnapshot(
        balance=new_balance,
        equity=new_equity,
        floating_pnl=snapshot.floating_pnl,
        used_margin=new_used,
        free_margin=new_free,
        pending_margin=new_pending,
        margin_level=new_margin_level,
    )


def apply_pending_reject(
    snapshot: AccountSnapshot, *, margin: Decimal
) -> AccountSnapshot:
    """The snapshot after a pending order is rejected/cancelled.

    The reserved ``margin`` is released from ``pending_margin``; balance, used
    margin, equity and margin level are unchanged. Free margin is recomputed.

    Raises ``SnapshotCalculationError`` when margin is negative or exceeds the
    pending margin.
    """
    snapshot = _require_snapshot(snapshot)
    margin = _require_non_negative_decimal(margin, "margin")
    if margin > snapshot.pending_margin:
        raise SnapshotCalculationError(
            "margin exceeds the pending margin available for this order"
        )

    new_pending = snapshot.pending_margin - margin
    new_free = quantize_money(
        snapshot.balance + snapshot.floating_pnl - snapshot.used_margin - new_pending
    )

    return AccountSnapshot(
        balance=snapshot.balance,
        equity=snapshot.equity,
        floating_pnl=snapshot.floating_pnl,
        used_margin=snapshot.used_margin,
        free_margin=new_free,
        pending_margin=new_pending,
        margin_level=snapshot.margin_level,
    )
