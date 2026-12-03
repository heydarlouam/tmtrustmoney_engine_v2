"""Central contract registry for the existing Supabase RPC functions.

Every RPC the engine is allowed to reference is declared here exactly once: its
name, the authentication context it requires, the relation it returns (where
that is confirmed) and whether its argument list has been confirmed. Nothing
else in the engine spells an RPC name or builds an argument dictionary.

Two execution contexts exist and they are not interchangeable:

- :attr:`RpcAuthContext.USER` — request RPCs that Supabase authorises from an
  authenticated user's JWT. Flutter Web calls these directly. The engine does
  not hold user tokens and must never call them with ``service_role`` as a
  substitute for user authentication, so :class:`RpcRequest` models for these
  are *contract documentation* only; ``SupabaseClient`` rejects them.
- :attr:`RpcAuthContext.ENGINE` — event claiming, leases, automatic TP/SL event
  creation, liquidation enqueue and atomic completion, called with the engine's
  own service-role credentials.

Argument shapes below are the confirmed contracts. Requests are immutable and
numeric arguments are serialised as plain decimal strings, while a ``Decimal``
inside a ``jsonb`` payload stays a JSON number (D-020); ``UUID`` becomes its
canonical text form. Encoding is deterministic, so retrying the same request
object produces a byte-identical body, which is how idempotency keys are
preserved.

Engine processing RPCs (claim/complete/renew/fail for orders, financial events
and liquidation) have confirmed argument lists and are modelled here. They do
not carry a ``p_request_id``, so the client can never retry them structurally:
their safety comes from the SQL-side idempotency of completion and claim
ownership, never from client replay. ``complete_pending_order_v2`` is also
confirmed (Phase 5.4B) and modelled here: its deterministic
``execution_request_id`` is the SQL idempotency key for a pending execution,
not the generic ``p_request_id`` used by the Supabase client's retry policy.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Final
from uuid import UUID

from tmtrustmoney_engine.config.settings import validate_engine_id
from tmtrustmoney_engine.integrations.supabase.json_codec import (
    JsonValue,
    decimal_text,
    normalize_json_value,
)


class RpcAuthContext(StrEnum):
    """Authentication context an RPC requires."""

    ENGINE = "engine"
    USER = "user"


class RpcName(StrEnum):
    """Names of the existing Supabase RPC functions."""

    # A. Order event requests
    CREATE_ORDER_REQUEST = "create_order_request_v2"
    CREATE_CANCEL_ORDER_REQUEST = "create_cancel_order_request_v2"
    CREATE_CLOSE_ORDER_REQUEST = "create_close_order_request_v2"
    CREATE_ENGINE_CLOSE_ORDER_EVENT = "create_engine_close_order_event_v2"

    # B. Financial event requests
    CREATE_WITHDRAWAL_REQUEST = "create_withdrawal_request_v2"
    CREATE_ADMIN_TRANSACTION_DECISION = "create_admin_transaction_decision_v2"
    CREATE_ADMIN_BALANCE_ADJUSTMENT = "create_admin_balance_adjustment_v2"
    CREATE_DEPOSIT_REQUEST = "create_deposit_request_v2"

    # C. Liquidation enqueue
    ENQUEUE_LIQUIDATION = "enqueue_liquidation_v2"

    # D. Engine event processing (signatures confirmed; Phase 3 and 5.4B)
    CLAIM_ORDER_EVENTS = "claim_order_events_v2"
    COMPLETE_ORDER_EVENT = "complete_order_event_v2"
    COMPLETE_PENDING_ORDER = "complete_pending_order_v2"
    RENEW_ORDER_EVENT_LEASE = "renew_order_event_lease_v2"
    FAIL_ORDER_EVENT = "fail_order_event_v2"
    CLAIM_FINANCIAL_EVENTS = "claim_financial_events_v2"
    COMPLETE_FINANCIAL_EVENT = "complete_financial_event_v2"
    RENEW_FINANCIAL_EVENT_LEASE = "renew_financial_event_lease_v2"
    FAIL_FINANCIAL_EVENT = "fail_financial_event_v2"
    CLAIM_LIQUIDATION_EVENTS = "claim_liquidation_events_v2"
    COMPLETE_LIQUIDATION_EVENT = "complete_liquidation_event_v2"
    RENEW_LIQUIDATION_EVENT_LEASE = "renew_liquidation_event_lease_v2"
    FAIL_LIQUIDATION_EVENT = "fail_liquidation_event_v2"


class CloseReason(StrEnum):
    """Close reasons accepted by ``create_engine_close_order_event_v2``."""

    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"


class AdminEventType(StrEnum):
    """Event types accepted by ``create_admin_transaction_decision_v2``.

    Admin authorisation itself is enforced inside the RPC by checking for an
    active profile with role ``admin``; the engine never assumes it.
    """

    DEPOSIT_APPROVAL = "deposit_approval"
    DEPOSIT_REJECTION = "deposit_rejection"
    WITHDRAWAL_APPROVAL = "withdrawal_approval"
    WITHDRAWAL_REJECTION = "withdrawal_rejection"


class FailStatus(StrEnum):
    """Status strings returned by the ``fail_*_event_v2`` RPCs.

    These are SQL return values and are preserved verbatim; a caller must not
    normalise them into a common status. The set is documented, not enforced:
    an unknown string is still a valid fail status and is passed through.
    """

    NOT_OWNED = "not_owned"
    PENDING = "pending"
    FAILED = "failed"
    RETRY_SCHEDULED = "retry_scheduled"


@dataclass(frozen=True, slots=True)
class RpcContract:
    """What is known about one RPC function."""

    name: RpcName
    context: RpcAuthContext
    returns: str | None
    arguments_documented: bool


_CONTRACTS: Final[tuple[RpcContract, ...]] = (
    # A. Order event requests
    RpcContract(
        RpcName.CREATE_ORDER_REQUEST, RpcAuthContext.USER, "order_events", arguments_documented=True
    ),
    RpcContract(
        RpcName.CREATE_CANCEL_ORDER_REQUEST,
        RpcAuthContext.USER,
        "order_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.CREATE_CLOSE_ORDER_REQUEST,
        RpcAuthContext.USER,
        "order_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.CREATE_ENGINE_CLOSE_ORDER_EVENT,
        RpcAuthContext.ENGINE,
        "order_events",
        arguments_documented=True,
    ),
    # B. Financial event requests
    RpcContract(
        RpcName.CREATE_WITHDRAWAL_REQUEST,
        RpcAuthContext.USER,
        "financial_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.CREATE_ADMIN_TRANSACTION_DECISION,
        RpcAuthContext.USER,
        "financial_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.CREATE_ADMIN_BALANCE_ADJUSTMENT,
        RpcAuthContext.USER,
        "financial_events",
        arguments_documented=True,
    ),
    # A deposit request creates a pending transaction, not a financial event;
    # the later admin decision is what creates the financial event.
    RpcContract(
        RpcName.CREATE_DEPOSIT_REQUEST,
        RpcAuthContext.USER,
        "transactions",
        arguments_documented=True,
    ),
    # C. Liquidation enqueue
    RpcContract(
        RpcName.ENQUEUE_LIQUIDATION,
        RpcAuthContext.ENGINE,
        "liquidation_events",
        arguments_documented=True,
    ),
    # D. Engine event processing — names and signatures confirmed (Phase 3).
    # ``returns`` is the event relation for claim RPCs and the scalar kind for
    # the others. None of these carry ``p_request_id``, so the client never
    # retries them structurally.
    RpcContract(
        RpcName.CLAIM_ORDER_EVENTS, RpcAuthContext.ENGINE, "order_events", arguments_documented=True
    ),
    RpcContract(
        RpcName.COMPLETE_ORDER_EVENT, RpcAuthContext.ENGINE, "json", arguments_documented=True
    ),
    # complete_pending_order_v2 is confirmed (Phase 5.4B): returns a single
    # jsonb object and returns no p_request_id; its deterministic
    # execution_request_id is the SQL idempotency key for a pending execution.
    RpcContract(
        RpcName.COMPLETE_PENDING_ORDER,
        RpcAuthContext.ENGINE,
        "json",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.RENEW_ORDER_EVENT_LEASE, RpcAuthContext.ENGINE, "boolean", arguments_documented=True
    ),
    RpcContract(RpcName.FAIL_ORDER_EVENT, RpcAuthContext.ENGINE, "text", arguments_documented=True),
    RpcContract(
        RpcName.CLAIM_FINANCIAL_EVENTS,
        RpcAuthContext.ENGINE,
        "financial_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.COMPLETE_FINANCIAL_EVENT, RpcAuthContext.ENGINE, "json", arguments_documented=True
    ),
    RpcContract(
        RpcName.RENEW_FINANCIAL_EVENT_LEASE,
        RpcAuthContext.ENGINE,
        "boolean",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.FAIL_FINANCIAL_EVENT, RpcAuthContext.ENGINE, "text", arguments_documented=True
    ),
    RpcContract(
        RpcName.CLAIM_LIQUIDATION_EVENTS,
        RpcAuthContext.ENGINE,
        "liquidation_events",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.COMPLETE_LIQUIDATION_EVENT, RpcAuthContext.ENGINE, "json", arguments_documented=True
    ),
    RpcContract(
        RpcName.RENEW_LIQUIDATION_EVENT_LEASE,
        RpcAuthContext.ENGINE,
        "boolean",
        arguments_documented=True,
    ),
    RpcContract(
        RpcName.FAIL_LIQUIDATION_EVENT, RpcAuthContext.ENGINE, "text", arguments_documented=True
    ),
)

RPC_CONTRACTS: Final[Mapping[RpcName, RpcContract]] = MappingProxyType(
    {contract.name: contract for contract in _CONTRACTS}
)


class ReadableTable(StrEnum):
    """The confirmed Supabase tables the engine may read service-role.

    These are the only tables the engine reads. The column projections below
    mirror the confirmed Phase 5.1 schemas exactly as modelled in
    :mod:`~tmtrustmoney_engine.domain.models`; no table, schema or column name
    is invented here.
    """

    INSTRUMENTS = "instruments"
    TRADING_ACCOUNTS = "trading_accounts"
    ORDERS = "orders"


@dataclass(frozen=True, slots=True)
class TableProjection:
    """A confirmed read projection for one table.

    ``select`` is the explicit, confirmed column list and ``order`` the
    deterministic ordering key (a unique, stable sort) used to page a table
    without gaps or duplicates. Both are fixed contract constants: no caller
    builds a ``select`` or ``order`` expression.
    """

    table: ReadableTable
    select: str
    order: str


TABLE_PROJECTIONS: Final[Mapping[ReadableTable, TableProjection]] = MappingProxyType(
    {
        ReadableTable.INSTRUMENTS: TableProjection(
            ReadableTable.INSTRUMENTS,
            select=(
                "symbol,display_name,kind,min_size,max_size,step_size,"
                "price_precision,contract_size,enabled"
            ),
            order="symbol.asc",
        ),
        ReadableTable.TRADING_ACCOUNTS: TableProjection(
            ReadableTable.TRADING_ACCOUNTS,
            select=(
                "account_id:id,user_id,balance,equity,floating_pnl,used_margin,"
                "free_margin,pending_margin,margin_level,leverage,"
                "liquidation_status,is_active,liquidated_at,liquidation_id"
            ),
            order="id.asc",
        ),
        ReadableTable.ORDERS: TableProjection(
            ReadableTable.ORDERS,
            select=(
                "id,account_id,user_id,symbol,side,order_type,size,status,"
                "leverage,margin,commission,pnl,version,entry_price,"
                "pending_price,exit_price,take_profit,stop_loss,"
                "client_request_id,execution_request_id,close_reason,"
                "cancel_reason,reject_reason,liquidation_id,filled_at,closed_at"
            ),
            order="id.asc",
        ),
    }
)


def contract_for(name: RpcName) -> RpcContract:
    """Return the registered contract for ``name``."""
    return RPC_CONTRACTS[name]


def undocumented_rpcs() -> tuple[RpcName, ...]:
    """RPC names whose argument shape is not confirmed in this repository.

    These cannot be called: no request model exists for them, and inventing an
    argument dictionary is exactly what this phase must not do.
    """
    return tuple(
        name for name, contract in RPC_CONTRACTS.items() if not contract.arguments_documented
    )


def _optional_decimal_text(value: Decimal | None) -> JsonValue:
    """Serialise an optional ``numeric`` argument, keeping ``None`` as JSON null."""
    return None if value is None else decimal_text(value)


# SQL-confirmed bounds for the engine event-processing RPC arguments, verified
# against the live Supabase functions (Phase 5.5). The batch size and lease
# duration ranges, and the retry delay 1-3600 s inclusive (default 30), apply to
# all three fail RPCs (order, financial, liquidation).
MIN_BATCH_SIZE: Final[int] = 1
MAX_BATCH_SIZE: Final[int] = 50
DEFAULT_BATCH_SIZE: Final[int] = 10
MIN_LEASE_SECONDS: Final[int] = 10
MAX_LEASE_SECONDS: Final[int] = 300
DEFAULT_LEASE_SECONDS: Final[int] = 60
DEFAULT_RETRY_DELAY_SECONDS: Final[int] = 30
MIN_RETRY_DELAY_SECONDS: Final[int] = 1
MAX_RETRY_DELAY_SECONDS: Final[int] = 3600


def validate_worker_id(worker_id: str) -> None:
    """Validate a ``p_worker_id`` value (the engine's worker identity).

    The worker id identifies the engine instance that claims and leases events;
    the documented rule is the same as ``TM_ENGINE_ID``. If the SQL functions
    ever diverge from it, that difference is an open question, not an assumption
    to widen here.
    """
    if not isinstance(worker_id, str):
        raise ValueError("worker_id must be a string")
    validate_engine_id(worker_id)


def _validate_int_range(name: str, value: int, low: int, high: int) -> None:
    """Reject a non-int, ``bool`` or out-of-range integer argument."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")


