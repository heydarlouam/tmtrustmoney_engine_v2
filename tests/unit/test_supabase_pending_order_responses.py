"""Tests for the ``complete_pending_order_v2`` response parser (Phase 5.4B).

This RPC has its own SQL contract and two response variants (normal and
idempotent), so it is intentionally kept out of the generic 12-RPC event
response test group.
"""

from __future__ import annotations

from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest

from tmtrustmoney_engine.integrations.supabase.contracts import RpcName
from tmtrustmoney_engine.integrations.supabase.errors import SupabaseProtocolError
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue
from tmtrustmoney_engine.integrations.supabase.responses import (
    parse_complete_pending_order,
)
from tmtrustmoney_engine.integrations.supabase.rpc import RpcResult

ORDER_ID = UUID("22222222-2222-4222-8222-222222222222")
EXECUTION_REQUEST_ID = UUID("55555555-5555-4555-8555-555555555555")


def _snapshot() -> dict[str, JsonValue]:
    return {
        "balance": Decimal("10000.00"),
        "equity": Decimal("9500.25"),
        "floating_pnl": Decimal("-499.75"),
        "used_margin": Decimal("2000.00"),
        "free_margin": Decimal("7500.25"),
        "pending_margin": Decimal("0.00"),
        "margin_level": Decimal("475.0125"),
    }


def _result(payload: object) -> RpcResult:
    return RpcResult(
        rpc=RpcName.COMPLETE_PENDING_ORDER,
        payload=cast(JsonValue, payload),
        attempts=1,
    )


# --------------------------------------------------------------------------- #
# Valid normal variant
# --------------------------------------------------------------------------- #


def test_normal_filled_response_parses() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": False,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "outcome": "filled",
                "status": "open",
                "reason": None,
                "account_snapshot": _snapshot(),
            }
        )
    )

    assert parsed.idempotent is False
    assert parsed.order_id == ORDER_ID
    assert parsed.execution_request_id == EXECUTION_REQUEST_ID
    assert parsed.outcome == "filled"
    assert parsed.status == "open"
    assert parsed.reason is None
    assert parsed.account_snapshot == _snapshot()
    assert parsed.entry_price is None
    assert parsed.margin is None
    assert parsed.commission is None
    assert parsed.reject_reason is None


def test_normal_rejected_response_parses() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": False,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "outcome": "rejected",
                "status": "rejected",
                "reason": "margin insufficient",
                "account_snapshot": _snapshot(),
            }
        )
    )

    assert parsed.idempotent is False
    assert parsed.outcome == "rejected"
    assert parsed.status == "rejected"
    assert parsed.reason == "margin insufficient"


def test_normal_response_preserves_decimal_snapshot_values() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": False,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "outcome": "filled",
                "status": "open",
                "reason": None,
                "account_snapshot": _snapshot(),
            }
        )
    )
    assert parsed.account_snapshot is not None
    assert parsed.account_snapshot["margin_level"] == Decimal("475.0125")
    assert parsed.account_snapshot["balance"] == Decimal("10000.00")


# --------------------------------------------------------------------------- #
# Valid idempotent variant
# --------------------------------------------------------------------------- #


def test_idempotent_response_parses_without_normal_fields() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": True,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "status": "filled",
                "entry_price": Decimal("65000.50"),
                "margin": Decimal("2000.00"),
                "commission": Decimal("1.50"),
                "reject_reason": None,
            }
        )
    )

    assert parsed.idempotent is True
    assert parsed.order_id == ORDER_ID
    assert parsed.execution_request_id == EXECUTION_REQUEST_ID
    assert parsed.status == "filled"
    assert parsed.entry_price == Decimal("65000.50")
    assert parsed.margin == Decimal("2000.00")
    assert parsed.commission == Decimal("1.50")
    assert parsed.reject_reason is None
    assert parsed.outcome is None
    assert parsed.reason is None
    assert parsed.account_snapshot is None


def test_idempotent_response_allows_a_progressed_status() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": True,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "status": "closed",
                "entry_price": Decimal("65000"),
                "margin": Decimal("0"),
                "commission": Decimal("0"),
                "reject_reason": None,
            }
        )
    )
    assert parsed.status == "closed"


