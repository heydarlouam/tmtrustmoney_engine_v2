"""In-memory market state.

Holds, per supported symbol, at most one latest accepted ``MarketQuote`` and
answers freshness and overall-readiness questions against an explicitly supplied
UTC clock (``now``), so behaviour is deterministic and testable (Phase 4.3; the
WebSocket client that feeds this state lands in Phase 4.4).

Conventions:

- quotes are accepted only as ``tmtrustmoney_engine.domain.models.MarketQuote``;
- ``received_at`` is the ordering key: strictly newer quotes replace the stored
  one; older and equal-timestamp quotes are rejected without changing state;
- a quote is fresh when ``now - received_at <= staleness_seconds`` (the boundary
  is inclusive); stale quotes stay stored for inspection but are never returned
  by APIs that promise usable/fresh data;
- overall readiness requires a fresh quote for every one of the seven supported
  symbols; a missing or stale symbol never hides another symbol's fresh quote;
- updated only by the market data client; never persisted, never authoritative
  after a restart; no simulated or hard-coded prices, including in tests.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from tmtrustmoney_engine.domain.models import (
    SUPPORTED_SYMBOLS,
    DomainValidationError,
    MarketQuote,
)

_UTC = UTC


def _as_utc(value: object, name: str) -> datetime:
    """Reject non-datetime or naive input and return the UTC-aware value."""
    if not isinstance(value, datetime):
        raise DomainValidationError(f"{name} must be a timezone-aware datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise DomainValidationError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(_UTC)


class MarketState:
    """Stores the latest accepted quote per supported symbol.

    Freshness and readiness queries take an explicit UTC ``now`` argument so the
    behaviour is deterministic and unit-testable without real time.
    """

    def __init__(self, *, staleness_seconds: float) -> None:
        if isinstance(staleness_seconds, bool):
            raise ValueError("staleness_seconds must be a positive finite number")
        if not isinstance(staleness_seconds, (int, float)):
            raise ValueError("staleness_seconds must be a positive finite number")
        try:
            seconds = float(staleness_seconds)
        except OverflowError:
            raise ValueError("staleness_seconds must be a positive finite number") from None
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("staleness_seconds must be a positive finite number")
        try:
            self._staleness = timedelta(seconds=seconds)
        except OverflowError:
            raise ValueError("staleness_seconds must be a positive finite number") from None
        self._quotes: dict[str, MarketQuote] = {}

    @property
    def staleness_seconds(self) -> float:
        """The configured freshness threshold in seconds."""
        return self._staleness.total_seconds()

    @property
    def supported_symbols(self) -> frozenset[str]:
        """The seven symbols this engine trades, from the domain model."""
        return SUPPORTED_SYMBOLS

    def accept(self, quote: MarketQuote) -> bool:
        """Store ``quote`` when it is the newest accepted quote for its symbol.

        Returns ``True`` when the quote was stored. Returns ``False`` and leaves
        state unchanged when an equal-or-newer quote is already stored for the
        same symbol (older and equal-timestamp quotes are rejected). A
        non-``MarketQuote`` input raises ``TypeError``; an unsupported symbol
        raises ``DomainValidationError``. Stored quote objects are never
        mutated, and one symbol's quote never affects another.
        """
        if not isinstance(quote, MarketQuote):
            raise TypeError("quote must be a MarketQuote")
        if quote.symbol not in SUPPORTED_SYMBOLS:
            raise DomainValidationError(f"unsupported symbol: {quote.symbol}")
        previous = self._quotes.get(quote.symbol)
        if previous is not None and quote.received_at <= previous.received_at:
            return False
        self._quotes[quote.symbol] = quote
        return True

    def has_quote(self, symbol: str) -> bool:
        """Whether a quote (fresh or stale) is stored for ``symbol``."""
        return symbol in self._quotes

    def latest(self, symbol: str) -> MarketQuote | None:
        """The stored latest quote for ``symbol``, regardless of freshness.

        This is for inspection only: it may be stale and must never be treated
        as executable. Use ``fresh_quote`` when a usable quote is required.
        """
        return self._quotes.get(symbol)

    def is_fresh(self, symbol: str, now: datetime) -> bool:
        """Whether the stored quote for ``symbol`` is fresh at ``now``."""
        current = self._quotes.get(symbol)
        if current is None:
            return False
        return _as_utc(now, "now") - current.received_at <= self._staleness

    def fresh_quote(self, symbol: str, now: datetime) -> MarketQuote | None:
        """The latest quote for ``symbol`` when fresh, else ``None``."""
        if not self.is_fresh(symbol, now):
            return None
        return self._quotes[symbol]

    def missing_or_stale(self, now: datetime) -> tuple[str, ...]:
        """Supported symbols without a fresh quote at ``now``, in sorted order."""
        utc_now = _as_utc(now, "now")
        return tuple(
            symbol for symbol in sorted(SUPPORTED_SYMBOLS) if not self.is_fresh(symbol, utc_now)
        )

    def ready(self, now: datetime) -> bool:
        """True when every supported symbol has a fresh quote at ``now``."""
        return not self.missing_or_stale(now)

    def fresh_snapshot(self, now: datetime) -> dict[str, MarketQuote]:
        """A new mapping of symbol -> fresh quote for every currently fresh symbol.

        The returned dictionary is detached from internal storage: mutating it
        does not affect this state, and it contains only fresh quotes.
        """
        utc_now = _as_utc(now, "now")
        return {
            symbol: quote
            for symbol, quote in self._quotes.items()
            if utc_now - quote.received_at <= self._staleness
        }