class RpcRequest(ABC):
    """An immutable, typed request for one confirmed RPC contract.

    ``retry_safe`` defaults to ``False``: an operation is only retried when it
    carries a durable identity (``p_request_id``) that makes a replay harmless.
    """

    rpc: ClassVar[RpcName]
    retry_safe: ClassVar[bool] = False

    @abstractmethod
    def arguments(self) -> dict[str, JsonValue]:
        """Return the exact ``p_*`` argument mapping for this RPC."""


def request_identifier(request: RpcRequest) -> UUID | None:
    """Return the durable identifier declared by ``request``, if it has a usable one.

    This is the request object's own claim; it is **not** proof that the value is
    what the RPC receives. :meth:`SupabaseClient.call` retries only when this
    matches :func:`durable_request_id` of the serialised arguments.

    The nil UUID is rejected: it cannot distinguish two operations.

    A module function rather than a property on :class:`RpcRequest`: a property
    of that name would become the dataclass default for the ``request_id`` field
    of every subclass.
    """
    candidate = getattr(request, "request_id", None)
    if not isinstance(candidate, UUID) or candidate.int == 0:
        return None
    return candidate


def durable_request_id(arguments: Mapping[str, JsonValue]) -> UUID | None:
    """Return the durable id actually sent as ``p_request_id``, or ``None``.

    Derived from the same validated argument mapping that is serialised, so the
    value that gates a retry is exactly the value on the wire. A missing,
    non-string, malformed or nil identifier yields ``None`` and therefore makes
    the request non-retryable.
    """
    raw = arguments.get("p_request_id")
    if not isinstance(raw, str):
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return None if identifier.int == 0 else identifier


