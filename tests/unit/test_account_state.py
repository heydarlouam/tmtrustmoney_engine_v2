"""Unit tests for the in-memory ``AccountState`` (Phase 5.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    Account,
    AccountSnapshot,
    LiquidationStatus,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from tmtrustmoney_engine.state.account_state import AccountState
from tmtrustmoney_engine.state.snapshot import StateSnapshot

ACCOUNT_ID_A = UUID("11111111-1111-4111-8111-111111111111")
ACCOUNT_ID_B = UUID("22222222-2222-4222-8222-222222222222")
USER_ID_A = UUID("33333333-3333-4333-8333-333333333333")
USER_ID_B = UUID("44444444-4444-4444-8444-444444444444")
ORDER_ID_1 = UUID("55555555-5555-4555-8555-555555555555")
ORDER_ID_2 = UUID("66666666-6666-4666-8666-666666666666")
ORDER_ID_3 = UUID("77777777-7777-4777-8777-777777777777")
T0 = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)


def _snapshot(**overrides: object) -> AccountSnapshot:
    values: dict[str, object] = {
        "balance": Decimal("10000.00"),
        "equity": Decimal("9500.25"),
        "floating_pnl": Decimal("-499.75"),
        "used_margin": Decimal("1500.00"),
        "free_margin": Decimal("8000.25"),
        "pending_margin": Decimal("250.00"),
        "margin_level": Decimal("633.35"),
    }
    values.update(overrides)
    return AccountSnapshot(**values)  # type: ignore[arg-type]


def _account(*, account_id: UUID = ACCOUNT_ID_A, **overrides: object) -> Account:
    values: dict[str, object] = {
        "account_id": account_id,
        "user_id": USER_ID_A,
        "snapshot": _snapshot(),
        "leverage": 100,
        "liquidation_status": LiquidationStatus.ACTIVE,
        "is_active": True,
        "liquidated_at": None,
        "liquidation_id": None,
    }
    values.update(overrides)
    return Account(**values)  # type: ignore[arg-type]


def _order(
    *,
    order_id: UUID = ORDER_ID_1,
    account_id: UUID = ACCOUNT_ID_A,
    **overrides: object,
) -> Order:
    values: dict[str, object] = {
        "id": order_id,
        "account_id": account_id,
        "user_id": USER_ID_A,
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
    }
    values.update(overrides)
    return Order(**values)  # type: ignore[arg-type]


def test_empty_state_has_no_accounts_or_orders() -> None:
    state = AccountState()
    assert state.account_ids() == ()
    assert state.accounts() == ()
    assert state.account(ACCOUNT_ID_A) is None
    assert state.snapshot(ACCOUNT_ID_A) is None
    assert state.orders(ACCOUNT_ID_A) == ()
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is None
    assert state.orders(ACCOUNT_ID_B) == ()


def test_upsert_and_retrieve_account() -> None:
    state = AccountState()
    account = _account()
    state.upsert_account(account)
    assert state.account_ids() == (ACCOUNT_ID_A,)
    assert state.accounts() == (account,)
    assert state.account(ACCOUNT_ID_A) is account
    assert state.snapshot(ACCOUNT_ID_A) is account.snapshot
    assert state.account(ACCOUNT_ID_B) is None
    assert state.snapshot(ACCOUNT_ID_B) is None


def test_replace_account_record_updates_snapshot_and_keeps_orders() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    updated = _account(snapshot=_snapshot(balance=Decimal("20000.00")))
    state.upsert_account(updated)
    assert state.account(ACCOUNT_ID_A) is updated
    stored_snapshot = state.snapshot(ACCOUNT_ID_A)
    assert stored_snapshot is not None
    assert stored_snapshot.balance == Decimal("20000.00")
    # The account's existing orders survive an account-record replacement.
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_add_one_order_to_an_account() -> None:
    state = AccountState()
    state.upsert_account(_account())
    order = _order()
    state.upsert_order(order)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is order
    assert state.orders(ACCOUNT_ID_A) == (order,)


def test_multiple_orders_belong_to_one_account_in_insertion_order() -> None:
    state = AccountState()
    state.upsert_account(_account())
    first = _order(order_id=ORDER_ID_1)
    second = _order(order_id=ORDER_ID_2)
    third = _order(order_id=ORDER_ID_3)
    state.upsert_order(first)
    state.upsert_order(third)
    state.upsert_order(second)
    assert state.orders(ACCOUNT_ID_A) == (first, third, second)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_2) is second


def test_multiple_accounts_hold_separate_orders() -> None:
    state = AccountState()
    account_a = _account(account_id=ACCOUNT_ID_A, user_id=USER_ID_A)
    account_b = _account(account_id=ACCOUNT_ID_B, user_id=USER_ID_B)
    state.upsert_account(account_a)
    state.upsert_account(account_b)
    order_a = _order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A)
    order_b = _order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B)
    state.upsert_order(order_a)
    state.upsert_order(order_b)
    assert state.account_ids() == (ACCOUNT_ID_A, ACCOUNT_ID_B)
    assert state.orders(ACCOUNT_ID_A) == (order_a,)
    assert state.orders(ACCOUNT_ID_B) == (order_b,)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_2) is None
    assert state.order(ACCOUNT_ID_B, ORDER_ID_1) is None


def test_same_order_id_same_account_is_last_call_wins() -> None:
    state = AccountState()
    state.upsert_account(_account())
    first = _order(order_id=ORDER_ID_1, version=1, status=OrderStatus.PENDING)
    second = _order(order_id=ORDER_ID_1, version=2, status=OrderStatus.OPEN)
    state.upsert_order(first)
    state.upsert_order(second)
    # The later call replaces the earlier one wholesale, preserving the supplied
    # version and status.
    assert state.orders(ACCOUNT_ID_A) == (second,)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is second
    stored = state.order(ACCOUNT_ID_A, ORDER_ID_1)
    assert stored is not None
    assert stored.version == 2


def test_same_order_id_under_another_account_is_rejected() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A))
    with pytest.raises(ValueError, match="already belongs to account"):
        state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_B))
    # Neither account is affected by the rejected insertion.
    assert state.orders(ACCOUNT_ID_A) == (_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A),)
    assert state.orders(ACCOUNT_ID_B) == ()


def test_upsert_order_for_unknown_account_is_rejected() -> None:
    state = AccountState()
    with pytest.raises(ValueError, match="unknown account"):
        state.upsert_order(_order())


def test_removing_an_order_removes_only_that_order() -> None:
    state = AccountState()
    state.upsert_account(_account())
    first = _order(order_id=ORDER_ID_1)
    second = _order(order_id=ORDER_ID_2)
    state.upsert_order(first)
    state.upsert_order(second)
    state.remove_order(ACCOUNT_ID_A, ORDER_ID_1)
    assert state.orders(ACCOUNT_ID_A) == (second,)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is None
    assert state.order(ACCOUNT_ID_A, ORDER_ID_2) is second


def test_removing_an_unknown_order_is_a_noop() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    state.remove_order(ACCOUNT_ID_A, ORDER_ID_2)
    assert state.orders(ACCOUNT_ID_A) == (_order(),)
    # Removing from an unknown account is also a no-op.
    state.remove_order(ACCOUNT_ID_B, ORDER_ID_1)
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_remove_order_never_removes_another_accounts_order() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A))
    state.upsert_order(_order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B))
    # Same order id addressed to the wrong account does not remove anything.
    state.remove_order(ACCOUNT_ID_B, ORDER_ID_1)
    assert state.orders(ACCOUNT_ID_A) == (_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A),)
    assert state.orders(ACCOUNT_ID_B) == (_order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B),)


def test_replace_account_state_replaces_account_and_entire_order_collection() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A))
    state.upsert_order(_order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_A))
    state.upsert_order(_order(order_id=ORDER_ID_3, account_id=ACCOUNT_ID_B))

    replacement = _account(account_id=ACCOUNT_ID_A, snapshot=_snapshot(balance=Decimal("5000.00")))
    state.replace_account_state(replacement, [_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A)])

    # Account record replaced; only the listed order remains on account A.
    assert state.account(ACCOUNT_ID_A) is replacement
    assert state.orders(ACCOUNT_ID_A) == (_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A),)
    # Account B is untouched.
    assert state.orders(ACCOUNT_ID_B) == (_order(order_id=ORDER_ID_3, account_id=ACCOUNT_ID_B),)


def test_replace_account_state_adds_a_new_account() -> None:
    state = AccountState()
    state.replace_account_state(_account(account_id=ACCOUNT_ID_A), [_order()])
    assert state.account_ids() == (ACCOUNT_ID_A,)
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_replace_account_state_rejects_invalid_order_atomically() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    with pytest.raises(TypeError, match="orders\\[0\\]"):
        state.replace_account_state(_account(), [{"not": "an order"}])  # type: ignore[list-item]
    # Previous account and order state is unchanged.
    assert state.account(ACCOUNT_ID_A) == _account()
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_replace_account_state_rejects_duplicate_order_ids_atomically() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order(order_id=ORDER_ID_1))
    with pytest.raises(ValueError, match="duplicate order id"):
        state.replace_account_state(
            _account(),
            [_order(order_id=ORDER_ID_1), _order(order_id=ORDER_ID_1, version=2)],
        )
    assert state.account(ACCOUNT_ID_A) == _account()
    assert state.orders(ACCOUNT_ID_A) == (_order(order_id=ORDER_ID_1),)


def test_replace_account_state_rejects_order_of_another_account_atomically() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A))
    state.upsert_order(_order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B))
    with pytest.raises(ValueError, match="belongs to account"):
        state.replace_account_state(
            _account(account_id=ACCOUNT_ID_A),
            [
                _order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A),
                _order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B),
            ],
        )
    assert state.orders(ACCOUNT_ID_A) == (_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A),)
    assert state.orders(ACCOUNT_ID_B) == (_order(order_id=ORDER_ID_2, account_id=ACCOUNT_ID_B),)


def test_replace_account_state_rejects_order_id_owned_by_another_account_atomically() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_B))
    # The incoming order is addressed to account A but its id is already owned
    # by account B: rejected before any state changes.
    with pytest.raises(ValueError, match="already belongs to account"):
        state.replace_account_state(
            _account(account_id=ACCOUNT_ID_A),
            [_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_A)],
        )
    # Account A keeps its previous (empty) order state; account B is untouched.
    assert state.account(ACCOUNT_ID_A) == _account(account_id=ACCOUNT_ID_A)
    assert state.orders(ACCOUNT_ID_A) == ()
    assert state.orders(ACCOUNT_ID_B) == (_order(order_id=ORDER_ID_1, account_id=ACCOUNT_ID_B),)


def test_replace_account_state_rejects_order_for_a_different_account_atomically() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    with pytest.raises(ValueError, match="belongs to account"):
        state.replace_account_state(_account(), [_order(account_id=ACCOUNT_ID_B)])
    assert state.account(ACCOUNT_ID_A) == _account()
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_statuses_are_stored_without_transitions_or_pruning() -> None:
    state = AccountState()
    state.upsert_account(_account())
    statuses = (
        OrderStatus.OPEN,
        OrderStatus.PENDING,
        OrderStatus.REJECTED,
        OrderStatus.CANCELLED,
        OrderStatus.CLOSED,
    )
    for index, status in enumerate(statuses):
        state.upsert_order(
            _order(order_id=UUID(f"{index + 1:08d}-0000-4000-8000-000000000000"), status=status)
        )
    stored = state.orders(ACCOUNT_ID_A)
    assert len(stored) == len(statuses)
    # Every status is preserved; none is pruned or transitioned automatically.
    assert {order.status for order in stored} == set(statuses)
    assert stored[0].status is OrderStatus.OPEN
    assert stored[4].status is OrderStatus.CLOSED


def test_returned_collections_are_tuples_and_detached() -> None:
    state = AccountState()
    state.upsert_account(_account(account_id=ACCOUNT_ID_A))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(account_id=ACCOUNT_ID_A))
    assert isinstance(state.account_ids(), tuple)
    assert isinstance(state.accounts(), tuple)
    assert isinstance(state.orders(ACCOUNT_ID_A), tuple)
    assert isinstance(state.orders(ACCOUNT_ID_B), tuple)
    # Tuples have no mutating members; internal dicts are never exposed.
    assert not hasattr(state.account_ids(), "append")
    assert not hasattr(state.orders(ACCOUNT_ID_A), "append")
    # A replaced account's orders reflect the new collection exactly.
    state.replace_account_state(_account(account_id=ACCOUNT_ID_A), [])
    assert state.orders(ACCOUNT_ID_A) == ()


@pytest.mark.parametrize("bad", [None, "not-an-account", {"account_id": 1}])
def test_upsert_account_rejects_non_account(bad: object) -> None:
    state = AccountState()
    with pytest.raises(TypeError, match="account"):
        state.upsert_account(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, "not-an-order", {"id": 1}])
def test_upsert_order_rejects_non_order(bad: object) -> None:
    state = AccountState()
    state.upsert_account(_account())
    with pytest.raises(TypeError, match="order"):
        state.upsert_order(bad)  # type: ignore[arg-type]


def test_replace_account_state_rejects_non_account() -> None:
    state = AccountState()
    with pytest.raises(TypeError, match="account"):
        state.replace_account_state(None, [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "11111111-1111-4111-8111-111111111111",
        123,
        4.5,
        [],
        {"id": 1},
    ],
)
def test_read_methods_reject_non_uuid_account_ids(bad: object) -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    with pytest.raises(TypeError, match="account_id"):
        state.account(bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="account_id"):
        state.snapshot(bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="account_id"):
        state.orders(bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="account_id"):
        state.order(bad, ORDER_ID_1)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="account_id"):
        state.remove_order(bad, ORDER_ID_1)  # type: ignore[arg-type]
    # Rejected lookups never mutate the stored state.
    assert state.account_ids() == (ACCOUNT_ID_A,)
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "55555555-5555-4555-8555-555555555555",
        123,
        4.5,
        [],
        {"id": 1},
    ],
)
def test_order_and_remove_order_reject_non_uuid_order_ids(bad: object) -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    with pytest.raises(TypeError, match="order_id"):
        state.order(ACCOUNT_ID_A, bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="order_id"):
        state.remove_order(ACCOUNT_ID_A, bad)  # type: ignore[arg-type]
    # Rejected removals never mutate the stored state.
    assert state.orders(ACCOUNT_ID_A) == (_order(),)


def test_no_monotonic_version_enforcement_is_applied() -> None:
    state = AccountState()
    state.upsert_account(_account())
    newer = _order(order_id=ORDER_ID_1, version=5)
    older = _order(order_id=ORDER_ID_1, version=2)
    state.upsert_order(newer)
    # A lower version replaces the stored one without error: last-call-wins.
    state.upsert_order(older)
    stored = state.order(ACCOUNT_ID_A, ORDER_ID_1)
    assert stored is not None
    assert stored.version == 2
    # Authoritative replacement also applies no version comparison.
    state.replace_account_state(_account(), [_order(order_id=ORDER_ID_1, version=1)])
    stored = state.order(ACCOUNT_ID_A, ORDER_ID_1)
    assert stored is not None
    assert stored.version == 1


def test_replace_snapshot_groups_orders_by_account_preserving_all() -> None:
    state = AccountState()
    account_a = _account(account_id=ACCOUNT_ID_A)
    account_b = _account(account_id=ACCOUNT_ID_B)
    order_a1 = _order(account_id=ACCOUNT_ID_A, order_id=ORDER_ID_1)
    order_a2 = _order(account_id=ACCOUNT_ID_A, order_id=ORDER_ID_2)
    order_b1 = _order(account_id=ACCOUNT_ID_B, order_id=ORDER_ID_3)
    snapshot = StateSnapshot(
        instruments=(),
        accounts=(account_a, account_b),
        orders=(order_a1, order_a2, order_b1),
    )

    state.replace_snapshot(snapshot)

    assert state.accounts() == (account_a, account_b)
    assert state.orders(ACCOUNT_ID_A) == (order_a1, order_a2)
    assert state.orders(ACCOUNT_ID_B) == (order_b1,)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is order_a1
    assert state.order(ACCOUNT_ID_A, ORDER_ID_2) is order_a2
    assert state.order(ACCOUNT_ID_B, ORDER_ID_3) is order_b1
    total_orders = sum(len(state.orders(account.account_id)) for account in state.accounts())
    assert total_orders == 3


def test_replace_snapshot_preserves_insertion_order_per_account() -> None:
    state = AccountState()
    account = _account()
    first = _order(order_id=ORDER_ID_1)
    second = _order(order_id=ORDER_ID_2)
    third = _order(order_id=ORDER_ID_3)
    state.replace_snapshot(
        StateSnapshot(instruments=(), accounts=(account,), orders=(first, second, third))
    )
    assert state.orders(ACCOUNT_ID_A) == (first, second, third)


def test_replace_snapshot_with_empty_orders_clears_orders() -> None:
    state = AccountState()
    account = _account()
    state.upsert_account(account)
    state.upsert_order(_order())
    state.replace_snapshot(StateSnapshot(instruments=(), accounts=(account,), orders=()))
    assert state.orders(ACCOUNT_ID_A) == ()
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is None


def test_replace_snapshot_removes_records_absent_from_the_new_snapshot() -> None:
    state = AccountState()
    state.upsert_account(_account())  # ACCOUNT_ID_A
    state.upsert_order(_order(order_id=ORDER_ID_1))
    state.upsert_account(_account(account_id=ACCOUNT_ID_B))
    state.upsert_order(_order(account_id=ACCOUNT_ID_B, order_id=ORDER_ID_3))

    new_account_b = _account(account_id=ACCOUNT_ID_B)
    new_order_b = _order(account_id=ACCOUNT_ID_B, order_id=ORDER_ID_3)
    state.replace_snapshot(
        StateSnapshot(instruments=(), accounts=(new_account_b,), orders=(new_order_b,))
    )

    assert state.account_ids() == (ACCOUNT_ID_B,)
    assert state.account(ACCOUNT_ID_A) is None
    assert state.orders(ACCOUNT_ID_B) == (new_order_b,)
    assert state.order(ACCOUNT_ID_A, ORDER_ID_1) is None


def test_replace_snapshot_failure_leaves_state_untouched() -> None:
    state = AccountState()
    state.upsert_account(_account())
    state.upsert_order(_order())
    with pytest.raises(TypeError):
        state.replace_snapshot("not-a-snapshot")  # type: ignore[arg-type]
    assert state.accounts() == (_account(),)
    assert state.orders(ACCOUNT_ID_A) == (_order(),)
