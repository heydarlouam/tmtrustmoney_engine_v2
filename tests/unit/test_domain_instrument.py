"""Unit tests for the domain ``Instrument`` metadata model."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest

from tmtrustmoney_engine.domain.models import DomainValidationError, Instrument


def _instrument(**overrides: object) -> Instrument:
    values: dict[str, object] = {
        "symbol": "XAUUSD",
        "min_size": Decimal("0.01"),
        "max_size": Decimal("100"),
        "step_size": Decimal("0.01"),
        "price_precision": 2,
    }
    values.update(overrides)
    return Instrument(**values)  # type: ignore[arg-type]


def test_instrument_constructs_with_all_metadata() -> None:
    instrument = _instrument()

    assert instrument.symbol == "XAUUSD"
    assert instrument.min_size == Decimal("0.01")
    assert instrument.max_size == Decimal("100")
    assert instrument.step_size == Decimal("0.01")
    assert instrument.price_precision == 2


@pytest.mark.parametrize("symbol", ["EURUSD", "ABC", "x", "1"])
def test_instrument_symbol_is_not_restricted_to_the_seven_catalog(symbol: str) -> None:
    assert _instrument(symbol=symbol).symbol == symbol


@pytest.mark.parametrize("bad", [None, 123, b"X", ["X"], "", "   "])
def test_instrument_rejects_invalid_symbol(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="symbol"):
        _instrument(symbol=bad)


@pytest.mark.parametrize("field", ["min_size", "max_size", "step_size"])
@pytest.mark.parametrize(
    "bad",
    [
        True,
        False,
        1,
        1.5,
        "0.01",
        Decimal("0"),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
    ],
)
def test_instrument_size_metadata_requires_positive_finite_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _instrument(**{field: bad})


@pytest.mark.parametrize("bad", [True, False, 2.5, "2", -1])
def test_instrument_rejects_invalid_price_precision(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="price_precision"):
        _instrument(price_precision=bad)


def test_instrument_rejects_min_greater_than_max() -> None:
    with pytest.raises(DomainValidationError, match="min_size"):
        _instrument(min_size=Decimal("100"), max_size=Decimal("0.01"))


def test_instrument_accepts_min_equal_to_max() -> None:
    assert _instrument(min_size=Decimal("1"), max_size=Decimal("1")).max_size == Decimal("1")


def test_instrument_is_frozen() -> None:
    instrument = _instrument()

    with pytest.raises(dataclasses.FrozenInstanceError):
        instrument.symbol = "BTCUSD"  # type: ignore[misc]


def test_instrument_equality_and_hash() -> None:
    first = _instrument()
    second = _instrument()
    different = _instrument(price_precision=3)

    assert first == second
    assert hash(first) == hash(second)
    assert {first: "x"}[second] == "x"
    assert first != different