@dataclass(frozen=True, slots=True)
class CreateOrderRequest(RpcRequest):
    """Authenticated user order request. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_ORDER_REQUEST
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    symbol: str
    side: str
    order_type: str
    size: Decimal
    client_request_id: str
    pending_price: Decimal | None = None
    take_profit: Decimal | None = None
    stop_loss: Decimal | None = None

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_symbol": self.symbol,
            "p_side": self.side,
            "p_order_type": self.order_type,
            "p_size": decimal_text(self.size),
            "p_client_request_id": self.client_request_id,
            "p_pending_price": _optional_decimal_text(self.pending_price),
            "p_take_profit": _optional_decimal_text(self.take_profit),
            "p_stop_loss": _optional_decimal_text(self.stop_loss),
        }


@dataclass(frozen=True, slots=True)
class CreateCancelOrderRequest(RpcRequest):
    """Authenticated user cancel request. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_CANCEL_ORDER_REQUEST
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    order_id: UUID

    def arguments(self) -> dict[str, JsonValue]:
        return {"p_request_id": str(self.request_id), "p_order_id": str(self.order_id)}


@dataclass(frozen=True, slots=True)
class CreateCloseOrderRequest(RpcRequest):
    """Authenticated user close request. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_CLOSE_ORDER_REQUEST
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    order_id: UUID

    def arguments(self) -> dict[str, JsonValue]:
        return {"p_request_id": str(self.request_id), "p_order_id": str(self.order_id)}


@dataclass(frozen=True, slots=True)
class CreateEngineCloseOrderEvent(RpcRequest):
    """Engine-only automatic TP/SL close event creation."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_ENGINE_CLOSE_ORDER_EVENT
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    order_id: UUID
    close_reason: CloseReason

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_order_id": str(self.order_id),
            "p_close_reason": self.close_reason.value,
        }


