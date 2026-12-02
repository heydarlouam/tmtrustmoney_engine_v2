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
from typing import cast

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
