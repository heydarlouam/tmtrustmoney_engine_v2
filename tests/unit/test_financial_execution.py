"""Unit tests for the Phase 5.4A pure execution-calculation module.

Covers: the 8-dp half-up rounding policy (PostgreSQL ``numeric`` semantics),
commission/margin formulas (leverage from the account, never hardcoded), the
four pending trigger conditions with inclusive Bid/Ask boundaries (buy
limit/stop against the ask, sell limit/stop against the bid), execution-price
selection (cross for pending, confirmed Bid/Ask for market), equity and margin
level formulas, and the pending-margin transfers on fill/reject.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from tmtrustmoney_engine.domain.models import AccountSnapshot, MarketQuote, OrderSide, OrderType
from tmtrustmoney_engine.financial.execution import (
    PendingOrderNotTriggeredError,
    PendingTrigger,
    PendingTriggerKind,
    SnapshotCalculationError,
    apply_pending_fill,
    apply_pending_reject,
    commission_for,
    compute_equity,
    compute_margin_level,
    execution_price,
    margin_for,
    pending_trigger_kind,
    quantize,
)

_UTC_TS = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


def _quote(*, bid: Decimal, ask: Decimal, mid: Decimal) -> MarketQuote:
    return MarketQuote(
        symbol="XAUUSD",
        bid=bid,
        ask=ask,
        mid=mid,
        timestamp=_UTC_TS,
        received_at=_UTC_TS,
        source="test",
    )


def _snapshot(**overrides: Decimal | None) -> AccountSnapshot:
    values: dict[str, Decimal | None] = {
        "balance": Decimal("10000.00"),
        "equity": Decimal("10000.00"),
        "floating_pnl": Decimal("0.00"),
        "used_margin": Decimal("2000.00"),
        "free_margin": Decimal("7750.00"),
        "pending_margin": Decimal("250.00"),
        "margin_level": Decimal("500.00"),
    }
    values.update(overrides)
    return AccountSnapshot(
        balance=values["balance"],  # type: ignore[arg-type]
        equity=values["equity"],  # type: ignore[arg-type]
        floating_pnl=values["floating_pnl"],  # type: ignore[arg-type]
        used_margin=values["used_margin"],  # type: ignore[arg-type]
        free_margin=values["free_margin"],  # type: ignore[arg-type]
        pending_margin=values["pending_margin"],  # type: ignore[arg-type]
        margin_level=values["margin_level"],
    )


# --------------------------------------------------------------------------- #
# Rounding policy (8 dp, half-up, PostgreSQL numeric semantics)
# --------------------------------------------------------------------------- #


def test_quantize_rounds_half_up_at_two_decimals() -> None:
    assert quantize(Decimal("1.005"), Decimal("0.01")) == Decimal("1.01")
    assert quantize(Decimal("-1.005"), Decimal("0.01")) == Decimal("-1.01")
    assert quantize(Decimal("1.0049"), Decimal("0.01")) == Decimal("1.00")


def test_quantize_rounds_half_up_at_eight_decimals() -> None:
    assert quantize(Decimal("0.000000005")) == Decimal("0.00000001")
    assert quantize(Decimal("0.000000004")) == Decimal("0.00000000")
    assert quantize(Decimal("0.000000015")) == Decimal("0.00000002")


def test_quantize_rejects_non_decimal() -> None:
    with pytest.raises(TypeError):
        quantize(1.005)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Commission and margin
# --------------------------------------------------------------------------- #


def test_commission_for_uses_the_confirmed_formula() -> None:
    assert commission_for(Decimal("0.10"), Decimal("0.01")) == Decimal("4.00")
    assert commission_for(Decimal("0.015"), Decimal("0.01")) == Decimal("0.60")


def test_commission_for_rounds_to_eight_decimals() -> None:
    assert commission_for(Decimal("0.10"), Decimal("0.03")) == Decimal("1.33333333")


def test_commission_for_rejects_non_positive_or_non_decimal() -> None:
    with pytest.raises(ValueError):
        commission_for(Decimal("0"), Decimal("0.01"))
    with pytest.raises(ValueError):
        commission_for(Decimal("0.10"), Decimal("-0.01"))
    with pytest.raises(TypeError):
        commission_for(0.1, Decimal("0.01"))  # type: ignore[arg-type]


def test_margin_for_uses_account_leverage_not_a_hardcoded_value() -> None:
    # size 10 x contract_size 100 x price 2000 / leverage 300 -> 6666.666666...
    assert margin_for(Decimal("10"), Decimal("100"), Decimal("2000"), 300) == Decimal(
        "6666.66666667"
    )


def test_margin_for_rounds_half_up_at_eight_decimals() -> None:
    assert margin_for(Decimal("1"), Decimal("1"), Decimal("0.000000005"), 1) == Decimal(
        "0.00000001"
    )


def test_margin_for_rejects_invalid_leverage_and_inputs() -> None:
    with pytest.raises(ValueError):
        margin_for(Decimal("1"), Decimal("1"), Decimal("1"), 0)
    with pytest.raises(ValueError):
        margin_for(Decimal("1"), Decimal("1"), Decimal("1"), True)
    with pytest.raises(ValueError):
        margin_for(Decimal("1"), Decimal("1"), Decimal("0"), 100)


# --------------------------------------------------------------------------- #
# Pending trigger conditions
# --------------------------------------------------------------------------- #


def test_pending_trigger_kind_maps_the_four_combinations() -> None:
    assert pending_trigger_kind(OrderType.MARKET, OrderSide.BUY) is None
    assert pending_trigger_kind(OrderType.LIMIT, OrderSide.BUY) is PendingTriggerKind.BUY_LIMIT
    assert pending_trigger_kind(OrderType.LIMIT, OrderSide.SELL) is PendingTriggerKind.SELL_LIMIT
    assert pending_trigger_kind(OrderType.STOP, OrderSide.BUY) is PendingTriggerKind.BUY_STOP
    assert pending_trigger_kind(OrderType.STOP, OrderSide.SELL) is PendingTriggerKind.SELL_STOP


@pytest.mark.parametrize(
    ("kind", "bid", "ask", "pending_price", "expected"),
    [
        # Buy Limit: ask <= pending_price
        (PendingTriggerKind.BUY_LIMIT, Decimal("99.90"), Decimal("99.95"), Decimal("100"), True),
        # boundary: ask == pending_price
        (PendingTriggerKind.BUY_LIMIT, Decimal("99.90"), Decimal("100.00"), Decimal("100"), True),
        (PendingTriggerKind.BUY_LIMIT, Decimal("99.90"), Decimal("100.05"), Decimal("100"), False),
        # Sell Limit: bid >= pending_price
        (PendingTriggerKind.SELL_LIMIT, Decimal("100.05"), Decimal("100.10"), Decimal("100"), True),
        # boundary: bid == pending_price
        (PendingTriggerKind.SELL_LIMIT, Decimal("100.00"), Decimal("100.10"), Decimal("100"), True),
        (PendingTriggerKind.SELL_LIMIT, Decimal("99.95"), Decimal("100.05"), Decimal("100"), False),
        # Buy Stop: ask >= pending_price
        (PendingTriggerKind.BUY_STOP, Decimal("99.90"), Decimal("99.95"), Decimal("100"), False),
        # boundary: ask == pending_price
        (PendingTriggerKind.BUY_STOP, Decimal("100.00"), Decimal("100.00"), Decimal("100"), True),
        (PendingTriggerKind.BUY_STOP, Decimal("100.05"), Decimal("100.10"), Decimal("100"), True),
        # Sell Stop: bid <= pending_price
        (PendingTriggerKind.SELL_STOP, Decimal("100.05"), Decimal("100.10"), Decimal("100"), False),
        # boundary: bid == pending_price
        (PendingTriggerKind.SELL_STOP, Decimal("100.00"), Decimal("100.05"), Decimal("100"), True),
        (PendingTriggerKind.SELL_STOP, Decimal("99.90"), Decimal("99.95"), Decimal("100"), True),
    ],
)
def test_pending_trigger_inclusive_boundaries(
    kind: PendingTriggerKind,
    bid: Decimal,
    ask: Decimal,
    pending_price: Decimal,
    expected: bool,
) -> None:
    assert (
        PendingTrigger(kind).is_triggered(bid=bid, ask=ask, pending_price=pending_price) is expected
    )


def test_pending_trigger_buy_limit_requires_ask_not_mid() -> None:
    # mid (=100.00) is at/below pending_price, but ask is above it -> not triggered.
    trigger = PendingTrigger(PendingTriggerKind.BUY_LIMIT)
    assert not trigger.is_triggered(
        bid=Decimal("99.80"), ask=Decimal("100.20"), pending_price=Decimal("100.00")
    )


def test_pending_trigger_sell_limit_requires_bid_not_mid() -> None:
    # mid (=100.00) is at/above pending_price, but bid is below it -> not triggered.
    trigger = PendingTrigger(PendingTriggerKind.SELL_LIMIT)
    assert not trigger.is_triggered(
        bid=Decimal("99.80"), ask=Decimal("100.20"), pending_price=Decimal("100.00")
    )


def test_pending_trigger_buy_stop_triggers_on_ask_before_mid_crosses() -> None:
    # ask has crossed at/above pending_price while the mid is still below it -> triggered.
    trigger = PendingTrigger(PendingTriggerKind.BUY_STOP)
    assert trigger.is_triggered(
        bid=Decimal("99.90"), ask=Decimal("100.05"), pending_price=Decimal("100.00")
    )


def test_pending_trigger_sell_stop_triggers_on_bid_before_mid_crosses() -> None:
    # bid has crossed at/below pending_price while the mid is still above it -> triggered.
    trigger = PendingTrigger(PendingTriggerKind.SELL_STOP)
    assert trigger.is_triggered(
        bid=Decimal("99.95"), ask=Decimal("100.15"), pending_price=Decimal("100.00")
    )


# --------------------------------------------------------------------------- #
# Execution-price selection
# --------------------------------------------------------------------------- #


def test_execution_price_market_open_buy_fills_at_ask() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    assert execution_price(
        quote,
        position_side=OrderSide.BUY,
        closing=False,
        order_type=OrderType.MARKET,
        pending_price=None,
    ) == Decimal("1999.10")


def test_execution_price_market_open_sell_fills_at_bid() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    assert execution_price(
        quote,
        position_side=OrderSide.SELL,
        closing=False,
        order_type=OrderType.MARKET,
        pending_price=None,
    ) == Decimal("1998.50")


def test_execution_price_market_close_buy_position_fills_at_bid() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    assert execution_price(
        quote,
        position_side=OrderSide.BUY,
        closing=True,
        order_type=OrderType.MARKET,
        pending_price=None,
    ) == Decimal("1998.50")


def test_execution_price_market_close_sell_position_fills_at_ask() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    assert execution_price(
        quote,
        position_side=OrderSide.SELL,
        closing=True,
        order_type=OrderType.MARKET,
        pending_price=None,
    ) == Decimal("1999.10")


def test_execution_price_triggered_pending_fills_at_cross_mid() -> None:
    # buy limit: ask (1999.10) <= pending (2000) triggers; the approved fill is the mid.
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    assert (
        execution_price(
            quote,
            position_side=OrderSide.BUY,
            closing=False,
            order_type=OrderType.LIMIT,
            pending_price=Decimal("2000"),
        )
        == quote.mid
    )


@pytest.mark.parametrize(
    ("position_side", "order_type", "bid", "ask", "mid", "pending_price"),
    [
        # Buy Limit boundary: ask == pending_price
        (
            OrderSide.BUY,
            OrderType.LIMIT,
            Decimal("1998.50"),
            Decimal("2000.00"),
            Decimal("1999.25"),
            Decimal("2000.00"),
        ),
        # Sell Limit boundary: bid == pending_price
        (
            OrderSide.SELL,
            OrderType.LIMIT,
            Decimal("2000.00"),
            Decimal("2000.50"),
            Decimal("2000.25"),
            Decimal("2000.00"),
        ),
        # Buy Stop boundary: ask == pending_price
        (
            OrderSide.BUY,
            OrderType.STOP,
            Decimal("2000.00"),
            Decimal("2000.00"),
            Decimal("2000.00"),
            Decimal("2000.00"),
        ),
        # Sell Stop boundary: bid == pending_price
        (
            OrderSide.SELL,
            OrderType.STOP,
            Decimal("2000.00"),
            Decimal("2000.50"),
            Decimal("2000.25"),
            Decimal("2000.00"),
        ),
    ],
)
def test_execution_price_pending_fills_at_mid_at_trigger_boundary(
    position_side: OrderSide,
    order_type: OrderType,
    bid: Decimal,
    ask: Decimal,
    mid: Decimal,
    pending_price: Decimal,
) -> None:
    quote = _quote(bid=bid, ask=ask, mid=mid)
    assert (
        execution_price(
            quote,
            position_side=position_side,
            closing=False,
            order_type=order_type,
            pending_price=pending_price,
        )
        == quote.mid
    )


def test_execution_price_buy_limit_not_triggered_when_only_mid_crossed() -> None:
    # mid (=100.00) is at/below pending_price but ask (>100.00) never crossed it.
    quote = _quote(bid=Decimal("99.80"), ask=Decimal("100.20"), mid=Decimal("100.00"))
    with pytest.raises(PendingOrderNotTriggeredError) as excinfo:
        execution_price(
            quote,
            position_side=OrderSide.BUY,
            closing=False,
            order_type=OrderType.LIMIT,
            pending_price=Decimal("100.00"),
        )
    assert excinfo.value.kind is PendingTriggerKind.BUY_LIMIT


def test_execution_price_sell_limit_not_triggered_when_only_mid_crossed() -> None:
    # mid (=100.00) is at/above pending_price but bid (<100.00) never crossed it.
    quote = _quote(bid=Decimal("99.80"), ask=Decimal("100.20"), mid=Decimal("100.00"))
    with pytest.raises(PendingOrderNotTriggeredError) as excinfo:
        execution_price(
            quote,
            position_side=OrderSide.SELL,
            closing=False,
            order_type=OrderType.LIMIT,
            pending_price=Decimal("100.00"),
        )
    assert excinfo.value.kind is PendingTriggerKind.SELL_LIMIT


def test_execution_price_buy_stop_fills_when_ask_crossed_but_mid_has_not() -> None:
    # ask crossed >= pending while the mid is still below pending -> triggers, fills at mid.
    quote = _quote(bid=Decimal("99.90"), ask=Decimal("100.05"), mid=Decimal("99.975"))
    assert execution_price(
        quote,
        position_side=OrderSide.BUY,
        closing=False,
        order_type=OrderType.STOP,
        pending_price=Decimal("100.00"),
    ) == Decimal("99.975")


def test_execution_price_sell_stop_fills_when_bid_crossed_but_mid_has_not() -> None:
    # bid crossed <= pending while the mid is still above pending -> triggers, fills at mid.
    quote = _quote(bid=Decimal("99.95"), ask=Decimal("100.15"), mid=Decimal("100.05"))
    assert execution_price(
        quote,
        position_side=OrderSide.SELL,
        closing=False,
        order_type=OrderType.STOP,
        pending_price=Decimal("100.00"),
    ) == Decimal("100.05")


def test_execution_price_untriggered_pending_raises() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    with pytest.raises(PendingOrderNotTriggeredError) as excinfo:
        execution_price(
            quote,
            position_side=OrderSide.BUY,
            closing=False,
            order_type=OrderType.LIMIT,
            pending_price=Decimal("1990"),
        )
    assert excinfo.value.kind is PendingTriggerKind.BUY_LIMIT


def test_execution_price_requires_pending_price_for_pending_orders() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    with pytest.raises(ValueError):
        execution_price(
            quote,
            position_side=OrderSide.BUY,
            closing=False,
            order_type=OrderType.LIMIT,
            pending_price=None,
        )


def test_execution_price_rejects_pending_price_for_market_orders() -> None:
    quote = _quote(bid=Decimal("1998.50"), ask=Decimal("1999.10"), mid=Decimal("1998.80"))
    with pytest.raises(ValueError):
        execution_price(
            quote,
            position_side=OrderSide.BUY,
            closing=False,
            order_type=OrderType.MARKET,
            pending_price=Decimal("2000"),
        )


# --------------------------------------------------------------------------- #
# Equity and margin-level formulas
# --------------------------------------------------------------------------- #


def test_compute_equity_adds_floating_pnl() -> None:
    assert compute_equity(Decimal("10000.00"), Decimal("-499.75")) == Decimal("9500.25")


def test_compute_equity_preserves_eight_decimal_precision() -> None:
    # 10000.123456785 - 0.12345678 = 10000.000000005: half-up keeps sub-cent digits.
    assert compute_equity(Decimal("10000.123456785"), Decimal("-0.12345678")) == Decimal(
        "10000.00000001"
    )


def test_compute_margin_level_is_ratio_times_hundred() -> None:
    assert compute_margin_level(Decimal("9500.25"), Decimal("2000")) == Decimal("475.0125")


def test_compute_margin_level_rounds_to_eight_decimals() -> None:
    assert compute_margin_level(Decimal("1"), Decimal("3")) == Decimal("33.33333333")


def test_compute_margin_level_is_none_when_no_used_margin() -> None:
    assert compute_margin_level(Decimal("9500.25"), Decimal("0")) is None


def test_compute_margin_level_rejects_negative_used_margin() -> None:
    with pytest.raises(ValueError):
        compute_margin_level(Decimal("9500.25"), Decimal("-1"))


# --------------------------------------------------------------------------- #
# Pending-margin transfers on fill / reject
# --------------------------------------------------------------------------- #


def test_apply_pending_fill_moves_reserved_margin_and_deducts_commission() -> None:
    snapshot = _snapshot()
    filled = apply_pending_fill(snapshot, margin=Decimal("250.00"), commission=Decimal("4.00"))

    assert filled.balance == Decimal("9996.00")
    assert filled.floating_pnl == Decimal("0.00")
    assert filled.used_margin == Decimal("2250.00")
    assert filled.pending_margin == Decimal("0.00")
    assert filled.equity == Decimal("9996.00")
    assert filled.free_margin == Decimal("7746.00")
    assert filled.margin_level == Decimal("444.26666667")


def test_apply_pending_fill_preserves_sub_cent_precision() -> None:
    snapshot = _snapshot(
        balance=Decimal("10000.12345678"),
        equity=Decimal("10000.12345679"),
        floating_pnl=Decimal("0.00000001"),
        used_margin=Decimal("2000.00"),
        free_margin=Decimal("7750.12345676"),
        pending_margin=Decimal("250.00000003"),
        margin_level=Decimal("500.00617284"),
    )
    filled = apply_pending_fill(
        snapshot, margin=Decimal("250.00000003"), commission=Decimal("4.00000001")
    )

    assert filled.balance == Decimal("9996.12345677")
    assert filled.used_margin == Decimal("2250.00000003")
    assert filled.pending_margin == Decimal("0.00000000")
    assert filled.equity == Decimal("9996.12345678")
    assert filled.free_margin == Decimal("7746.12345675")
    assert filled.margin_level == Decimal("444.27215363")
    # The produced snapshot satisfies the exact account formulas.
    assert filled.equity == filled.balance + filled.floating_pnl
    assert filled.free_margin == filled.equity - filled.used_margin - filled.pending_margin


def test_apply_pending_fill_rejects_margin_over_pending() -> None:
    with pytest.raises(SnapshotCalculationError) as excinfo:
        apply_pending_fill(_snapshot(), margin=Decimal("250.01"), commission=Decimal("4.00"))
    assert "pending margin" in str(excinfo.value).lower()


def test_apply_pending_fill_rejects_negative_margin() -> None:
    with pytest.raises(ValueError):
        apply_pending_fill(_snapshot(), margin=Decimal("-1"), commission=Decimal("0"))


def test_apply_pending_reject_releases_reserved_margin() -> None:
    snapshot = _snapshot()
    rejected = apply_pending_reject(snapshot, margin=Decimal("250.00"))

    assert rejected.balance == Decimal("10000.00")
    assert rejected.floating_pnl == Decimal("0.00")
    assert rejected.used_margin == Decimal("2000.00")
    assert rejected.pending_margin == Decimal("0.00")
    assert rejected.free_margin == Decimal("8000.00")
    assert rejected.equity == Decimal("10000.00")
    assert rejected.margin_level == Decimal("500.00")


def test_apply_pending_reject_preserves_sub_cent_precision() -> None:
    snapshot = _snapshot(
        balance=Decimal("10000.12345678"),
        equity=Decimal("10000.12345679"),
        floating_pnl=Decimal("0.00000001"),
        used_margin=Decimal("2000.00"),
        free_margin=Decimal("7750.12345676"),
        pending_margin=Decimal("250.00000003"),
        margin_level=Decimal("500.00617284"),
    )
    rejected = apply_pending_reject(snapshot, margin=Decimal("250.00000003"))

    assert rejected.balance == Decimal("10000.12345678")
    assert rejected.pending_margin == Decimal("0.00000000")
    assert rejected.free_margin == Decimal("8000.12345679")
    assert rejected.equity == Decimal("10000.12345679")
    assert rejected.margin_level == Decimal("500.00617284")
    assert rejected.free_margin == rejected.equity - rejected.used_margin - rejected.pending_margin


def test_apply_pending_reject_rejects_margin_over_pending() -> None:
    with pytest.raises(SnapshotCalculationError) as excinfo:
        apply_pending_reject(_snapshot(), margin=Decimal("300.00"))
    assert "pending margin" in str(excinfo.value).lower()


def test_apply_pending_reject_rejects_negative_margin() -> None:
    with pytest.raises(ValueError):
        apply_pending_reject(_snapshot(), margin=Decimal("-1"))
