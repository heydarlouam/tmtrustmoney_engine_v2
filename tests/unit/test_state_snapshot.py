"""Tests for the immutable ``StateSnapshot`` bundle (Phase 5.5)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    Account,
    AccountSnapshot,
    Instrument,
    InstrumentKind,
    LiquidationStatus,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from tmtrustmoney_engine.state.snapshot import StateSnapshot

ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
ACCOUNT_ID_2 = UUID("33333333-3333-4333-8333-333333333333")
USER_ID = UUID("44444444-4444-4444-8444-444444444444")
ORDER_ID = UUID("55555555-5555-4555-8555-555555555555")
ORDER_ID_2 = UUID("66666666-6666-4666-8666-666666666666")


def _instrument(symbol: str = "XAUUSD") -> Instrument:
    return Instrument(
        symbol=symbol,
        display_name="Gold",
        kind=InstrumentKind.METAL,
        min_size=Decimal("0.01"),
        max_size=Decimal("100"),
        step_size=Decimal("0.01"),
        price_precision=2,
        contract_size=Decimal("100"),
        enabled=True,
    )


def _account(account_id: UUID = ACCOUNT_ID) -> Account:
    return Account(
        account_id=account_id,
        user_id=USER_ID,
        snapshot=AccountSnapshot(
            balance=Decimal("1000"),
            equity=Decimal("1000"),
            floating_pnl=Decimal("0"),
            used_margin=Decimal("100"),
            free_margin=Decimal("900"),
            pending_margin=Decimal("0"),
            margin_level=Decimal("1000"),
        ),
        leverage=100,
        liquidation_status=LiquidationStatus.ACTIVE,
        is_active=True,
    )


def _order(account_id: UUID = ACCOUNT_ID, order_id: UUID = ORDER_ID) -> Order:
    return Order(
        id=order_id,
        account_id=account_id,
        user_id=USER_ID,
        symbol="XAUUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        size=Decimal("1"),
        status=OrderStatus.OPEN,
        leverage=100,
        margin=Decimal("100"),
        commission=Decimal("0.50"),
        pnl=Decimal("0"),
        version=1,
        entry_price=Decimal("1800"),
        filled_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )


def test_snapshot_accepts_valid_bundle() -> None:
    snapshot = StateSnapshot(
        instruments=(_instrument(), _instrument("BTCUSD")),
        accounts=(_account(), _account(ACCOUNT_ID_2)),
        orders=(_order(), _order(ACCOUNT_ID_2, ORDER_ID_2)),
    )
    assert len(snapshot.instruments) == 2
    assert len(snapshot.accounts) == 2
    assert len(snapshot.orders) == 2


def test_snapshot_is_frozen() -> None:
    snapshot = StateSnapshot()
    with pytest.raises(AttributeError):
        snapshot.instruments = (_instrument(),)  # type: ignore[misc]


def test_snapshot_rejects_non_domain_members() -> None:
    with pytest.raises(TypeError):
        StateSnapshot(instruments=("not-an-instrument",))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        StateSnapshot(accounts=("not-an-account",))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        StateSnapshot(orders=("not-an-order",))  # type: ignore[arg-type]


def test_snapshot_rejects_duplicate_instrument_symbol() -> None:
    with pytest.raises(ValueError) as excinfo:
        StateSnapshot(instruments=(_instrument(), _instrument()))
    assert "duplicate instrument symbol" in str(excinfo.value)


def test_snapshot_rejects_duplicate_account_id() -> None:
    with pytest.raises(ValueError) as excinfo:
        StateSnapshot(accounts=(_account(), _account()))
    assert "duplicate account id" in str(excinfo.value)


def test_snapshot_rejects_duplicate_order_id() -> None:
    with pytest.raises(ValueError) as excinfo:
        StateSnapshot(accounts=(_account(),), orders=(_order(), _order()))
    assert "duplicate order id" in str(excinfo.value)


def test_snapshot_rejects_order_with_unknown_account() -> None:
    with pytest.raises(ValueError) as excinfo:
        StateSnapshot(accounts=(_account(),), orders=(_order(ACCOUNT_ID_2),))
    assert "unknown account" in str(excinfo.value)
def test_snapshot_normalizes_list_inputs_to_tuples() -> None:
    snapshot = StateSnapshot(
        instruments=[_instrument()],  # type: ignore[arg-type]
        accounts=[_account()],  # type: ignore[arg-type]
        orders=[_order()],  # type: ignore[arg-type]
    )
    assert isinstance(snapshot.instruments, tuple)
    assert isinstance(snapshot.accounts, tuple)
    assert isinstance(snapshot.orders, tuple)


def test_snapshot_isolation_from_mutating_the_original_list() -> None:
    instruments = [_instrument()]
    accounts = [_account()]
    orders = [_order()]
    snapshot = StateSnapshot(
        instruments=instruments, accounts=accounts, orders=orders  # type: ignore[arg-type]
    )

    instruments.append(_instrument("BTCUSD"))
    accounts.append(_account(ACCOUNT_ID_2))
    orders.append(_order(ACCOUNT_ID_2, ORDER_ID_2))

    assert len(snapshot.instruments) == 1
    assert len(snapshot.accounts) == 1
    assert len(snapshot.orders) == 1


def test_snapshot_contained_collections_reject_mutation() -> None:
    snapshot = StateSnapshot()
    with pytest.raises(AttributeError):
        snapshot.instruments.append(_instrument())  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        snapshot.accounts.append(_account())  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        snapshot.orders.append(_order())  # type: ignore[attr-defined]

