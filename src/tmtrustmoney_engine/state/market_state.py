"""In-memory market state.

Holds, per supported symbol, at most one latest accepted ``MarketQuote`` and
answers freshness and overall-readiness questions against an explicitly supplied
UTC clock (``now``), so behaviour is deterministic and testable (Phase 4.3;
the WebSocket client that feeds this state lands in Phase 4.4).

Conventions:

- quotes are accepted only as ``tmtrustmoney_engine.domain.models.MarketQuote``,
  together with a required Engine-local receive time (``local_received_at``);
- ``MarketQuote.received_at`` remains the ordering key: strictly newer quotes
  replace the stored one; older and equal-timestamp quotes are rejected without
  changing state. The worker's timestamp is source metadata and never the
  freshness clock;
- freshness is measured from the Engine-local receive time stored in the quote
  envelope: a quote is fresh when ``now - local_received_at <=
  staleness_seconds`` (the boundary is inclusive). ``local_received_at`` must
  be supplied explicitly by every caller: it must be a timezone-aware datetime,
  is normalised to UTC, and has no fallback to the worker's timestamp;
- stale quotes stay stored for inspection but are never returned by APIs that
  promise usable/fresh data;
- overall readiness requires a fresh quote for every one of the seven supported
  symbols; a missing or stale symbol never hides another symbol's fresh quote;
- updated only by the market data client; never persisted, never authoritative
  after a restart; no simulated or hard-coded prices, including in tests.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class _StoredQuote:
    """Immutable internal quote envelope.

    ``quote`` is the immutable domain ``MarketQuote``; ``local_received_at`` is
    the Engine-local receive time that freshness is measured against. The worker
    ``received_at`` stays on the quote as source/ordering metadata.
    """

    quote: MarketQuote
    local_received_at: datetime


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
        self._quotes: dict[str, _StoredQuote] = {}

    @property
    def staleness_seconds(self) -> float:
        """The configured freshness threshold in seconds."""
        return self._staleness.total_seconds()

    @property
    def supported_symbols(self) -> frozenset[str]:
        """The seven symbols this engine trades, from the domain model."""
        return SUPPORTED_SYMBOLS

    def accept(self, quote: MarketQuote, *, local_received_at: datetime) -> bool:
        """Store ``quote`` when it is the newest accepted quote for its symbol.

        ``local_received_at`` is required and is the Engine-local receive time
        (timezone-aware, normalised to UTC): it becomes the sole freshness basis.
        Explicit ``None``, naive datetimes and non-datetime values are rejected;
        there is no fallback to the worker's ``quote.received_at``, which remains
        the ordering key and source metadata only.

        Returns ``True`` when the quote was stored. Returns ``False`` and leaves
        state unchanged when an equal-or-newer quote is already stored for the
        same symbol (older and equal-timestamp quotes are rejected). A
        non-``MarketQuote`` input raises ``TypeError``; an unsupported symbol
        raises ``DomainValidationError``; a non-UTC-aware ``local_received_at``
        raises ``DomainValidationError``. Stored quote objects and envelopes are
        never mutated, and one symbol's quote never affects another.
        """
        if not isinstance(quote, MarketQuote):
            raise TypeError("quote must be a MarketQuote")
        if quote.symbol not in SUPPORTED_SYMBOLS:
            raise DomainValidationError(f"unsupported symbol: {quote.symbol}")
        local = _as_utc(local_received_at, "local_received_at")
        previous = self._quotes.get(quote.symbol)
        if previous is not None and quote.received_at <= previous.quote.received_at:
            return False
        self._quotes[quote.symbol] = _StoredQuote(quote=quote, local_received_at=local)
        return True

    def has_quote(self, symbol: str) -> bool:
        """Whether a quote (fresh or stale) is stored for ``symbol``."""
        return symbol in self._quotes

    def latest(self, symbol: str) -> MarketQuote | None:
        """The stored latest quote for ``symbol``, regardless of freshness.

        This is for inspection only: it may be stale and must never be treated
        as executable. Use ``fresh_quote`` when a usable quote is required.
        """
        stored = self._quotes.get(symbol)
        return None if stored is None else stored.quote

    def latest_local_received_at(self, symbol: str) -> datetime | None:
        """The stored Engine-local receive time for ``symbol``, or ``None``.

        Intended for diagnostics and tests; it is the freshness basis for the
        stored quote and is independent of the worker's ``received_at``.
        """
        stored = self._quotes.get(symbol)
        return None if stored is None else stored.local_received_at

    def is_fresh(self, symbol: str, now: datetime) -> bool:
        """Whether the stored quote for ``symbol`` is fresh at ``now``.

        Freshness is measured from the Engine-local receive time captured when
        the quote arrived, never from the worker's ``received_at``.
        """
        current = self._quotes.get(symbol)
        if current is None:
            return False
        return _as_utc(now, "now") - current.local_received_at <= self._staleness

    def fresh_quote(self, symbol: str, now: datetime) -> MarketQuote | None:
        """The latest quote for ``symbol`` when fresh, else ``None``."""
        if not self.is_fresh(symbol, now):
            return None
        return self._quotes[symbol].quote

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
            symbol: stored.quote
            for symbol, stored in self._quotes.items()
            if utc_now - stored.local_received_at <= self._staleness
        }
