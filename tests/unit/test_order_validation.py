"""Unit tests for the Phase 5.3 order validation module.

Covers the confirmed structural rules: instrument existence/enabled, symbol
consistency, size min/max/step alignment (Decimal-exact), SL/TP directional
relationships, market-quote availability/freshness with the existing
``MarketState`` semantics, and the confirmed Bid/Ask execution-side mapping.
No execution, fills, margin, commission or PnL logic is exercised.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    SUPPORTED_SYMBOLS,
    CloseReason,
    Instrument,
    InstrumentKind,
    MarketQuote,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from tmtrustmoney_engine.orders.validation import (
    OrderValidationError,
    OrderValidationReason,
    QuoteSide,
    execution_quote_side,
    is_step_multiple,
    validate_order,
)
from tmtrustmoney_engine.state.market_state import MarketState

ORDER_ID = UUID("11111111-1111-4111-8111-111111111111")
ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")

T0 = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
STALENESS = 5.0


def make_quote(
    symbol: str = "XAUUSD",
    *,
    received_at: datetime = T0,
    bid: str = "3644.107",
    ask: str = "3644.247",
    mid: str = "3644.177",
) -> MarketQuote:
    return MarketQuote(
        symbol=symbol,
        bid=Decimal(bid),
        ask=Decimal(ask),
        mid=Decimal(mid),
        timestamp=received_at,
        received_at=received_at,
        source="BiQuote",
    )


def make_instrument(**overrides: object) -> Instrument:
    values: dict[str, object] = {
        "symbol": "XAUUSD",
        "display_name": "Gold Spot",
        "kind": InstrumentKind.METAL,
        "min_size": Decimal("0.01"),
        "max_size": Decimal("100"),
        "step_size": Decimal("0.01"),
        "price_precision": 2,
        "contract_size": Decimal("100"),
        "enabled": True,
    }
    values.update(overrides)
    return Instrument(**values)  # type: ignore[arg-type]


def make_order(**overrides: object) -> Order:
    values: dict[str, object] = {
        "id": ORDER_ID,
        "account_id": ACCOUNT_ID,
        "user_id": USER_ID,
        "symbol": "XAUUSD",
        "side": OrderSide.BUY,
        "order_type": OrderType.MARKET,
        "size": Decimal("0.25"),
        "status": OrderStatus.PENDING,
        "leverage": 100,
        "margin": Decimal("2500.00"),
        "commission": Decimal("12.50"),
        "pnl": Decimal("0.00"),
        "version": 1,
        "entry_price": None,
        "pending_price": None,
        "take_profit": None,
        "stop_loss": None,
    }
    values.update(overrides)
    return Order(**values)  # type: ignore[arg-type]


def make_state(*, staleness: float = STALENESS) -> MarketState:
    return MarketState(staleness_seconds=staleness)


def fresh_state(now: datetime = T0) -> MarketState:
    """A MarketState with a fresh XAUUSD quote accepted at ``now``."""
    state = make_state()
    state.accept(make_quote(), local_received_at=now)
    return state


def test_valid_market_order_passes_with_fresh_quote() -> None:
    state = fresh_state(T0)
    validate_order(make_order(), instrument=make_instrument(), quote_state=state, now=T0)


def test_valid_market_sell_order_passes() -> None:
    state = fresh_state(T0)
    order = make_order(side=OrderSide.SELL)
    validate_order(order, instrument=make_instrument(), quote_state=state, now=T0)


def test_valid_limit_order_passes_without_quote_or_now() -> None:
    order = make_order(order_type=OrderType.LIMIT, pending_price=Decimal("3600.00"))
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


def test_valid_stop_order_passes_without_quote_or_now() -> None:
    order = make_order(order_type=OrderType.STOP, pending_price=Decimal("3700.00"))
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


@pytest.mark.parametrize(
    "bad",
    [None, "XAUUSD", {"symbol": "XAUUSD"}, 42, make_instrument()],
)
def test_validate_rejects_non_order_input(bad: object) -> None:
    with pytest.raises(TypeError, match="order"):
        validate_order(bad, instrument=make_instrument(), quote_state=make_state())  # type: ignore[arg-type]


def test_validate_rejects_wrong_instrument_type() -> None:
    with pytest.raises(TypeError, match="instrument"):
        validate_order(
            make_order(),
            instrument="XAUUSD",  # type: ignore[arg-type]
            quote_state=make_state(),
        )


def test_validate_rejects_wrong_quote_state_type() -> None:
    with pytest.raises(TypeError, match="quote_state"):
        validate_order(make_order(), instrument=make_instrument(), quote_state=object())  # type: ignore[arg-type]


def test_unknown_instrument_is_rejected_explicitly() -> None:
    with pytest.raises(OrderValidationError) as exc:
        validate_order(make_order(), instrument=None, quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.UNKNOWN_INSTRUMENT
    assert "XAUUSD" in exc.value.message


def test_disabled_instrument_is_rejected_explicitly() -> None:
    instrument = make_instrument(enabled=False)
    with pytest.raises(OrderValidationError) as exc:
        validate_order(make_order(), instrument=instrument, quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.INSTRUMENT_DISABLED
    assert "disabled" in exc.value.message


def test_symbol_mismatch_between_order_and_instrument() -> None:
    instrument = make_instrument(symbol="XAGUSD", display_name="Silver Spot")
    order = make_order(symbol="XAUUSD")
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SYMBOL_MISMATCH


@pytest.mark.parametrize("size", ["0.01", "0.25", "100"])
def test_size_at_min_and_max_boundaries_passes(size: str) -> None:
    order = make_order(order_type=OrderType.LIMIT, size=Decimal(size))
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


@pytest.mark.parametrize("size", ["0.009", "0.001"])
def test_size_below_min_is_rejected(size: str) -> None:
    order = make_order(size=Decimal(size))
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SIZE_BELOW_MIN


@pytest.mark.parametrize("size", ["100.01", "1000"])
def test_size_above_max_is_rejected(size: str) -> None:
    order = make_order(size=Decimal(size))
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SIZE_ABOVE_MAX


@pytest.mark.parametrize(
    "size",
    ["0.01", "0.02", "0.15", "1.00", "100"],
)
def test_size_exact_step_multiples_pass(size: str) -> None:
    instrument = make_instrument(step_size=Decimal("0.01"))
    order = make_order(order_type=OrderType.LIMIT, size=Decimal(size))
    validate_order(order, instrument=instrument, quote_state=make_state())


@pytest.mark.parametrize(
    "size",
    ["0.015", "0.105"],
)
def test_size_non_multiple_of_step_is_rejected(size: str) -> None:
    instrument = make_instrument(step_size=Decimal("0.01"))
    order = make_order(order_type=OrderType.LIMIT, size=Decimal(size))
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SIZE_NOT_STEP_MULTIPLE


@pytest.mark.parametrize(
    ("size", "step_size", "valid"),
    [
        ("0.0002", "0.0001", True),
        ("0.00015", "0.0001", False),
        ("1.5", "0.5", True),
        ("1.25", "0.5", False),
        ("0.300", "0.100", True),
        ("0.3001", "0.100", False),
    ],
)
def test_step_alignment_decimal_precision_edge_cases(
    size: str, step_size: str, valid: bool
) -> None:
    # A tiny min_size isolates the step-alignment rule for sub-0.01 sizes.
    instrument = make_instrument(
        min_size=Decimal("0.0001"), step_size=Decimal(step_size)
    )
    order = make_order(order_type=OrderType.LIMIT, size=Decimal(size))
    if valid:
        validate_order(order, instrument=instrument, quote_state=make_state())
    else:
        with pytest.raises(OrderValidationError) as exc:
            validate_order(order, instrument=instrument, quote_state=make_state())
        assert exc.value.reason is OrderValidationReason.SIZE_NOT_STEP_MULTIPLE


def test_is_step_multiple_unit() -> None:
    step = Decimal("0.01")
    assert is_step_multiple(Decimal("0.01"), step)
    assert is_step_multiple(Decimal("0.02"), step)
    assert is_step_multiple(Decimal("0.15"), step)
    assert is_step_multiple(Decimal("1.00"), step)
    assert not is_step_multiple(Decimal("0.015"), step)
    assert not is_step_multiple(Decimal("0.105"), step)
    assert not is_step_multiple(Decimal("0.001"), step)


def test_market_order_with_unsupported_symbol_is_rejected() -> None:
    # ``Instrument`` and ``Order`` symbols are unrestricted, but the price feed
    # only covers the seven supported symbols, so a market order on another
    # symbol can never have a quote.
    instrument = make_instrument(symbol="EURUSD", display_name="Euro Dollar")
    order = make_order(symbol="EURUSD")
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=make_state(), now=T0)
    assert exc.value.reason is OrderValidationReason.UNSUPPORTED_SYMBOL


def test_market_order_with_missing_quote_is_rejected() -> None:
    order = make_order()
    instrument = make_instrument()
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=make_state(), now=T0)
    assert exc.value.reason is OrderValidationReason.QUOTE_MISSING


def test_market_order_with_stale_quote_is_rejected() -> None:
    state = make_state()
    state.accept(make_quote(), local_received_at=T0)
    stale_now = T0 + timedelta(seconds=STALENESS + 1)
    order = make_order()
    instrument = make_instrument()
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=state, now=stale_now)
    assert exc.value.reason is OrderValidationReason.QUOTE_STALE


def test_market_order_fresh_quote_boundary_is_inclusive() -> None:
    state = fresh_state(T0)
    exactly_at_threshold = T0 + timedelta(seconds=STALENESS)
    order = make_order()
    instrument = make_instrument()
    validate_order(order, instrument=instrument, quote_state=state, now=exactly_at_threshold)
    just_past = exactly_at_threshold + timedelta(microseconds=1)
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=instrument, quote_state=state, now=just_past)
    assert exc.value.reason is OrderValidationReason.QUOTE_STALE


def test_market_order_requires_now_to_assess_freshness() -> None:
    state = fresh_state(T0)
    with pytest.raises(TypeError, match="now"):
        validate_order(make_order(), instrument=make_instrument(), quote_state=state)


def test_market_order_accepts_offset_aware_now_normalised_to_utc() -> None:
    state = fresh_state(T0)
    offset_now = datetime(2026, 12, 3, 2, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    validate_order(make_order(), instrument=make_instrument(), quote_state=state, now=offset_now)


@pytest.mark.parametrize("bad", [datetime(2026, 12, 3, 0, 0, 0), "2026-12-03T00:00:00Z", 0])
def test_validate_rejects_naive_or_non_datetime_now(bad: object) -> None:
    with pytest.raises(TypeError, match="now"):
        validate_order(
            make_order(),
            instrument=make_instrument(),
            quote_state=fresh_state(T0),
            now=bad,  # type: ignore[arg-type]
        )


def test_supported_symbols_expose_the_seven_catalog() -> None:
    assert make_state().supported_symbols == SUPPORTED_SYMBOLS


def test_buy_order_with_valid_sl_tp_directions_passes() -> None:
    order = make_order(
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        take_profit=Decimal("66000.00"),
        stop_loss=Decimal("64000.00"),
    )
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


def test_sell_order_with_valid_sl_tp_directions_passes() -> None:
    order = make_order(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        take_profit=Decimal("64000.00"),
        stop_loss=Decimal("66000.00"),
    )
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


@pytest.mark.parametrize("stop_loss", ["65000.00", "66000.00"])
def test_buy_order_rejects_stop_loss_at_or_above_entry(stop_loss: str) -> None:
    order = make_order(
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        stop_loss=Decimal(stop_loss),
    )
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SL_TP_DIRECTION_BUY


@pytest.mark.parametrize("take_profit", ["65000.00", "64000.00"])
def test_buy_order_rejects_take_profit_at_or_below_entry(take_profit: str) -> None:
    order = make_order(
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        take_profit=Decimal(take_profit),
    )
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SL_TP_DIRECTION_BUY


@pytest.mark.parametrize("stop_loss", ["65000.00", "64000.00"])
def test_sell_order_rejects_stop_loss_at_or_below_entry(stop_loss: str) -> None:
    order = make_order(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        stop_loss=Decimal(stop_loss),
    )
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SL_TP_DIRECTION_SELL


@pytest.mark.parametrize("take_profit", ["65000.00", "66000.00"])
def test_sell_order_rejects_take_profit_at_or_above_entry(take_profit: str) -> None:
    order = make_order(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        entry_price=Decimal("65000.00"),
        take_profit=Decimal(take_profit),
    )
    with pytest.raises(OrderValidationError) as exc:
        validate_order(order, instrument=make_instrument(), quote_state=make_state())
    assert exc.value.reason is OrderValidationReason.SL_TP_DIRECTION_SELL


def test_sl_tp_skipped_without_entry_price() -> None:
    # Without a reliable reference price the directional relationship cannot be
    # evaluated; no minimum-distance rule exists, so this is accepted.
    order = make_order(
        order_type=OrderType.LIMIT,
        take_profit=Decimal("66000.00"),
        stop_loss=Decimal("64000.00"),
    )
    validate_order(order, instrument=make_instrument(), quote_state=make_state())


def test_execution_quote_side_mapping() -> None:
    assert execution_quote_side(OrderSide.BUY, closing=False) is QuoteSide.ASK
    assert execution_quote_side(OrderSide.SELL, closing=False) is QuoteSide.BID
    assert execution_quote_side(OrderSide.BUY, closing=True) is QuoteSide.BID
    assert execution_quote_side(OrderSide.SELL, closing=True) is QuoteSide.ASK


def test_execution_quote_side_rejects_wrong_side_type() -> None:
    with pytest.raises(TypeError, match="position_side"):
        execution_quote_side("buy", closing=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "close_overrides",
    [
        {},
        {"close_reason": CloseReason.TAKE_PROFIT},
        {"exit_price": Decimal("65000.00")},
        {"closed_at": T0},
    ],
)
def test_validate_does_not_infer_close_intent_from_persisted_fields(
    close_overrides: dict[str, object],
) -> None:
    # Persisted close signals are not an authoritative open/close indicator
    # (Q-007/Q-005): the validator must not use them to classify an order as
    # closing or to choose a quote side. Validation outcome is identical
    # whether or not these fields are present.
    state = fresh_state(T0)
    validate_order(
        make_order(**close_overrides),
        instrument=make_instrument(),
        quote_state=state,
        now=T0,
    )


def test_validate_does_not_mutate_inputs() -> None:
    order = make_order()
    instrument = make_instrument()
    state = fresh_state(T0)
    quote = state.fresh_quote("XAUUSD", T0)
    assert quote is not None

    order_before = dataclasses.asdict(order)
    instrument_before = dataclasses.asdict(instrument)
    quote_before = dataclasses.asdict(quote)

    validate_order(order, instrument=instrument, quote_state=state, now=T0)

    assert dataclasses.asdict(order) == order_before
    assert dataclasses.asdict(instrument) == instrument_before
    assert dataclasses.asdict(quote) == quote_before
    assert state.fresh_quote("XAUUSD", T0) is quote


def test_market_order_with_pending_price_is_not_rejected() -> None:
    # No per-type required/forbidden price-field rule is confirmed (Q-009,
    # D-026): a market order carrying a pending price is not rejected by this
    # phase. This documents the unresolved rule rather than inventing one.
    order = make_order(pending_price=Decimal("3600.00"))
    state = fresh_state(T0)
    validate_order(order, instrument=make_instrument(), quote_state=state, now=T0)


def test_limit_order_without_pending_price_is_not_rejected() -> None:
    # ``pending_price`` required for limit/stop orders is explicitly unconfirmed
    # (Q-009); this phase therefore does not enforce it.
    order = make_order(order_type=OrderType.LIMIT)
    validate_order(order, instrument=make_instrument(), quote_state=make_state())



