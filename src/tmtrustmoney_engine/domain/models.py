"""Domain entities and value objects.

Implemented:

- ``MarketQuote`` — an immutable, ``Decimal``-based market quote for one of the
  seven symbols supported by the existing Cloudflare Price Feed Worker. It is
  the engine's only representation of a received price and matches the worker's
  confirmed tick contract (see docs/DECISIONS.md, Q-003).
- Phase 5.1 domain entities: ``AccountSnapshot`` / ``Account`` (the confirmed
  completion-snapshot fields plus identity), ``Order`` (the confirmed
  ``complete_order_event_v2`` contract surface), ``Instrument`` (metadata, with
  no hardcoded catalog), and the SQL-evidenced enums ``OrderSide``,
  ``OrderType`` and ``OrderStatus``. No position model exists yet: the current
  architecture does not establish an independent position concept (see
  docs/DECISIONS.md, Q-008).

Planned (see docs/ROADMAP.md) — not implemented yet:

- position entities (unresolved design point);
- order lifecycle state transitions (none are confirmed yet);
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
from enum import StrEnum
from typing import Final
from uuid import UUID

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


def _require_finite_decimal(value: object, name: str) -> Decimal:
    dec = _require_decimal(value, name)
    if not dec.is_finite():
        raise DomainValidationError(f"{name} must be finite")
    return dec


def _require_non_empty_string(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise DomainValidationError(f"{name} must be a non-empty string")


def _optional_finite_decimal(value: object, name: str) -> None:
    if value is not None:
        _require_finite_decimal(value, name)


def _require_uuid(value: object, name: str) -> None:
    if not isinstance(value, UUID):
        raise DomainValidationError(f"{name} must be a UUID")


class OrderSide(StrEnum):
    """Side of an order (``buy`` / ``sell``), per the confirmed SQL vocabulary."""

    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    """Kind of an order (``market`` / ``limit`` / ``stop``), per the confirmed SQL vocabulary."""

    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"


class OrderStatus(StrEnum):
    """Lifecycle status of an order, per the confirmed SQL vocabulary."""

    OPEN = "open"
    PENDING = "pending"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """A pure-domain financial account snapshot.

    Mirrors the ``p_account_snapshot`` JSONB shape confirmed for the
    ``complete_*_event_v2`` RPCs: the six monetary fields are ``Decimal`` and
    ``margin_level`` is nullable. No sign or cross-field relationships are
    enforced here because the SQL contracts do not confirm them; only the type,
    finiteness and nullability rules that are confirmed are applied. Unlike the
    integration-layer model, this value object carries no unknown-field bag.
    """

    balance: Decimal
    equity: Decimal
    floating_pnl: Decimal
    used_margin: Decimal
    free_margin: Decimal
    pending_margin: Decimal
    margin_level: Decimal | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("balance", self.balance),
            ("equity", self.equity),
            ("floating_pnl", self.floating_pnl),
            ("used_margin", self.used_margin),
            ("free_margin", self.free_margin),
            ("pending_margin", self.pending_margin),
        ):
            _require_finite_decimal(value, name)
        if self.margin_level is not None:
            _require_finite_decimal(self.margin_level, "margin_level")


@dataclass(frozen=True, slots=True)
class Account:
    """Trading account identity plus its confirmed financial snapshot.

    Account identity is a UUID, matching the ``p_account_id`` argument of the
    confirmed ``enqueue_liquidation_v2`` contract.
    """

    account_id: UUID
    snapshot: AccountSnapshot

    def __post_init__(self) -> None:
        _require_uuid(self.account_id, "account_id")
        if not isinstance(self.snapshot, AccountSnapshot):
            raise DomainValidationError("snapshot must be an AccountSnapshot")


@dataclass(frozen=True, slots=True)
class Order:
    """An immutable order record.

    Field set follows the confirmed ``complete_order_event_v2`` contract surface
    (see Phase 5.1): identity, symbol, side, order type, size, status, leverage,
    margin, commission, client request id and the optional entry/pending/
    take-profit/stop-loss prices. Optional prices are explicitly nullable.
    Monetary, size, margin and commission values are ``Decimal``.

    Only construction-time structural validation is applied (types, finiteness,
    nullability, enum membership). Sign, ordering and cross-field constraints
    (for example ``pending_price`` required for limit/stop orders) belong to the
    order-validation phase and are intentionally not invented here.
    """

    id: UUID
    symbol: str
    side: OrderSide
    order_type: OrderType
    size: Decimal
    status: OrderStatus
    leverage: Decimal
    margin: Decimal
    commission: Decimal
    client_request_id: str
    entry_price: Decimal | None = None
    pending_price: Decimal | None = None
    take_profit: Decimal | None = None
    stop_loss: Decimal | None = None

    def __post_init__(self) -> None:
        _require_uuid(self.id, "id")
        _require_non_empty_string(self.symbol, "symbol")
        if not isinstance(self.side, OrderSide):
            raise DomainValidationError("side must be an OrderSide")
        if not isinstance(self.order_type, OrderType):
            raise DomainValidationError("order_type must be an OrderType")
        if not isinstance(self.status, OrderStatus):
            raise DomainValidationError("status must be an OrderStatus")
        _require_finite_decimal(self.size, "size")
        _require_finite_decimal(self.leverage, "leverage")
        _require_finite_decimal(self.margin, "margin")
        _require_finite_decimal(self.commission, "commission")
        _require_non_empty_string(self.client_request_id, "client_request_id")
        for name, value in (
            ("entry_price", self.entry_price),
            ("pending_price", self.pending_price),
            ("take_profit", self.take_profit),
            ("stop_loss", self.stop_loss),
        ):
            _optional_finite_decimal(value, name)


@dataclass(frozen=True, slots=True)
class Instrument:
    """Validated immutable instrument metadata.

    Carries the confirmed instrument properties referenced by order processing:
    ``symbol``, ``min_size``, ``max_size``, ``step_size`` and ``price_precision``.
    ``contract_size`` is intentionally absent: no existing contract or document
    establishes it, so it is reported as unresolved rather than guessed (Phase
    5.1). The symbol is validated only as a non-empty string: the seven-symbol
    worker catalog must not be hardcoded here.

    Size metadata must be positive finite Decimals and precision a non-negative
    integer; ``min_size <= max_size`` is a structural sanity invariant. Exact
    SQL-enforced bounds remain to be confirmed.
    """

    symbol: str
    min_size: Decimal
    max_size: Decimal
    step_size: Decimal
    price_precision: int

    def __post_init__(self) -> None:
        _require_non_empty_string(self.symbol, "symbol")
        _require_finite_positive_decimal(self.min_size, "min_size")
        _require_finite_positive_decimal(self.max_size, "max_size")
        _require_finite_positive_decimal(self.step_size, "step_size")
        if (
            isinstance(self.price_precision, bool)
            or not isinstance(self.price_precision, int)
            or self.price_precision < 0
        ):
            raise DomainValidationError("price_precision must be a non-negative integer")
        if self.min_size > self.max_size:
            raise DomainValidationError("min_size must be less than or equal to max_size")
