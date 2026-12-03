"""Domain entities and value objects.

Implemented:

- ``MarketQuote`` — an immutable, ``Decimal``-based market quote for one of the
  seven symbols supported by the existing Cloudflare Price Feed Worker. It is
  the engine's only representation of a received price and matches the worker's
  confirmed tick contract (see docs/DECISIONS.md, Q-003).

Planned (see docs/ROADMAP.md) — not implemented yet:

- account, balance and position entities;
- order and execution records with their lifecycle states;
- instrument metadata and contract specifications;
- financial event types (funding, fees, realised PnL, liquidation).

Conventions that apply to everything added here:

- monetary values and quantities are ``Decimal``, never ``float``; other
  numeric types (including ``int`` and ``bool``) are rejected for prices;
- entities are immutable value objects where possible;
- no persistence, network or logging side effects;
- business rules live next to the data they guard, not in processors.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

SUPPORTED_SYMBOLS: Final[frozenset[str]] = frozenset(
    {"XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "UKOIL", "USOIL", "US30"}
)

_SUPPORTED_SYMBOLS_SORTED: Final[tuple[str, ...]] = tuple(sorted(SUPPORTED_SYMBOLS))


class DomainValidationError(ValueError):
    """Raised when a domain model cannot be constructed from invalid values."""


def _require_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise DomainValidationError(f"{name} must be a Decimal")
    return value


def _require_finite_positive_decimal(value: object, name: str) -> Decimal:
    dec = _require_decimal(value, name)
    if not dec.is_finite():
        raise DomainValidationError(f"{name} must be finite")
    if dec <= 0:
        raise DomainValidationError(f"{name} must be positive")
    return dec


def _require_aware_utc(value: object, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise DomainValidationError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise DomainValidationError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class MarketQuote:
    """An immutable, ``Decimal``-based price snapshot for one supported symbol.

    Corresponds to a ``tick`` message from the Cloudflare Price Feed Worker.
    Prices are captured exactly as transmitted: nothing is rounded or quantised,
    and every field is validated at construction. Timestamps are normalised to
    UTC; ``timestamp`` is the exchange/source timestamp and ``received_at`` is
    the worker's UTC wall-clock receipt timestamp.
    """

    symbol: str
    bid: Decimal
    ask: Decimal
    mid: Decimal
    timestamp: datetime
    received_at: datetime
    source: str

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str):
            raise DomainValidationError("symbol must be a string")
        if self.symbol not in SUPPORTED_SYMBOLS:
            raise DomainValidationError(
                "symbol must be one of the supported symbols: "
                + ", ".join(_SUPPORTED_SYMBOLS_SORTED)
            )

        bid = _require_finite_positive_decimal(self.bid, "bid")
        ask = _require_finite_positive_decimal(self.ask, "ask")
        mid = _require_finite_positive_decimal(self.mid, "mid")
        if ask < bid:
            raise DomainValidationError("ask must be greater than or equal to bid")

        if not isinstance(self.source, str) or not self.source.strip():
            raise DomainValidationError("source must be a non-empty string")

        object.__setattr__(self, "bid", bid)
        object.__setattr__(self, "ask", ask)
        object.__setattr__(self, "mid", mid)
        object.__setattr__(self, "timestamp", _require_aware_utc(self.timestamp, "timestamp"))
        object.__setattr__(self, "received_at", _require_aware_utc(self.received_at, "received_at"))
