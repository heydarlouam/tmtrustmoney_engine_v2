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
and liquidation) are registered with ``arguments_documented=False``: their exact
argument and return shapes are not available in this repository, so they are
deliberately not modelled. There is no request class for them, which makes them
impossible to call by accident instead of guessing at a signature.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Final
from uuid import UUID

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

    # D. Engine event processing (argument shapes not confirmed in this repository)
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
    # D. Engine event processing — names confirmed, signatures not available here.
    RpcContract(
        RpcName.CLAIM_ORDER_EVENTS, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.COMPLETE_ORDER_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.COMPLETE_PENDING_ORDER, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.RENEW_ORDER_EVENT_LEASE, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(RpcName.FAIL_ORDER_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False),
    RpcContract(
        RpcName.CLAIM_FINANCIAL_EVENTS, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.COMPLETE_FINANCIAL_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.RENEW_FINANCIAL_EVENT_LEASE,
        RpcAuthContext.ENGINE,
        None,
        arguments_documented=False,
    ),
    RpcContract(
        RpcName.FAIL_FINANCIAL_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.CLAIM_LIQUIDATION_EVENTS, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.COMPLETE_LIQUIDATION_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
    RpcContract(
        RpcName.RENEW_LIQUIDATION_EVENT_LEASE,
        RpcAuthContext.ENGINE,
        None,
        arguments_documented=False,
    ),
    RpcContract(
        RpcName.FAIL_LIQUIDATION_EVENT, RpcAuthContext.ENGINE, None, arguments_documented=False
    ),
)

RPC_CONTRACTS: Final[Mapping[RpcName, RpcContract]] = MappingProxyType(
    {contract.name: contract for contract in _CONTRACTS}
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