def test_idempotent_rejected_response_allows_null_entry_price() -> None:
    parsed = parse_complete_pending_order(
        _result(
            {
                "idempotent": True,
                "order_id": str(ORDER_ID),
                "execution_request_id": str(EXECUTION_REQUEST_ID),
                "status": "rejected",
                "entry_price": None,
                "margin": Decimal("0"),
                "commission": Decimal("0"),
                "reject_reason": "margin insufficient",
            }
        )
    )

    assert parsed.idempotent is True
    assert parsed.status == "rejected"
    assert parsed.entry_price is None
    assert parsed.margin == Decimal("0")
    assert parsed.commission == Decimal("0")
    assert parsed.reject_reason == "margin insufficient"


@pytest.mark.parametrize("field", ["margin", "commission"])
def test_idempotent_response_rejects_null_financial_values(field: str) -> None:
    payload: dict[str, object] = {
        "idempotent": True,
        "order_id": str(ORDER_ID),
        "execution_request_id": str(EXECUTION_REQUEST_ID),
        "status": "open",
        "entry_price": None,
        "margin": Decimal("2000.00"),
        "commission": Decimal("1.50"),
        "reject_reason": None,
    }
    payload[field] = None

    with pytest.raises(SupabaseProtocolError):
        parse_complete_pending_order(_result(payload))


# --------------------------------------------------------------------------- #
# Malformed responses always raise a protocol error, possibly_committed=True
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        None,
        1,
        "x",
        True,
        [{"idempotent": False}],
        # Missing required top-level fields.
        {"idempotent": True},
        {"idempotent": False, "order_id": str(ORDER_ID)},
        # Missing / invalid idempotent marker.
        {
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
        },
        {
            "idempotent": "yes",
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
        },
        # Invalid UUIDs.
        {
            "idempotent": False,
            "order_id": "not-a-uuid",
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "outcome": "filled",
            "reason": None,
            "account_snapshot": _snapshot(),
        },
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": 1234,
            "status": "open",
            "outcome": "filled",
            "reason": None,
            "account_snapshot": _snapshot(),
        },
        # Invalid normal outcome.
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "outcome": "partial",
            "reason": None,
            "account_snapshot": _snapshot(),
        },
        # Inconsistent normal outcome/status.
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "rejected",
            "outcome": "filled",
            "reason": None,
            "account_snapshot": _snapshot(),
        },
        # Missing normal-only fields.
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "reason": None,
            "account_snapshot": _snapshot(),
        },
        # Non-object account_snapshot in a normal response.
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "outcome": "filled",
            "reason": None,
            "account_snapshot": [],
        },
        {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "outcome": "filled",
            "reason": None,
            "account_snapshot": 3,
        },
        # Missing idempotent-only fields.
        {
            "idempotent": True,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "entry_price": Decimal("65000.50"),
            "margin": Decimal("2000.00"),
        },
        # Incorrect field types.
        {
            "idempotent": True,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "entry_price": "65000.50",
            "margin": Decimal("2000.00"),
            "commission": Decimal("1.50"),
            "reject_reason": None,
        },
        {
            "idempotent": True,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "entry_price": Decimal("65000.50"),
            "margin": True,
            "commission": Decimal("1.50"),
            "reject_reason": None,
        },
    ],
)
def test_malformed_complete_pending_order_responses_raise_protocol_error(
    payload: object,
) -> None:
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_complete_pending_order(_result(payload))
    assert excinfo.value.attempts == 1
    assert excinfo.value.possibly_committed is True


@pytest.mark.parametrize(
    ("variant", "field", "value"),
    [
        ("normal", "status", 1),
        ("normal", "status", None),
        ("normal", "outcome", ["filled"]),
        ("normal", "reason", 5),
        ("idempotent", "status", 1),
        ("idempotent", "entry_price", "65000.50"),
        ("idempotent", "margin", True),
        ("idempotent", "reject_reason", 5),
    ],
)
def test_complete_pending_order_response_rejects_incorrect_field_types(
    variant: str, field: str, value: object
) -> None:
    if variant == "normal":
        payload: dict[str, object] = {
            "idempotent": False,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "outcome": "filled",
            "status": "open",
            "reason": None,
            "account_snapshot": _snapshot(),
        }
    else:
        payload = {
            "idempotent": True,
            "order_id": str(ORDER_ID),
            "execution_request_id": str(EXECUTION_REQUEST_ID),
            "status": "open",
            "entry_price": Decimal("65000.50"),
            "margin": Decimal("2000.00"),
            "commission": Decimal("1.50"),
            "reject_reason": None,
        }
    payload[field] = value
    with pytest.raises(SupabaseProtocolError):
        parse_complete_pending_order(_result(payload))
