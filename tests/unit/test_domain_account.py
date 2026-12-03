"""Unit tests for the domain ``Account`` and ``AccountSnapshot`` models."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    Account,
    AccountSnapshot,
    DomainValidationError,
    LiquidationStatus,
)

ACCOUNT_ID = UUID("11111111-1111-4111-8111-111111111111")
USER_ID = UUID("22222222-2222-4222-8222-222222222222")
LIQUIDATION_ID = UUID("33333333-3333-4333-8333-333333333333")
_MONEY_FIELDS = (
    "balance",
    "equity",
    "floating_pnl",
    "used_margin",
    "free_margin",
    "pending_margin",
)


def _snapshot_with(**overrides: object) -> AccountSnapshot:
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


def test_snapshot_constructs_with_all_confirmed_fields() -> None:
    snapshot = _snapshot_with()

    assert snapshot.balance == Decimal("10000.00")
    assert snapshot.equity == Decimal("9500.25")
    assert snapshot.floating_pnl == Decimal("-499.75")
    assert snapshot.used_margin == Decimal("1500.00")
    assert snapshot.free_margin == Decimal("8000.25")
    assert snapshot.pending_margin == Decimal("250.00")
    assert snapshot.margin_level == Decimal("633.35")


def test_snapshot_margin_level_is_nullable() -> None:
    assert _snapshot_with(margin_level=None).margin_level is None


@pytest.mark.parametrize("field", ["used_margin", "pending_margin"])
@pytest.mark.parametrize("bad", [Decimal("-0.01"), Decimal("-100")])
def test_snapshot_used_and_pending_margin_must_be_non_negative(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _snapshot_with(**{field: bad})


@pytest.mark.parametrize("field", ["used_margin", "pending_margin"])
def test_snapshot_used_and_pending_margin_accept_zero(field: str) -> None:
    assert getattr(_snapshot_with(**{field: Decimal("0")}), field) == Decimal("0")


@pytest.mark.parametrize("field", ["used_margin", "pending_margin"])
@pytest.mark.parametrize("bad", [True, False, 1, 1.5, "1.5", Decimal("NaN")])
def test_snapshot_used_and_pending_margin_reject_non_decimal_or_non_finite(
    field: str, bad: object
) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _snapshot_with(**{field: bad})


@pytest.mark.parametrize(
    "field",
    ["balance", "equity", "floating_pnl", "free_margin", "margin_level"],
)
def test_snapshot_other_fields_may_be_negative(field: str) -> None:
    snapshot = _snapshot_with(**{field: Decimal("-123.45")})
    assert getattr(snapshot, field) == Decimal("-123.45")


@pytest.mark.parametrize("field", _MONEY_FIELDS)
@pytest.mark.parametrize("bad", [True, False, 1, 1.5, "1.5"])
def test_snapshot_money_fields_reject_non_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _snapshot_with(**{field: bad})


@pytest.mark.parametrize("field", _MONEY_FIELDS)
@pytest.mark.parametrize(
    "bad",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_snapshot_money_fields_reject_non_finite(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _snapshot_with(**{field: bad})


@pytest.mark.parametrize("bad", [True, False, 80, 80.5, "80.5", Decimal("NaN")])
def test_snapshot_margin_level_rejects_non_finite_or_non_decimal(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="margin_level"):
        _snapshot_with(margin_level=bad)


def test_snapshot_is_frozen() -> None:
    snapshot = _snapshot_with()

    with pytest.raises(dataclasses.FrozenInstanceError):
        snapshot.balance = Decimal("1")  # type: ignore[misc]


def test_snapshot_equality_and_hash() -> None:
    first = _snapshot_with()
    second = _snapshot_with()
    different = _snapshot_with(margin_level=Decimal("80.50"))

    assert first == second
    assert hash(first) == hash(second)
    assert {first: "x"}[second] == "x"
    assert first != different


def _account(**overrides: object) -> Account:
    values: dict[str, object] = {
        "account_id": ACCOUNT_ID,
        "user_id": USER_ID,
        "snapshot": _snapshot_with(),
        "leverage": 100,
        "liquidation_status": LiquidationStatus.ACTIVE,
        "is_active": True,
        "liquidated_at": None,
        "liquidation_id": None,
    }
    values.update(overrides)
    return Account(**values)  # type: ignore[arg-type]


def test_account_constructs_with_identity_snapshot_and_state() -> None:
    account = _account()

    assert account.account_id == ACCOUNT_ID
    assert account.user_id == USER_ID
    assert account.snapshot.balance == Decimal("10000.00")
    assert account.leverage == 100
    assert isinstance(account.leverage, int)
    assert account.liquidation_status is LiquidationStatus.ACTIVE
    assert account.is_active is True
    assert account.liquidated_at is None
    assert account.liquidation_id is None


@pytest.mark.parametrize("field", ["account_id", "user_id"])
@pytest.mark.parametrize("bad", ["11111111-1111-4111-8111-111111111111", None, 42])
def test_account_rejects_non_uuid_identity(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _account(**{field: bad})


def test_account_rejects_non_snapshot() -> None:
    with pytest.raises(DomainValidationError, match="snapshot"):
        _account(snapshot={"balance": Decimal("1")})


@pytest.mark.parametrize("good", [1, 100, 500])
def test_account_accepts_positive_integer_leverage(good: int) -> None:
    assert _account(leverage=good).leverage == good


@pytest.mark.parametrize("bad", [0, -1, -500])
def test_account_rejects_zero_or_negative_leverage(bad: int) -> None:
    with pytest.raises(DomainValidationError, match="leverage"):
        _account(leverage=bad)


@pytest.mark.parametrize("bad", [True, False])
def test_account_rejects_bool_leverage(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="leverage"):
        _account(leverage=bad)


@pytest.mark.parametrize("bad", [Decimal("100"), 100.5, "100", None])
def test_account_rejects_non_integer_leverage(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="leverage"):
        _account(leverage=bad)


@pytest.mark.parametrize("bad", ["active", None, 1, True])
def test_account_rejects_non_enum_liquidation_status(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="liquidation_status"):
        _account(liquidation_status=bad)


def test_account_liquidation_status_exposes_the_confirmed_vocabulary() -> None:
    assert [status.value for status in LiquidationStatus] == [
        "active",
        "liquidating",
        "liquidated",
    ]


@pytest.mark.parametrize("bad", [1, 0, 1.5, "1", None])
def test_account_rejects_non_boolean_is_active(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="is_active"):
        _account(is_active=bad)


@pytest.mark.parametrize("bad", [datetime(2026, 1, 1), "2026-01-01T00:00:00Z", 0])
def test_account_rejects_non_aware_liquidated_at(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="liquidated_at"):
        _account(liquidated_at=bad)


def test_account_normalises_liquidated_at_to_utc() -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)
    assert _account(liquidated_at=aware).liquidated_at == aware


@pytest.mark.parametrize("bad", ["11111111-1111-4111-8111-111111111111", 1])
def test_account_rejects_non_uuid_liquidation_id(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="liquidation_id"):
        _account(liquidation_id=bad)


def test_account_liquidation_linkage_is_nullable() -> None:
    account = _account(liquidation_id=LIQUIDATION_ID)
    assert account.liquidation_id == LIQUIDATION_ID
    assert _account(liquidation_id=None).liquidation_id is None


def test_account_is_frozen() -> None:
    account = _account()

    with pytest.raises(dataclasses.FrozenInstanceError):
        account.account_id = UUID("44444444-4444-4444-8444-444444444444")  # type: ignore[misc]


def test_account_equality_and_hash() -> None:
    first = _account()
    second = _account()
    different = _account(liquidation_status=LiquidationStatus.LIQUIDATING)

    assert first == second
    assert hash(first) == hash(second)
    assert {first: "x"}[second] == "x"
    assert first != different
