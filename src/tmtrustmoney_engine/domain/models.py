"""Domain entities and value objects.

Implemented:

- ``MarketQuote`` — an immutable, ``Decimal``-based market quote for one of the
  seven symbols supported by the existing Cloudflare Price Feed Worker. It is
  the engine's only representation of a received price and matches the worker's
  confirmed tick contract (see docs/DECISIONS.md, Q-003).
- Phase 5.1 domain entities aligned to the confirmed Supabase tables: ``Order``
  (public.orders), ``Instrument`` (public.instruments), ``AccountSnapshot`` /
  ``Account`` (the confirmed ``p_account_snapshot`` JSONB shape plus
  trading_accounts identity/state fields), and the SQL-evidenced enums
  ``OrderSide``, ``OrderType``, ``OrderStatus``, ``CloseReason``,
  ``InstrumentKind`` and ``LiquidationStatus``. No position model exists yet:
  the current architecture does not establish an independent position concept
  (see docs/DECISIONS.md, Q-008).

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


def _require_finite_non_negative_decimal(value: object, name: str) -> Decimal:
    dec = _require_finite_decimal(value, name)
    if dec < 0:
        raise DomainValidationError(f"{name} must be non-negative")
    return dec


def _optional_finite_positive_decimal(value: object, name: str) -> None:
    if value is not None:
        _require_finite_positive_decimal(value, name)


def _require_int_not_bool(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainValidationError(f"{name} must be an integer")
    return value


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise DomainValidationError(f"{name} must be a boolean")
    return value


def _optional_uuid(value: object, name: str) -> None:
    if value is not None:
        _require_uuid(value, name)


def _optional_aware_utc(value: object, name: str) -> None:
    if value is not None:
        _require_aware_utc(value, name)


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


class CloseReason(StrEnum):
    """Why an order was closed, per the confirmed ``close_reason`` vocabulary."""

    MANUAL = "manual"
    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"
    LIQUIDATION = "liquidation"


class InstrumentKind(StrEnum):
    """Kind of an instrument, per the confirmed ``public.instruments.kind`` vocabulary."""

    CRYPTO = "crypto"
    METAL = "metal"
    OIL = "oil"
    INDEX = "index"


class LiquidationStatus(StrEnum):
    """Liquidation status of a trading account, per the confirmed SQL vocabulary."""

    ACTIVE = "active"
    LIQUIDATING = "liquidating"
    LIQUIDATED = "liquidated"


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """A pure-domain financial account snapshot.

    Mirrors the ``p_account_snapshot`` JSONB shape confirmed for the
    ``complete_*_event_v2`` RPCs: the six monetary fields are ``Decimal`` and
    ``margin_level`` is nullable. The confirmed CHECK constraints are enforced:
    ``used_margin >= 0`` and ``pending_margin >= 0`` (finite non-negative
    Decimals). ``balance``, ``equity``, ``floating_pnl``, ``free_margin`` and
    ``margin_level`` remain sign-unrestricted because the liquidation contract
    permits negative balance/equity/free_margin. No other cross-field
    relationships are enforced; only the type, finiteness and nullability rules
    that are confirmed are applied. Unlike the integration-layer model, this
    value object carries no unknown-field bag.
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
            ("free_margin", self.free_margin),
        ):
            _require_finite_decimal(value, name)
        for name, value in (
            ("used_margin", self.used_margin),
            ("pending_margin", self.pending_margin),
        ):
            _require_finite_non_negative_decimal(value, name)
        if self.margin_level is not None:
            _require_finite_decimal(self.margin_level, "margin_level")


@dataclass(frozen=True, slots=True)
class Account:
    """A trading account: identity plus its confirmed financial snapshot.

    Fields mirror the confirmed ``trading_accounts`` table: UUID ``account_id``
    and ``user_id``, integer ``leverage`` (confirmed CHECK ``leverage > 0``;
    booleans rejected), the ``liquidation_status`` vocabulary, ``is_active``,
    and the nullable ``liquidated_at`` / ``liquidation_id`` linkage.
    """

    account_id: UUID
    user_id: UUID
    snapshot: AccountSnapshot
    leverage: int
    liquidation_status: LiquidationStatus
    is_active: bool
    liquidated_at: datetime | None = None
    liquidation_id: UUID | None = None

    def __post_init__(self) -> None:
        _require_uuid(self.account_id, "account_id")
        _require_uuid(self.user_id, "user_id")
        if not isinstance(self.snapshot, AccountSnapshot):
            raise DomainValidationError("snapshot must be an AccountSnapshot")
        _require_int_not_bool(self.leverage, "leverage")
        if self.leverage <= 0:
            raise DomainValidationError("leverage must be positive")
        if not isinstance(self.liquidation_status, LiquidationStatus):
            raise DomainValidationError("liquidation_status must be a LiquidationStatus")
        _require_bool(self.is_active, "is_active")
        _optional_aware_utc(self.liquidated_at, "liquidated_at")
        _optional_uuid(self.liquidation_id, "liquidation_id")