@dataclass(frozen=True, slots=True)
class CreateWithdrawalRequest(RpcRequest):
    """Authenticated user withdrawal request. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_WITHDRAWAL_REQUEST
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    amount: Decimal
    network: str
    destination_address: str
    description: str

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_amount": decimal_text(self.amount),
            "p_network": self.network,
            "p_destination_address": self.destination_address,
            "p_description": self.description,
        }


@dataclass(frozen=True, slots=True)
class CreateAdminTransactionDecision(RpcRequest):
    """Admin-only transaction decision. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_ADMIN_TRANSACTION_DECISION
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    transaction_id: UUID
    event_type: AdminEventType

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_transaction_id": str(self.transaction_id),
            "p_event_type": self.event_type.value,
        }


@dataclass(frozen=True, slots=True)
class CreateAdminBalanceAdjustment(RpcRequest):
    """Admin-only balance adjustment. Documented only; the engine never calls it."""

    rpc: ClassVar[RpcName] = RpcName.CREATE_ADMIN_BALANCE_ADJUSTMENT
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    user_id: UUID
    delta: Decimal
    reason: str

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_user_id": str(self.user_id),
            "p_delta": decimal_text(self.delta),
            "p_reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class CreateDepositRequest(RpcRequest):
    """Authenticated user deposit request; creates a pending transaction.

    Documented only; the engine never calls it. It returns ``transactions``,
    not ``financial_events``: the later admin decision creates the event.
    """

    rpc: ClassVar[RpcName] = RpcName.CREATE_DEPOSIT_REQUEST
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    amount: Decimal
    wallet_id: UUID
    transaction_hash: str
    description: str

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_amount": decimal_text(self.amount),
            "p_wallet_id": str(self.wallet_id),
            "p_transaction_hash": self.transaction_hash,
            "p_description": self.description,
        }


