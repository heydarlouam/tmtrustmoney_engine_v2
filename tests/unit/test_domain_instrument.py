"""Unit tests for the domain ``Instrument`` metadata model."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest

from tmtrustmoney_engine.domain.models import (
    DomainValidationError,
    Instrument,
    InstrumentKind,
)


def _instrument(**overrides: object) -> Instrument:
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


def test_instrument_constructs_with_all_confirmed_metadata() -> None:
    instrument = _instrument()

    assert instrument.symbol == "XAUUSD"
    assert instrument.display_name == "Gold Spot"
    assert instrument.kind is InstrumentKind.METAL
    assert instrument.min_size == Decimal("0.01")
    assert instrument.max_size == Decimal("100")
    assert instrument.step_size == Decimal("0.01")
    assert instrument.price_precision == 2
    assert instrument.contract_size == Decimal("100")
    assert instrument.enabled is True


def test_instrument_kind_exposes_the_confirmed_vocabulary() -> None:
    assert [kind.value for kind in InstrumentKind] == ["crypto", "metal", "oil", "index"]


@pytest.mark.parametrize("kind", InstrumentKind)
def test_instrument_accepts_confirmed_kinds(kind: InstrumentKind) -> None:
    assert _instrument(kind=kind).kind is kind


@pytest.mark.parametrize("bad", ["crypto", None, 1, True, "gas"])
def test_instrument_rejects_non_enum_kind(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="kind"):
        _instrument(kind=bad)


@pytest.mark.parametrize("symbol", ["EURUSD", "ABC", "x", "1"])
def test_instrument_symbol_is_not_restricted_to_the_seven_catalog(symbol: str) -> None:
    assert _instrument(symbol=symbol).symbol == symbol


@pytest.mark.parametrize("bad", [None, 123, b"X", ["X"], "", "   "])
def test_instrument_rejects_invalid_symbol(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="symbol"):
        _instrument(symbol=bad)


@pytest.mark.parametrize("bad", [None, 123, b"Gold", ["Gold"], "", "   "])
def test_instrument_rejects_invalid_display_name(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="display_name"):
        _instrument(display_name=bad)


@pytest.mark.parametrize("field", ["min_size", "max_size", "step_size", "contract_size"])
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


@pytest.mark.parametrize("bad", [1, 0, 1.5, "2", None])
def test_instrument_rejects_non_boolean_enabled(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="enabled"):
        _instrument(enabled=bad)


def test_instrument_accepts_both_boolean_enabled_states() -> None:
    assert _instrument(enabled=True).enabled is True
    assert _instrument(enabled=False).enabled is False


@pytest.mark.parametrize("bad", [True, False, 2.5, "2", -1, 11, 100])
def test_instrument_rejects_invalid_price_precision(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="price_precision"):
        _instrument(price_precision=bad)


@pytest.mark.parametrize("bad", [0, 10])
def test_instrument_accepts_price_precision_boundaries(bad: int) -> None:
    assert _instrument(price_precision=bad).price_precision == bad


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
