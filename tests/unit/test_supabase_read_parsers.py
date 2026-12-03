"""Tests for the typed Supabase row parsers (Phase 5.5).

The parsers turn raw PostgREST rows into domain objects. These tests feed them
row dicts exactly as ``decode_json`` produces them: fractional numbers are
``Decimal``, integers are ``int``, booleans/null/strings are themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    CloseReason,
    Instrument,
    InstrumentKind,
    LiquidationStatus,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from tmtrustmoney_engine.integrations.supabase.contracts import ReadableTable
from tmtrustmoney_engine.integrations.supabase.errors import SupabaseProtocolError
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue
from tmtrustmoney_engine.integrations.supabase.reads import (
    parse_account_row,
    parse_instrument_row,
    parse_order_row,
)
from tmtrustmoney_engine.integrations.supabase.rpc import ReadResult

INSTRUMENTS = ReadableTable.INSTRUMENTS
TRADING_ACCOUNTS = ReadableTable.TRADING_ACCOUNTS
ORDERS = ReadableTable.ORDERS

ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")
ORDER_ID = UUID("44444444-4444-4444-8444-444444444444")
EXECUTION_ID = UUID("55555555-5555-4555-8555-555555555555")
LIQUIDATION_ID = UUID("66666666-6666-4666-8666-666666666666")


def _result(table: ReadableTable, *rows: dict[str, object]) -> ReadResult:
    return ReadResult(
        table=table,
        rows=cast(tuple[Mapping[str, JsonValue], ...], tuple(rows)),
        attempts=3,
        pages=2,
        total_known=len(rows),
    )


def _instrument_row() -> dict[str, object]:
    return {
        "symbol": "XAUUSD",
        "display_name": "Gold",
        "kind": "metal",
        "min_size": Decimal("0.01"),
        "max_size": Decimal("100"),
        "step_size": Decimal("0.01"),
        "price_precision": 2,
        "contract_size": Decimal("100"),
        "enabled": True,
    }


def _account_row() -> dict[str, object]:
    return {
        "account_id": str(ACCOUNT_ID),
        "user_id": str(USER_ID),
        "balance": Decimal("1000.50"),
        "equity": Decimal("1000.50"),
        "floating_pnl": Decimal("0"),
        "used_margin": Decimal("100"),
        "free_margin": Decimal("900.50"),
        "pending_margin": Decimal("0"),
        "margin_level": Decimal("1000.50"),
        "leverage": 100,
        "liquidation_status": "active",
        "is_active": True,
        "liquidated_at": None,
        "liquidation_id": None,
    }


def _order_row() -> dict[str, object]:
    return {
        "id": str(ORDER_ID),
        "account_id": str(ACCOUNT_ID),
        "user_id": str(USER_ID),
        "symbol": "XAUUSD",
        "side": "buy",
        "order_type": "market",
        "size": Decimal("1.5"),
        "status": "open",
        "leverage": 100,
        "margin": Decimal("150"),
        "commission": Decimal("0.50"),
        "pnl": Decimal("0"),
        "version": 1,
        "entry_price": Decimal("1800.25"),
        "pending_price": None,
        "exit_price": None,
        "take_profit": Decimal("1900"),
        "stop_loss": Decimal("1700"),
        "client_request_id": "client-1",
        "execution_request_id": str(EXECUTION_ID),
        "close_reason": None,
        "cancel_reason": None,
        "reject_reason": None,
        "liquidation_id": None,
        "filled_at": "2026-01-01T12:00:00Z",
        "closed_at": None,
    }


# --------------------------------------------------------------------------- #
# Instrument
# --------------------------------------------------------------------------- #


def test_parse_instrument_row_happy_path() -> None:
    instrument = parse_instrument_row(_instrument_row(), 0, _result(INSTRUMENTS, _instrument_row()))

    assert isinstance(instrument, Instrument)
    assert instrument.symbol == "XAUUSD"
    assert instrument.kind is InstrumentKind.METAL
    assert instrument.min_size == Decimal("0.01")
    assert isinstance(instrument.min_size, Decimal)
    assert instrument.price_precision == 2
    assert instrument.enabled is True


def test_parse_instrument_row_unknown_kind_is_protocol_error() -> None:
    row = _instrument_row()
    row["kind"] = "forwards"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_instrument_row(row, 0, _result(INSTRUMENTS, row))
    assert "kind" in str(excinfo.value)
    assert excinfo.value.possibly_committed is False


def test_parse_instrument_row_float_price_precision_is_protocol_error() -> None:
    row = _instrument_row()
    row["price_precision"] = 2.0
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_instrument_row(row, 0, _result(INSTRUMENTS, row))
    assert "price_precision" in str(excinfo.value)


def test_parse_instrument_row_missing_symbol_is_protocol_error() -> None:
    row = _instrument_row()
    del row["symbol"]
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_instrument_row(row, 0, _result(INSTRUMENTS, row))
    assert "symbol" in str(excinfo.value)


def test_parse_instrument_row_domain_rule_is_protocol_error() -> None:
    row = _instrument_row()
    row["min_size"] = Decimal("200")
    row["max_size"] = Decimal("100")
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_instrument_row(row, 0, _result(INSTRUMENTS, row))
    assert "min_size" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Account
# --------------------------------------------------------------------------- #


def test_parse_account_row_happy_path() -> None:
    account = parse_account_row(_account_row(), 0, _result(TRADING_ACCOUNTS, _account_row()))

    assert account.account_id == ACCOUNT_ID
    assert account.user_id == USER_ID
    assert account.leverage == 100
    assert account.liquidation_status is LiquidationStatus.ACTIVE
    assert account.is_active is True
    assert account.liquidated_at is None
    assert account.liquidation_id is None
    assert account.snapshot.balance == Decimal("1000.50")
    assert account.snapshot.margin_level == Decimal("1000.50")


def test_parse_account_row_accepts_aliased_primary_key_field() -> None:
    # PostgREST alias `account_id:id` returns the `id` PK under the
    # `account_id` key; the parser must not depend on a raw `id` column.
    row = _account_row()
    assert "id" not in row
    account = parse_account_row(row, 0, _result(TRADING_ACCOUNTS, row))
    assert account.account_id == ACCOUNT_ID


def test_parse_account_row_liquidated_fields() -> None:
    row = _account_row()
    row["liquidation_status"] = "liquidated"
    row["is_active"] = False
    row["liquidated_at"] = "2026-06-01T08:00:00+00:00"
    row["liquidation_id"] = str(LIQUIDATION_ID)

    account = parse_account_row(row, 0, _result(TRADING_ACCOUNTS, row))

    assert account.liquidation_status is LiquidationStatus.LIQUIDATED
    assert account.is_active is False
    assert account.liquidated_at == datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
    assert account.liquidation_id == LIQUIDATION_ID


def test_parse_account_row_naive_timestamp_is_protocol_error() -> None:
    row = _account_row()
    row["liquidated_at"] = "2026-06-01T08:00:00"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_account_row(row, 0, _result(TRADING_ACCOUNTS, row))
    assert "liquidated_at" in str(excinfo.value)


def test_parse_account_row_unknown_liquidation_status_is_protocol_error() -> None:
    row = _account_row()
    row["liquidation_status"] = "pending"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_account_row(row, 0, _result(TRADING_ACCOUNTS, row))
    assert "liquidation_status" in str(excinfo.value)


def test_parse_account_row_negative_used_margin_is_protocol_error() -> None:
    row = _account_row()
    row["used_margin"] = Decimal("-5")
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_account_row(row, 0, _result(TRADING_ACCOUNTS, row))
    assert "used_margin" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Order
# --------------------------------------------------------------------------- #


def test_parse_order_row_happy_path() -> None:
    order = parse_order_row(_order_row(), 0, _result(ORDERS, _order_row()))

    assert isinstance(order, Order)
    assert order.id == ORDER_ID
    assert order.account_id == ACCOUNT_ID
    assert order.side is OrderSide.BUY
    assert order.order_type is OrderType.MARKET
    assert order.status is OrderStatus.OPEN
    assert order.size == Decimal("1.5")
    assert order.entry_price == Decimal("1800.25")
    assert order.execution_request_id == EXECUTION_ID
    assert order.filled_at == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert order.close_reason is None


def test_parse_order_row_closed_with_reason() -> None:
    row = _order_row()
    row["status"] = "closed"
    row["close_reason"] = "take_profit"
    row["exit_price"] = Decimal("1900.50")
    row["closed_at"] = "2026-02-01T10:00:00Z"
    row["pnl"] = Decimal("15.25")

    order = parse_order_row(row, 0, _result(ORDERS, row))

    assert order.status is OrderStatus.CLOSED
    assert order.close_reason is CloseReason.TAKE_PROFIT
    assert order.exit_price == Decimal("1900.50")
    assert order.pnl == Decimal("15.25")
    assert order.closed_at == datetime(2026, 2, 1, 10, 0, tzinfo=UTC)


def test_parse_order_row_unknown_side_is_protocol_error() -> None:
    row = _order_row()
    row["side"] = "short"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_order_row(row, 0, _result(ORDERS, row))
    assert "side" in str(excinfo.value)


def test_parse_order_row_invalid_uuid_is_protocol_error() -> None:
    row = _order_row()
    row["account_id"] = "not-a-uuid"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_order_row(row, 0, _result(ORDERS, row))
    assert "account_id" in str(excinfo.value)


def test_parse_order_row_non_positive_size_is_protocol_error() -> None:
    row = _order_row()
    row["size"] = Decimal("0")
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_order_row(row, 0, _result(ORDERS, row))
    assert "size" in str(excinfo.value)


def test_parse_order_row_float_size_is_protocol_error() -> None:
    row = _order_row()
    row["size"] = 1.5
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_order_row(row, 0, _result(ORDERS, row))
    assert "size" in str(excinfo.value)


def test_parse_order_row_unknown_close_reason_is_protocol_error() -> None:
    row = _order_row()
    row["close_reason"] = "panic"
    with pytest.raises(SupabaseProtocolError) as excinfo:
        parse_order_row(row, 0, _result(ORDERS, row))
    assert "close_reason" in str(excinfo.value)