@dataclass(frozen=True, slots=True)
class EnqueueLiquidation(RpcRequest):
    """Engine-only liquidation enqueue with a ``jsonb`` payload."""

    rpc: ClassVar[RpcName] = RpcName.ENQUEUE_LIQUIDATION
    retry_safe: ClassVar[bool] = True

    request_id: UUID
    account_id: UUID
    payload: Mapping[str, object]

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_request_id": str(self.request_id),
            "p_account_id": str(self.account_id),
            # jsonb has no schema-driven cast, so Decimal is kept as a Decimal
            # and encoded as a JSON number (D-020). The exact liquidation
            # payload structure is still unconfirmed (Q-004/Q-006).
            "p_payload": normalize_json_value(dict(self.payload)),
        }


# --------------------------------------------------------------------------- #
# Engine event-processing contracts (Phase 3)
# --------------------------------------------------------------------------- #
#
# The 12 RPCs below are the typed contracts for the order, financial and
# liquidation durable event queues. They carry no ``p_request_id``: the SQL
# functions establish safety (completion idempotency, claim ownership, lease
# renewals), so the client's structural retry guard correctly never retries
# them. Unknown JSONB fields are preserved; event record column schemas are
# still open (Q-007).

_SNAPSHOT_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "balance",
        "equity",
        "floating_pnl",
        "used_margin",
        "free_margin",
        "pending_margin",
        "margin_level",
    }
)


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """Financial account snapshot sent as ``p_account_snapshot`` (JSONB object).

    The SQL completion functions validate these fields with
    ``jsonb_typeof(...) = 'number'``, so every monetary field must be a
    ``Decimal`` (encoded as a JSON number, never a quoted string) and ``float``
    and ``bool`` are rejected. ``margin_level`` may be ``None`` (JSON null).
    Unknown extra fields are preserved as-is.
    """

    balance: Decimal
    equity: Decimal
    floating_pnl: Decimal
    used_margin: Decimal
    free_margin: Decimal
    pending_margin: Decimal
    margin_level: Decimal | None = None
    extra: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name, value in (
            ("balance", self.balance),
            ("equity", self.equity),
            ("floating_pnl", self.floating_pnl),
            ("used_margin", self.used_margin),
            ("free_margin", self.free_margin),
            ("pending_margin", self.pending_margin),
        ):
            if not isinstance(value, Decimal):
                raise ValueError(f"{name} must be a Decimal; JSONB numbers require Decimal (D-020)")
        if self.margin_level is not None and not isinstance(self.margin_level, Decimal):
            raise ValueError("margin_level must be a Decimal or None (JSON null)")
        if any(name in self.extra for name in _SNAPSHOT_FIELDS):
            raise ValueError(
                "snapshot money fields must be set as dedicated attributes, not via extra"
            )

    def to_json_value(self) -> dict[str, JsonValue]:
        """Return the normalised JSONB object: Decimals kept, extras validated."""
        normalized = normalize_json_value(dict(self.extra))
        if not isinstance(normalized, dict):
            raise AssertionError("a mapping snapshot always normalises to an object")
        value: dict[str, JsonValue] = {
            "balance": self.balance,
            "equity": self.equity,
            "floating_pnl": self.floating_pnl,
            "used_margin": self.used_margin,
            "free_margin": self.free_margin,
            "pending_margin": self.pending_margin,
            "margin_level": self.margin_level,
        }
        value.update(normalized)
        return value


