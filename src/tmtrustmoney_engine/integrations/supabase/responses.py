"""Typed response models and parsers for the engine event-processing RPCs.

The client (:class:`~tmtrustmoney_engine.integrations.supabase.rpc.SupabaseClient`)
returns a generic :class:`~tmtrustmoney_engine.integrations.supabase.rpc.RpcResult`
that is kept close to the database's shape. Workers will consume the typed
parsers here, which translate that raw payload into one of four result models:

- :class:`ClaimResult` — a ``claim_*_events_v2`` success: one row per claimed
  event record, with every field preserved (the per-queue record columns are
  still an open question, Q-004);
- :class:`CompletionResult` — a ``complete_*_event_v2`` success: the single JSON
  object the SQL function returns (stored result / confirmation);
- :class:`FailResult` — a ``fail_*_event_v2`` success: the verbatim status string
  (``not_owned``, ``pending``, ``failed``, ``retry_scheduled`` or another SQL
  value), never normalised;
- :class:`RenewalResult` — a ``renew_*_event_lease_v2`` success: the renewal
  boolean. A ``False`` means the event is no longer owned under a valid lease and
  must not be treated as a successful renewal.

Every parser reports a malformed shape as a
:class:`~tmtrustmoney_engine.integrations.supabase.errors.SupabaseProtocolError`
with ``possibly_committed=True``: the HTTP call succeeded, so the database may
already have committed, and the outcome must be reconciled rather than replayed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, cast
from uuid import UUID

from tmtrustmoney_engine.integrations.supabase.errors import SupabaseProtocolError
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue
from tmtrustmoney_engine.integrations.supabase.rpc import RpcResult


@dataclass(frozen=True, slots=True)
class ClaimResult:
    """A claimed batch: one row per event record, all unknown fields preserved."""

    records: tuple[Mapping[str, JsonValue], ...]


def parse_claim_order_events(result: RpcResult) -> ClaimResult:
    """Parse a ``claim_order_events_v2`` success into typed records."""
    return _parse_claim(result)


def parse_claim_financial_events(result: RpcResult) -> ClaimResult:
    """Parse a ``claim_financial_events_v2`` success into typed records."""
    return _parse_claim(result)


def parse_claim_liquidation_events(result: RpcResult) -> ClaimResult:
    """Parse a ``claim_liquidation_events_v2`` success into typed records."""
    return _parse_claim(result)


def _parse_claim(result: RpcResult) -> ClaimResult:
    # ``rows()`` already rejects a scalar payload and non-object rows, and its
    # protocol error carries the correct attempts and commit certainty.
    return ClaimResult(records=result.rows())


@dataclass(frozen=True, slots=True)
class CompletionResult:
    """The JSON object a completion RPC returns (stored result / confirmation)."""

    row: Mapping[str, JsonValue]


def parse_completion(result: RpcResult) -> CompletionResult:
    """Parse a ``complete_*_event_v2`` success (must be a single JSON object)."""
    payload: object = result.payload
    if not isinstance(payload, Mapping):
        raise _protocol_error(result, "completion RPC must return a single JSON object")
    return CompletionResult(row=cast(Mapping[str, JsonValue], payload))


@dataclass(frozen=True, slots=True)
class FailResult:
    """The verbatim status string returned by a ``fail_*_event_v2`` RPC."""

    status: str


def parse_fail(result: RpcResult) -> FailResult:
    """Parse a ``fail_*_event_v2`` success (must be a non-empty status string)."""
    payload: object = result.payload
    if not isinstance(payload, str) or not payload.strip():
        raise _protocol_error(result, "fail RPC must return a non-empty status string")
    return FailResult(status=payload)


@dataclass(frozen=True, slots=True)
class RenewalResult:
    """Whether a lease renewal succeeded (``False`` means ownership was lost)."""

    renewed: bool


def parse_renewal(result: RpcResult) -> RenewalResult:
    """Parse a ``renew_*_event_lease_v2`` success (must be a boolean)."""
    payload: object = result.payload
    if not isinstance(payload, bool):
        raise _protocol_error(result, "lease renewal RPC must return a boolean")
    return RenewalResult(renewed=payload)


def _protocol_error(result: RpcResult, message: str) -> SupabaseProtocolError:
    """A malformed success: the database may already have committed."""
    return SupabaseProtocolError(
        result.rpc.value,
        message,
        attempts=result.attempts,
        possibly_committed=True,
    )


@dataclass(frozen=True, slots=True)
class CompletePendingOrderResponse:
    """Typed result of ``complete_pending_order_v2``.

    The RPC has two valid variants, selected by the strict boolean
    ``idempotent``:

    - normal (``False``): the first completion of this execution; carries
      ``outcome`` (``filled``/``rejected``), ``status``, ``reason`` and
      ``account_snapshot``;
    - idempotent (``True``): a replayed completion; carries ``status``,
      ``entry_price`` (may be SQL ``null`` for a previously rejected order),
      ``margin``, ``commission`` and ``reject_reason``, and does not promise
      the normal-only fields (its ``status`` may also have progressed since
      the original execution).
    """

    idempotent: bool
    order_id: UUID
    execution_request_id: UUID
    status: str | None = None
    outcome: str | None = None
    reason: str | None = None
    account_snapshot: Mapping[str, JsonValue] | None = None
    entry_price: JsonValue | None = None
    margin: JsonValue | None = None
    commission: JsonValue | None = None
    reject_reason: str | None = None


_NORMAL_OUTCOMES: Final[frozenset[str]] = frozenset({"filled", "rejected"})


def parse_complete_pending_order(result: RpcResult) -> CompletePendingOrderResponse:
    """Parse a ``complete_pending_order_v2`` success into its typed variant."""
    payload: object = result.payload
    if not isinstance(payload, Mapping):
        raise _protocol_error(result, "complete_pending_order_v2 must return a single JSON object")
    row = cast(Mapping[str, JsonValue], payload)

    idempotent = row.get("idempotent")
    if not isinstance(idempotent, bool):
        raise _protocol_error(result, "idempotent must be a boolean")

    order_id = _require_uuid(result, row, "order_id")
    execution_request_id = _require_uuid(result, row, "execution_request_id")
    status = _require_string(result, row, "status")

    if idempotent:
        return CompletePendingOrderResponse(
            idempotent=True,
            order_id=order_id,
            execution_request_id=execution_request_id,
            status=status,
            entry_price=_optional_financial_value(result, row, "entry_price"),
            margin=_require_financial_value(result, row, "margin"),
            commission=_require_financial_value(result, row, "commission"),
            reject_reason=_optional_string(result, row, "reject_reason"),
        )

    outcome = _require_string(result, row, "outcome")
    if outcome not in _NORMAL_OUTCOMES:
        raise _protocol_error(result, "normal outcome must be 'filled' or 'rejected'")
    expected_status = "open" if outcome == "filled" else "rejected"
    if status != expected_status:
        raise _protocol_error(result, f"status {status!r} is inconsistent with outcome {outcome!r}")
    snapshot = row.get("account_snapshot")
    if not isinstance(snapshot, Mapping):
        raise _protocol_error(result, "normal response account_snapshot must be a JSON object")
    return CompletePendingOrderResponse(
        idempotent=False,
        order_id=order_id,
        execution_request_id=execution_request_id,
        status=status,
        outcome=outcome,
        reason=_optional_string(result, row, "reason"),
        account_snapshot=cast(Mapping[str, JsonValue], snapshot),
    )


def _require_uuid(result: RpcResult, row: Mapping[str, JsonValue], key: str) -> UUID:
    value = row.get(key)
    if not isinstance(value, str):
        raise _protocol_error(result, f"{key} must be a UUID string")
    try:
        return UUID(value)
    except ValueError as exc:
        raise _protocol_error(result, f"{key} must be a valid UUID") from exc


def _require_string(result: RpcResult, row: Mapping[str, JsonValue], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        raise _protocol_error(result, f"{key} must be a string")
    return value


def _optional_string(result: RpcResult, row: Mapping[str, JsonValue], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _protocol_error(result, f"{key} must be a string or null")
    return value


def _require_financial_value(
    result: RpcResult, row: Mapping[str, JsonValue], key: str
) -> JsonValue:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise _protocol_error(result, f"{key} must be a JSON number")
    return value


def _optional_financial_value(
    result: RpcResult, row: Mapping[str, JsonValue], key: str
) -> JsonValue | None:
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise _protocol_error(result, f"{key} must be a JSON number or null")
    return value
