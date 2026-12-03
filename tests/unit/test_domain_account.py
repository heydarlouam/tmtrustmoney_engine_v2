"""Unit tests for the domain ``Account`` and ``AccountSnapshot`` models."""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import Account, AccountSnapshot, DomainValidationError

ACCOUNT_ID = UUID("11111111-1111-4111-8111-111111111111")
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


def test_account_constructs_with_uuid_and_snapshot() -> None:
    account = Account(account_id=ACCOUNT_ID, snapshot=_snapshot_with())

    assert account.account_id == ACCOUNT_ID
    assert account.snapshot.balance == Decimal("10000.00")


@pytest.mark.parametrize("bad", ["11111111-1111-4111-8111-111111111111", None, 42])
def test_account_rejects_non_uuid_identity(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="account_id"):
        Account(account_id=bad, snapshot=_snapshot_with())  # type: ignore[arg-type]


def test_account_rejects_non_snapshot() -> None:
    with pytest.raises(DomainValidationError, match="snapshot"):
        Account(account_id=ACCOUNT_ID, snapshot={"balance": Decimal("1")})  # type: ignore[arg-type]


def test_account_is_frozen() -> None:
    account = Account(account_id=ACCOUNT_ID, snapshot=_snapshot_with())

    with pytest.raises(dataclasses.FrozenInstanceError):
        account.account_id = UUID("22222222-2222-4222-8222-222222222222")  # type: ignore[misc]


def test_account_equality_and_hash() -> None:
    first = Account(account_id=ACCOUNT_ID, snapshot=_snapshot_with())
    second = Account(account_id=ACCOUNT_ID, snapshot=_snapshot_with())
    different = Account(account_id=ACCOUNT_ID, snapshot=_snapshot_with(margin_level=None))

    assert first == second
    assert hash(first) == hash(second)
    assert {first: "x"}[second] == "x"
    assert first != different