def _validate_event_id(event_id: UUID) -> None:
    """Validate a ``p_event_id`` argument."""
    if not isinstance(event_id, UUID):
        raise ValueError("event_id must be a UUID")


@dataclass(frozen=True, slots=True)
class ClaimOrderEventsRequest(RpcRequest):
    """Claim a batch of due order events (``claim_order_events_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.CLAIM_ORDER_EVENTS

    worker_id: str
    batch_size: int = DEFAULT_BATCH_SIZE
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        validate_worker_id(self.worker_id)
        _validate_int_range("batch_size", self.batch_size, MIN_BATCH_SIZE, MAX_BATCH_SIZE)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_worker_id": self.worker_id,
            "p_batch_size": self.batch_size,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class CompleteOrderEventRequest(RpcRequest):
    """Complete an order event (``complete_order_event_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.COMPLETE_ORDER_EVENT

    event_id: UUID
    worker_id: str
    order_result: Mapping[str, object]
    account_snapshot: AccountSnapshot

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_order_result": normalize_json_value(dict(self.order_result)),
            "p_account_snapshot": self.account_snapshot.to_json_value(),
        }


@dataclass(frozen=True, slots=True)
class FailOrderEventRequest(RpcRequest):
    """Fail an order event (``fail_order_event_v2``).

    The SQL contract confirms the retry delay as an integer in 1-3600 seconds
    (inclusive) with default 30; zero, negative and out-of-range values are
    rejected.
    """

    rpc: ClassVar[RpcName] = RpcName.FAIL_ORDER_EVENT

    event_id: UUID
    worker_id: str
    error: str
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        if not isinstance(self.error, str) or not self.error.strip():
            raise ValueError("error must be a non-empty string")
        _validate_int_range(
            "retry_delay_seconds",
            self.retry_delay_seconds,
            MIN_RETRY_DELAY_SECONDS,
            MAX_RETRY_DELAY_SECONDS,
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_error": self.error,
            "p_retry_delay_seconds": self.retry_delay_seconds,
        }