@dataclass(frozen=True, slots=True)
class Order:
    """An immutable order record aligned with the confirmed ``public.orders`` table.

    Field set follows the confirmed ``public.orders`` schema (see Phase 5.1).
    Confirmed CHECK constraints implemented here:

    - ``size > 0``, ``margin >= 0`` and ``commission >= 0`` (positive/non-negative
      finite Decimals);
    - ``leverage > 0`` as an integer (booleans rejected);
    - ``version > 0`` as an integer (booleans rejected);
    - ``pnl`` is finite but unrestricted in sign;
    - optional prices (``entry_price``, ``pending_price``, ``exit_price``,
      ``take_profit``, ``stop_loss``) are positive finite Decimals when present;
    - ``side`` / ``order_type`` / ``status`` / ``close_reason`` use the confirmed
      vocabularies.

    ``client_request_id`` is nullable here because the persisted row allows null;
    the *new-order* ``place_order_v2`` RPC requires it, so that stricter rule
    lives in the integration-layer request contract, not on this entity. No
    lifecycle transitions or cross-field rules are modelled: none are confirmed.
    """

    id: UUID
    account_id: UUID
    user_id: UUID
    symbol: str
    side: OrderSide
    order_type: OrderType
    size: Decimal
    status: OrderStatus
    leverage: int
    margin: Decimal
    commission: Decimal
    pnl: Decimal
    version: int
    entry_price: Decimal | None = None
    pending_price: Decimal | None = None
    exit_price: Decimal | None = None
    take_profit: Decimal | None = None
    stop_loss: Decimal | None = None
    client_request_id: str | None = None
    execution_request_id: UUID | None = None
    close_reason: CloseReason | None = None
    cancel_reason: str | None = None
    reject_reason: str | None = None
    liquidation_id: UUID | None = None
    filled_at: datetime | None = None
    closed_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_uuid(self.id, "id")
        _require_uuid(self.account_id, "account_id")
        _require_uuid(self.user_id, "user_id")
        _require_non_empty_string(self.symbol, "symbol")
        if not isinstance(self.side, OrderSide):
            raise DomainValidationError("side must be an OrderSide")
        if not isinstance(self.order_type, OrderType):
            raise DomainValidationError("order_type must be an OrderType")
        if not isinstance(self.status, OrderStatus):
            raise DomainValidationError("status must be an OrderStatus")
        _require_finite_positive_decimal(self.size, "size")
        _require_int_not_bool(self.leverage, "leverage")
        if self.leverage <= 0:
            raise DomainValidationError("leverage must be positive")
        _require_finite_non_negative_decimal(self.margin, "margin")
        _require_finite_non_negative_decimal(self.commission, "commission")
        _require_finite_decimal(self.pnl, "pnl")
        _require_int_not_bool(self.version, "version")
        if self.version <= 0:
            raise DomainValidationError("version must be positive")
        for name, value in (
            ("entry_price", self.entry_price),
            ("pending_price", self.pending_price),
            ("exit_price", self.exit_price),
            ("take_profit", self.take_profit),
            ("stop_loss", self.stop_loss),
        ):
            _optional_finite_positive_decimal(value, name)
        if self.client_request_id is not None:
            _require_non_empty_string(self.client_request_id, "client_request_id")
        _optional_uuid(self.execution_request_id, "execution_request_id")
        if self.close_reason is not None and not isinstance(self.close_reason, CloseReason):
            raise DomainValidationError("close_reason must be a CloseReason")
        if self.cancel_reason is not None:
            _require_non_empty_string(self.cancel_reason, "cancel_reason")
        if self.reject_reason is not None:
            _require_non_empty_string(self.reject_reason, "reject_reason")
        _optional_uuid(self.liquidation_id, "liquidation_id")
        _optional_aware_utc(self.filled_at, "filled_at")
        _optional_aware_utc(self.closed_at, "closed_at")


@dataclass(frozen=True, slots=True)
class Instrument:
    """Validated immutable instrument metadata aligned with ``public.instruments``.

    Field set follows the confirmed ``public.instruments`` table: ``symbol``,
    ``display_name``, ``kind``, ``min_size``, ``max_size``, ``step_size``,
    ``price_precision``, ``contract_size`` and ``enabled``.

    Confirmed SQL CHECK constraints implemented here:

    - ``kind`` is one of crypto/metal/oil/index;
    - ``0 <= price_precision <= 10`` (integer, booleans rejected);
    - ``min_size > 0``, ``step_size > 0`` and ``contract_size > 0``;
    - ``max_size >= min_size``;
    - ``enabled`` is a strict boolean.

    The symbol is validated only as a non-empty string: the seven-symbol worker
    catalog is not hardcoded here. No additional rules (for example a size-step
    alignment check) are invented without a confirmed contract.
    """

    symbol: str
    display_name: str
    kind: InstrumentKind
    min_size: Decimal
    max_size: Decimal
    step_size: Decimal
    price_precision: int
    contract_size: Decimal
    enabled: bool

    def __post_init__(self) -> None:
        _require_non_empty_string(self.symbol, "symbol")
        _require_non_empty_string(self.display_name, "display_name")
        if not isinstance(self.kind, InstrumentKind):
            raise DomainValidationError("kind must be an InstrumentKind")
        _require_finite_positive_decimal(self.min_size, "min_size")
        _require_finite_positive_decimal(self.max_size, "max_size")
        _require_finite_positive_decimal(self.step_size, "step_size")
        _require_int_not_bool(self.price_precision, "price_precision")
        if not 0 <= self.price_precision <= 10:
            raise DomainValidationError("price_precision must be between 0 and 10 inclusive")
        _require_finite_positive_decimal(self.contract_size, "contract_size")
        _require_bool(self.enabled, "enabled")
        if self.min_size > self.max_size:
            raise DomainValidationError("min_size must be less than or equal to max_size")
