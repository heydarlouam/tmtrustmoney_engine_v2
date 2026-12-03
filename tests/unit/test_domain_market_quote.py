"""Tests for the domain market quote model and its validation."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tmtrustmoney_engine.domain.models import (
    SUPPORTED_SYMBOLS,
    DomainValidationError,
    MarketQuote,
)

UTC = UTC
_AWARE_UTC = datetime(2026, 12, 3, 0, 4, 36, tzinfo=UTC)
_RECEIVED_AT = datetime(2026, 12, 3, 0, 4, 36, 268000, tzinfo=UTC)


def _quote(
    *,
    symbol: str = "XAUUSD",
    bid: Decimal = Decimal("3644.107"),
    ask: Decimal = Decimal("3644.247"),
    mid: Decimal = Decimal("3644.177"),
    timestamp: datetime = _AWARE_UTC,
    received_at: datetime = _RECEIVED_AT,
    source: str = "BiQuote",
) -> MarketQuote:
    return MarketQuote(
        symbol=symbol,
        bid=bid,
        ask=ask,
        mid=mid,
        timestamp=timestamp,
        received_at=received_at,
        source=source,
    )


def test_supported_symbol_set_is_the_workers_seven() -> None:
    assert (
        frozenset({"XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "UKOIL", "USOIL", "US30"})
        == SUPPORTED_SYMBOLS
    )


@pytest.mark.parametrize("symbol", sorted(SUPPORTED_SYMBOLS))
def test_all_supported_symbols_are_accepted(symbol: str) -> None:
    assert _quote(symbol=symbol).symbol == symbol


def test_valid_construction_preserves_all_fields() -> None:
    quote = _quote()

    assert quote.symbol == "XAUUSD"
    assert quote.bid == Decimal("3644.107")
    assert quote.ask == Decimal("3644.247")
    assert quote.mid == Decimal("3644.177")
    assert quote.timestamp == _AWARE_UTC
    assert quote.received_at == _RECEIVED_AT
    assert quote.source == "BiQuote"


def test_decimal_precision_and_scale_are_preserved() -> None:
    bid = Decimal("0.123456789012345678901234567890")
    quote = _quote(bid=bid, ask=bid, mid=bid)

    assert quote.bid == bid
    assert str(quote.ask) == "0.123456789012345678901234567890"


def test_quote_is_frozen() -> None:
    quote = _quote()

    with pytest.raises(dataclasses.FrozenInstanceError):
        quote.bid = Decimal("1")  # type: ignore[misc]


@pytest.mark.parametrize("field", ["bid", "ask", "mid"])
@pytest.mark.parametrize("bad", [1.5, True, False, 10, "10"])
def test_prices_must_be_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError):
        _quote(**{field: bad})  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["bid", "ask", "mid"])
@pytest.mark.parametrize(
    "bad",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_non_finite_prices_are_rejected(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError):
        _quote(**{field: bad})  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["bid", "ask", "mid"])
@pytest.mark.parametrize("bad", [Decimal("0"), Decimal("-0.01"), Decimal("-1")])
def test_zero_and_negative_prices_are_rejected(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError):
        _quote(**{field: bad})  # type: ignore[arg-type]


def test_ask_below_bid_is_rejected() -> None:
    with pytest.raises(DomainValidationError):
        _quote(bid=Decimal("10"), ask=Decimal("9.99"))


def test_ask_equal_to_bid_is_accepted() -> None:
    quote = _quote(bid=Decimal("10"), ask=Decimal("10"), mid=Decimal("10"))
    assert quote.ask == quote.bid


def test_invalid_mid_is_rejected() -> None:
    with pytest.raises(DomainValidationError):
        _quote(mid=Decimal("0"))


@pytest.mark.parametrize("symbol", ["EURUSD", "xauusd", "", "XAUUS"])
def test_unsupported_symbols_are_rejected(symbol: str) -> None:
    with pytest.raises(DomainValidationError):
        _quote(symbol=symbol)


@pytest.mark.parametrize("field", ["timestamp", "received_at"])
def test_naive_datetimes_are_rejected(field: str) -> None:
    with pytest.raises(DomainValidationError):
        _quote(**{field: datetime(2026, 12, 3, 0, 4, 36)})  # type: ignore[arg-type]


def test_aware_timestamps_are_normalised_to_utc() -> None:
    offset = timezone(timedelta(hours=2))
    quote = _quote(
        timestamp=datetime(2026, 12, 3, 2, 4, 36, tzinfo=offset),
        received_at=datetime(2026, 12, 3, 2, 4, 36, 268000, tzinfo=offset),
    )

    assert quote.timestamp.utcoffset() == timedelta(0)
    assert quote.received_at.utcoffset() == timedelta(0)
    assert quote.timestamp == _AWARE_UTC
    assert quote.received_at == _RECEIVED_AT


@pytest.mark.parametrize("source", ["", "   "])
def test_empty_source_is_rejected(source: str) -> None:
    with pytest.raises(DomainValidationError):
        _quote(source=source)


@pytest.mark.parametrize("bad_symbol", [123, None, b"XAUUSD", ["XAUUSD"]])
def test_non_string_symbols_are_rejected(bad_symbol: object) -> None:
    with pytest.raises(DomainValidationError):
        _quote(symbol=bad_symbol)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["timestamp", "received_at"])
@pytest.mark.parametrize(
    "bad",
    ["2026-12-03T00:04:36Z", None, 1764720276.0],
)
def test_non_datetime_timestamps_are_rejected(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError):
        _quote(**{field: bad})  # type: ignore[arg-type]