@dataclass(frozen=True, slots=True)
class RenewOrderEventLeaseRequest(RpcRequest):
    """Renew an order event lease (``renew_order_event_lease_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.RENEW_ORDER_EVENT_LEASE

    event_id: UUID
    worker_id: str
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class ClaimFinancialEventsRequest(RpcRequest):
    """Claim a batch of due financial events (``claim_financial_events_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.CLAIM_FINANCIAL_EVENTS

    worker_id: str
    batch_size: int = DEFAULT_BATCH_SIZE
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        validate_worker_id(self.worker_id)
        _validate_int_range("batch_size", self.batch_size, MIN_BATCH_SIZE, MAX_BATCH_SIZE)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_worker_id": self.worker_id,
            "p_batch_size": self.batch_size,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class CompleteFinancialEventRequest(RpcRequest):
    """Complete a financial event (``complete_financial_event_v2``).

    The SQL function validates the account snapshot and the financial event
    result; its argument order is ``p_account_snapshot`` **before**
    ``p_result``, preserved exactly here.
    """

    rpc: ClassVar[RpcName] = RpcName.COMPLETE_FINANCIAL_EVENT

    event_id: UUID
    worker_id: str
    account_snapshot: AccountSnapshot
    result: Mapping[str, object]

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_account_snapshot": self.account_snapshot.to_json_value(),
            "p_result": normalize_json_value(dict(self.result)),
        }


@dataclass(frozen=True, slots=True)
class FailFinancialEventRequest(RpcRequest):
    """Fail a financial event (``fail_financial_event_v2``).

    The financial retry delay is SQL-confirmed as an integer in 1-3600 seconds
    (inclusive); zero and negative values are rejected.
    """

    rpc: ClassVar[RpcName] = RpcName.FAIL_FINANCIAL_EVENT

    event_id: UUID
    worker_id: str
    error: str
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        if not isinstance(self.error, str) or not self.error.strip():
            raise ValueError("error must be a non-empty string")
        _validate_int_range(
            "retry_delay_seconds",
            self.retry_delay_seconds,
            MIN_RETRY_DELAY_SECONDS,
            MAX_RETRY_DELAY_SECONDS,
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_error": self.error,
            "p_retry_delay_seconds": self.retry_delay_seconds,
        }


