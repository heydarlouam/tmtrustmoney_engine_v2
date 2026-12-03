"""Unit tests for the in-memory ``MarketState`` (Phase 4.3/4.4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tmtrustmoney_engine.domain.models import (
    SUPPORTED_SYMBOLS,
    DomainValidationError,
    MarketQuote,
)
from tmtrustmoney_engine.state.market_state import MarketState

T0 = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
STALENESS = 5.0
ALL_SYMBOLS = sorted(SUPPORTED_SYMBOLS)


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


def make_state(*, staleness: float = STALENESS) -> MarketState:
    return MarketState(staleness_seconds=staleness)


def _raw_quote(symbol: str) -> MarketQuote:
    """A MarketQuote bypassing construction validation, for defensive checks."""
    quote = object.__new__(MarketQuote)
    object.__setattr__(quote, "symbol", symbol)
    object.__setattr__(quote, "bid", Decimal("1"))
    object.__setattr__(quote, "ask", Decimal("2"))
    object.__setattr__(quote, "mid", Decimal("1.5"))
    object.__setattr__(quote, "timestamp", T0)
    object.__setattr__(quote, "received_at", T0)
    object.__setattr__(quote, "source", "BiQuote")
    return quote


def test_empty_state_has_no_quotes_and_is_not_ready() -> None:
    state = make_state()
    for symbol in ALL_SYMBOLS:
        assert not state.has_quote(symbol)
        assert state.latest(symbol) is None
        assert not state.is_fresh(symbol, T0)
        assert state.fresh_quote(symbol, T0) is None
    assert not state.ready(T0)
    assert tuple(state.missing_or_stale(T0)) == tuple(ALL_SYMBOLS)
    assert state.fresh_snapshot(T0) == {}


def test_first_quote_is_accepted() -> None:
    state = make_state()
    quote = make_quote()
    assert state.accept(quote, local_received_at=T0) is True
    assert state.has_quote("XAUUSD")
    assert state.latest("XAUUSD") is quote
    assert state.is_fresh("XAUUSD", T0)
    assert state.fresh_quote("XAUUSD", T0) is quote


def test_quotes_are_stored_independently_per_symbol() -> None:
    state = make_state()
    xau = make_quote(received_at=T0)
    xag = make_quote(symbol="XAGUSD", received_at=T0 + timedelta(seconds=1))
    assert state.accept(xau, local_received_at=T0) is True
    assert state.accept(xag, local_received_at=T0 + timedelta(seconds=1)) is True
    assert state.latest("XAUUSD") is xau
    assert state.latest("XAGUSD") is xag


def test_newer_quote_replaces_previous() -> None:
    state = make_state()
    older = make_quote(received_at=T0)
    newer = make_quote(received_at=T0 + timedelta(seconds=2))
    assert state.accept(older, local_received_at=T0) is True
    assert state.accept(newer, local_received_at=T0 + timedelta(seconds=2)) is True
    assert state.latest("XAUUSD") is newer
    now = T0 + timedelta(seconds=2)
    assert state.fresh_quote("XAUUSD", now) is newer


def test_older_quote_is_rejected_without_changing_state() -> None:
    state = make_state()
    newer = make_quote(received_at=T0 + timedelta(seconds=2))
    older = make_quote(received_at=T0)
    assert state.accept(newer, local_received_at=T0 + timedelta(seconds=2)) is True
    assert state.accept(older, local_received_at=T0) is False
    assert state.latest("XAUUSD") is newer


def test_equal_timestamp_quote_is_rejected() -> None:
    state = make_state()
    first = make_quote(received_at=T0)
    second = make_quote(received_at=T0, bid="3650.000", ask="3650.500", mid="3650.250")
    assert state.accept(first, local_received_at=T0) is True
    assert state.accept(second, local_received_at=T0) is False
    assert state.latest("XAUUSD") is first


@pytest.mark.parametrize("bad", [None, "XAUUSD", {"symbol": "XAUUSD"}])
def test_accept_rejects_non_marketquote_input(bad: object) -> None:
    with pytest.raises(TypeError):
        make_state().accept(bad, local_received_at=T0)  # type: ignore[arg-type]


def test_accept_rejects_unsupported_symbol() -> None:
    with pytest.raises(DomainValidationError):
        make_state().accept(_raw_quote("EURUSD"), local_received_at=T0)


def test_fresh_quote_returned_at_and_inside_threshold() -> None:
    state = make_state()
    quote = make_quote(received_at=T0)
    state.accept(quote, local_received_at=T0)
    for now in (T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=4.999999)):
        assert state.is_fresh("XAUUSD", now)
        assert state.fresh_quote("XAUUSD", now) is quote


def test_stale_quote_is_not_returned_as_usable() -> None:
    state = make_state()
    quote = make_quote(received_at=T0)
    state.accept(quote, local_received_at=T0)
    now = T0 + timedelta(seconds=STALENESS + 1)
    assert not state.is_fresh("XAUUSD", now)
    assert state.fresh_quote("XAUUSD", now) is None
    assert "XAUUSD" not in state.fresh_snapshot(now)
    # The stale quote stays stored for inspection, but is never usable.
    assert state.latest("XAUUSD") is quote


def test_missing_symbol_reports_status() -> None:
    state = make_state()
    assert not state.has_quote("BTCUSD")
    assert state.latest("BTCUSD") is None
    assert not state.is_fresh("BTCUSD", T0)
    assert state.fresh_quote("BTCUSD", T0) is None


def test_one_stale_symbol_does_not_hide_fresh_ones() -> None:
    state = make_state()
    now = T0 + timedelta(seconds=100)
    state.accept(
        make_quote(symbol="XAUUSD", received_at=now - timedelta(seconds=10)),
        local_received_at=now - timedelta(seconds=10),
    )
    for symbol in ALL_SYMBOLS:
        if symbol != "XAUUSD":
            state.accept(
                make_quote(symbol=symbol, received_at=now - timedelta(seconds=1)),
                local_received_at=now - timedelta(seconds=1),
            )
    assert state.is_fresh("XAGUSD", now)
    assert state.fresh_quote("XAGUSD", now) is not None
    assert not state.is_fresh("XAUUSD", now)
    snapshot = state.fresh_snapshot(now)
    assert "XAUUSD" not in snapshot
    assert set(snapshot) == set(ALL_SYMBOLS) - {"XAUUSD"}
    assert not state.ready(now)
    assert "XAUUSD" in state.missing_or_stale(now)


def test_readiness_false_when_a_symbol_is_missing() -> None:
    state = make_state()
    now = T0 + timedelta(seconds=1)
    for symbol in ALL_SYMBOLS[:-1]:
        state.accept(make_quote(symbol=symbol, received_at=now), local_received_at=now)
    assert not state.ready(now)
    assert tuple(state.missing_or_stale(now)) == (ALL_SYMBOLS[-1],)


def test_readiness_false_when_a_symbol_is_stale() -> None:
    state = make_state()
    now = T0 + timedelta(seconds=100)
    state.accept(
        make_quote(symbol="XAUUSD", received_at=now - timedelta(seconds=10)),
        local_received_at=now - timedelta(seconds=10),
    )
    for symbol in ALL_SYMBOLS:
        if symbol != "XAUUSD":
            state.accept(
                make_quote(symbol=symbol, received_at=now - timedelta(seconds=1)),
                local_received_at=now - timedelta(seconds=1),
            )
    assert not state.ready(now)
    state.accept(
        make_quote(symbol="XAUUSD", received_at=now - timedelta(seconds=1)),
        local_received_at=now - timedelta(seconds=1),
    )
    assert state.ready(now)


def test_readiness_true_when_all_seven_symbols_are_fresh() -> None:
    state = make_state()
    now = T0 + timedelta(seconds=1)
    for symbol in ALL_SYMBOLS:
        assert (
            state.accept(
                make_quote(symbol=symbol, received_at=now - timedelta(seconds=1)),
                local_received_at=now - timedelta(seconds=1),
            )
            is True
        )
    assert state.ready(now)
    assert state.missing_or_stale(now) == ()
    assert len(state.fresh_snapshot(now)) == 7


def test_freshness_boundary_is_inclusive_at_the_threshold() -> None:
    state = make_state()
    quote = make_quote(received_at=T0)
    state.accept(quote, local_received_at=T0)
    exactly_at_threshold = T0 + timedelta(seconds=STALENESS)
    assert state.is_fresh("XAUUSD", exactly_at_threshold)
    assert state.fresh_quote("XAUUSD", exactly_at_threshold) is quote
    just_past = exactly_at_threshold + timedelta(microseconds=1)
    assert not state.is_fresh("XAUUSD", just_past)
    assert state.fresh_quote("XAUUSD", just_past) is None


def test_naive_or_non_datetime_now_is_rejected() -> None:
    state = make_state()
    state.accept(make_quote(), local_received_at=T0)
    naive = datetime(2026, 12, 3, 0, 0, 0)
    with pytest.raises(DomainValidationError):
        state.is_fresh("XAUUSD", naive)
    with pytest.raises(DomainValidationError):
        state.fresh_quote("XAUUSD", "2026-12-03T00:00:00Z")  # type: ignore[arg-type]
    with pytest.raises(DomainValidationError):
        state.ready(None)  # type: ignore[arg-type]


def test_aware_non_utc_now_is_normalised_to_utc() -> None:
    state = make_state()
    quote = make_quote(received_at=T0)
    state.accept(quote, local_received_at=T0)
    offset_now = datetime(2026, 12, 3, 2, 0, 7, tzinfo=timezone(timedelta(hours=2)))
    assert state.is_fresh("XAUUSD", offset_now) is state.is_fresh(
        "XAUUSD", T0 + timedelta(seconds=7)
    )


def test_snapshot_contains_only_fresh_quotes_and_is_detached() -> None:
    state = make_state()
    now = T0 + timedelta(seconds=1)
    fresh_quote = make_quote(symbol="XAUUSD", received_at=now - timedelta(seconds=1))
    stale = make_quote(symbol="BTCUSD", received_at=now - timedelta(seconds=10))
    state.accept(fresh_quote, local_received_at=now - timedelta(seconds=1))
    state.accept(stale, local_received_at=now - timedelta(seconds=10))
    snapshot = state.fresh_snapshot(now)
    assert set(snapshot) == {"XAUUSD"}
    assert snapshot["XAUUSD"] is fresh_quote
    snapshot["FAKE"] = fresh_quote  # mutating the copy must not affect the state
    assert set(state.fresh_snapshot(now)) == {"XAUUSD"}
    state.accept(make_quote(symbol="XAGUSD", received_at=now), local_received_at=now)
    assert set(state.fresh_snapshot(now)) == {"XAUUSD", "XAGUSD"}


@pytest.mark.parametrize("value", [0, -1.0, float("nan"), float("inf"), True, "5"])
def test_market_state_rejects_invalid_staleness(value: object) -> None:
    with pytest.raises(ValueError):
        MarketState(staleness_seconds=value)  # type: ignore[arg-type]


def test_staleness_huge_integer_raises_valueerror_not_overflowerror() -> None:
    # float(10**400) would raise OverflowError; the constructor must normalize it
    # to the same ValueError used for other invalid staleness values.
    with pytest.raises(ValueError):
        MarketState(staleness_seconds=10**400)


def test_staleness_huge_finite_float_raises_valueerror_not_overflowerror() -> None:
    # timedelta(seconds=1e308) would raise OverflowError during construction; the
    # constructor must normalize it to the same ValueError used for invalid values.
    with pytest.raises(ValueError):
        MarketState(staleness_seconds=1e308)


def test_future_worker_timestamp_does_not_affect_local_freshness() -> None:
    # The worker's received_at is source/ordering metadata only; freshness is
    # measured from Engine-local receive time, so a future-dated worker
    # timestamp never makes a quote appear fresh beyond its local arrival age.
    state = make_state()
    future_worker = make_quote(received_at=T0 + timedelta(seconds=60))
    assert state.accept(future_worker, local_received_at=T0) is True
    assert state.is_fresh("XAUUSD", T0)
    assert state.fresh_quote("XAUUSD", T0) is future_worker
    past = T0 + timedelta(seconds=STALENESS + 1)
    assert not state.is_fresh("XAUUSD", past)
    assert state.fresh_quote("XAUUSD", past) is None


def test_freshness_uses_local_receive_time_not_worker_timestamp() -> None:
    # Arrival time is the sole freshness basis: an old worker timestamp that just
    # arrived is fresh, and a fresh worker timestamp that arrived long ago is not.
    state = make_state()
    old_worker = make_quote(received_at=T0 - timedelta(seconds=300))
    assert state.accept(old_worker, local_received_at=T0) is True
    now = T0 + timedelta(seconds=1)
    assert state.is_fresh("XAUUSD", now)
    assert state.fresh_quote("XAUUSD", now) is old_worker

    state = make_state()
    current_worker = make_quote(received_at=T0)
    assert state.accept(current_worker, local_received_at=now - timedelta(seconds=300)) is True
    assert not state.is_fresh("XAUUSD", now)
    assert state.fresh_quote("XAUUSD", now) is None


def test_accept_requires_local_received_at() -> None:
    # The Engine-local receive time is mandatory: omitting the keyword-only
    # argument raises TypeError, and there is no fallback to the worker's
    # received_at.
    state = make_state()
    with pytest.raises(TypeError):
        state.accept(make_quote())  # type: ignore[call-arg]


def test_accept_rejects_none_local_received_at() -> None:
    state = make_state()
    with pytest.raises(DomainValidationError):
        state.accept(make_quote(), local_received_at=None)  # type: ignore[arg-type]


def test_accept_normalises_offset_local_received_at_to_utc() -> None:
    state = make_state()
    quote = make_quote(received_at=T0)
    local = datetime(2026, 12, 3, 2, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    assert state.accept(quote, local_received_at=local) is True
    assert state.latest_local_received_at("XAUUSD") == T0
    assert state.is_fresh("XAUUSD", T0 + timedelta(seconds=1))


def test_accept_rejects_naive_local_received_at() -> None:
    state = make_state()
    naive = datetime(2026, 12, 3, 0, 0, 0)
    with pytest.raises(DomainValidationError):
        state.accept(make_quote(), local_received_at=naive)


def test_accept_rejects_non_datetime_local_received_at() -> None:
    state = make_state()
    with pytest.raises(DomainValidationError):
        state.accept(make_quote(), local_received_at="2026-12-03T00:00:00Z")  # type: ignore[arg-type]


def test_local_received_at_does_not_change_ordering_key() -> None:
    # Ordering stays keyed by the worker's received_at: a future-dated worker
    # timestamp occupies the slot, so an older worker timestamp is rejected even
    # when it arrives later locally. This clock-skew limitation is documented.
    state = make_state()
    future_worker = make_quote(received_at=T0 + timedelta(seconds=60))
    assert state.accept(future_worker, local_received_at=T0) is True
    older_worker = make_quote(received_at=T0, bid="3650.000", ask="3650.500", mid="3650.250")
    assert state.accept(older_worker, local_received_at=T0 + timedelta(seconds=5)) is False
    assert state.latest("XAUUSD") is future_worker