@dataclass(frozen=True, slots=True)
class RenewFinancialEventLeaseRequest(RpcRequest):
    """Renew a financial event lease (``renew_financial_event_lease_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.RENEW_FINANCIAL_EVENT_LEASE

    event_id: UUID
    worker_id: str
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class ClaimLiquidationEventsRequest(RpcRequest):
    """Claim a batch of due liquidation events (``claim_liquidation_events_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.CLAIM_LIQUIDATION_EVENTS

    worker_id: str
    batch_size: int = DEFAULT_BATCH_SIZE
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        validate_worker_id(self.worker_id)
        _validate_int_range("batch_size", self.batch_size, MIN_BATCH_SIZE, MAX_BATCH_SIZE)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_worker_id": self.worker_id,
            "p_batch_size": self.batch_size,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class CompleteLiquidationEventRequest(RpcRequest):
    """Complete a liquidation event (``complete_liquidation_event_v2``).

    The SQL function expects outcome ``liquidated`` plus an orders array inside
    ``p_liquidation_result`` and validates the account snapshot. The payload's
    internal schema is validated by SQL; unknown fields are preserved.
    """

    rpc: ClassVar[RpcName] = RpcName.COMPLETE_LIQUIDATION_EVENT

    event_id: UUID
    worker_id: str
    liquidation_result: Mapping[str, object]
    account_snapshot: AccountSnapshot

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_liquidation_result": normalize_json_value(dict(self.liquidation_result)),
            "p_account_snapshot": self.account_snapshot.to_json_value(),
        }


@dataclass(frozen=True, slots=True)
class FailLiquidationEventRequest(RpcRequest):
    """Fail a liquidation event (``fail_liquidation_event_v2``).

    The SQL contract confirms the retry delay as an integer in 1-3600 seconds
    (inclusive) with default 30; zero, negative and out-of-range values are
    rejected.
    """

    rpc: ClassVar[RpcName] = RpcName.FAIL_LIQUIDATION_EVENT

    event_id: UUID
    worker_id: str
    error: str
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        if not isinstance(self.error, str) or not self.error.strip():
            raise ValueError("error must be a non-empty string")
        _validate_int_range(
            "retry_delay_seconds",
            self.retry_delay_seconds,
            MIN_RETRY_DELAY_SECONDS,
            MAX_RETRY_DELAY_SECONDS,
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_error": self.error,
            "p_retry_delay_seconds": self.retry_delay_seconds,
        }


@dataclass(frozen=True, slots=True)
class RenewLiquidationEventLeaseRequest(RpcRequest):
    """Renew a liquidation event lease (``renew_liquidation_event_lease_v2``)."""

    rpc: ClassVar[RpcName] = RpcName.RENEW_LIQUIDATION_EVENT_LEASE

    event_id: UUID
    worker_id: str
    lease_seconds: int = DEFAULT_LEASE_SECONDS

    def __post_init__(self) -> None:
        _validate_event_id(self.event_id)
        validate_worker_id(self.worker_id)
        _validate_int_range(
            "lease_seconds", self.lease_seconds, MIN_LEASE_SECONDS, MAX_LEASE_SECONDS
        )

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_event_id": str(self.event_id),
            "p_worker_id": self.worker_id,
            "p_lease_seconds": self.lease_seconds,
        }


@dataclass(frozen=True, slots=True)
class CompletePendingOrderRequest(RpcRequest):
    """Complete a pending order execution (``complete_pending_order_v2``).

    The deterministic ``execution_request_id`` is the SQL idempotency key for
    a pending execution. It is **not** the generic ``p_request_id`` used by the
    Supabase client's structural retry policy, so this request is never
    generically retry-safe (``retry_safe`` stays ``False``).
    """

    rpc: ClassVar[RpcName] = RpcName.COMPLETE_PENDING_ORDER

    order_id: UUID
    execution_request_id: UUID
    order_result: Mapping[str, object]
    account_snapshot: AccountSnapshot

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, UUID):
            raise ValueError("order_id must be a UUID")
        if not isinstance(self.execution_request_id, UUID):
            raise ValueError("execution_request_id must be a UUID")

    def arguments(self) -> dict[str, JsonValue]:
        return {
            "p_order_id": str(self.order_id),
            "p_execution_request_id": str(self.execution_request_id),
            "p_order_result": normalize_json_value(dict(self.order_result)),
            "p_account_snapshot": self.account_snapshot.to_json_value(),
        }
