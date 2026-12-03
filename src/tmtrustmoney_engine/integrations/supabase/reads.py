"""Typed read parsers for the confirmed Supabase tables (Phase 5.5).

``SupabaseClient.read_table`` returns raw PostgREST rows; this module is the
single place that turns them into the Phase 5.1 domain objects, so the rest of
the engine never sees untyped JSON.

Rules (mirroring the RPC boundary, D-016/D-019):

- reads are read-only and service-role; they never commit, so every failure is
  a ``SupabaseProtocolError`` with ``possibly_committed=False``;
- every money, price and quantity is ``Decimal`` — never ``float`` — and an
  integral JSON number is converted to ``Decimal`` explicitly (D-019);
- ``UUID`` columns are canonical text and ``timestamptz`` columns ISO-8601
  strings; an aware timestamp is normalised to UTC, a naive one is a protocol
  failure;
- the strict per-type shape and confirmed CHECK constraints are enforced by the
  domain dataclasses; a row the domain rejects is a ``SupabaseProtocolError``
  naming the row and the cause;
- the parser reads exactly the keys registered in :data:`TABLE_PROJECTIONS`.

A multi-table load (``app/account_state_loader.py``) is *not* one atomic
database snapshot: each table is read independently, so a bundle reflects three
separate read timestamps. Callers must treat loaded state as derived and
disposable and reconcile it with Supabase before relying on it (D-027/D-030).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import cast
from uuid import UUID

from tmtrustmoney_engine.domain.models import (
    Account,
    AccountSnapshot,
    CloseReason,
    DomainValidationError,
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
from tmtrustmoney_engine.integrations.supabase.rpc import ReadResult, SupabaseClient

_JSON_INT_TYPES = (int, Decimal)


def _bad_row(result: ReadResult, index: int, message: str) -> SupabaseProtocolError:
    return SupabaseProtocolError(
        result.table.value,
        f"{result.table.value} row {index}: {message}",
        attempts=result.attempts,
        possibly_committed=False,
    )


def _decimal(value: object, result: ReadResult, index: int, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, _JSON_INT_TYPES):
        raise _bad_row(result, index, f"{field} must be numeric")
    if isinstance(value, Decimal):
        return value
    return Decimal(value)


def _optional_decimal(value: object, result: ReadResult, index: int, field: str) -> Decimal | None:
    if value is None:
        return None
    return _decimal(value, result, index, field)


def _int(value: object, result: ReadResult, index: int, field: str) -> int:
    if isinstance(value, bool):
        raise _bad_row(result, index, f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    raise _bad_row(result, index, f"{field} must be an integer")


def _bool(value: object, result: ReadResult, index: int, field: str) -> bool:
    if not isinstance(value, bool):
        raise _bad_row(result, index, f"{field} must be a boolean")
    return value


def _str(value: object, result: ReadResult, index: int, field: str) -> str:
    if not isinstance(value, str):
        raise _bad_row(result, index, f"{field} must be a string")
    return value


def _optional_str(value: object, result: ReadResult, index: int, field: str) -> str | None:
    if value is None:
        return None
    return _str(value, result, index, field)


def _uuid(value: object, result: ReadResult, index: int, field: str) -> UUID:
    if not isinstance(value, str):
        raise _bad_row(result, index, f"{field} must be a UUID string")
    try:
        return UUID(value)
    except ValueError:
        raise _bad_row(result, index, f"{field} is not a valid UUID") from None


def _optional_uuid(value: object, result: ReadResult, index: int, field: str) -> UUID | None:
    if value is None:
        return None
    return _uuid(value, result, index, field)


def _datetime(value: object, result: ReadResult, index: int, field: str) -> datetime:
    if not isinstance(value, str):
        raise _bad_row(result, index, f"{field} must be an ISO-8601 timestamp")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise _bad_row(result, index, f"{field} is not an ISO-8601 timestamp") from None
    if parsed.tzinfo is None:
        raise _bad_row(result, index, f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def _optional_datetime(
    value: object, result: ReadResult, index: int, field: str
) -> datetime | None:
    if value is None:
        return None
    return _datetime(value, result, index, field)


def _enum(
    enum_type: type[StrEnum],
    value: object,
    result: ReadResult,
    index: int,
    field: str,
) -> object:
    text = _str(value, result, index, field)
    try:
        return enum_type(text)
    except (ValueError, TypeError):
        raise _bad_row(result, index, f"{field} has an unknown value: {text!r}") from None


def _expect_mapping(row: object, result: ReadResult, index: int) -> dict[str, object]:
    if not isinstance(row, dict):
        raise _bad_row(result, index, "expected a row object")
    return row


def _cell_str(values: dict[str, object], field: str, result: ReadResult, index: int) -> str:
    return _str(values.get(field), result, index, field)


def _cell_optional_str(
    values: dict[str, object], field: str, result: ReadResult, index: int
) -> str | None:
    return _optional_str(values.get(field), result, index, field)


def _cell_decimal(values: dict[str, object], field: str, result: ReadResult, index: int) -> Decimal:
    return _decimal(values.get(field), result, index, field)


def _cell_optional_decimal(
    values: dict[str, object], field: str, result: ReadResult, index: int
) -> Decimal | None:
    return _optional_decimal(values.get(field), result, index, field)


def _cell_int(values: dict[str, object], field: str, result: ReadResult, index: int) -> int:
    return _int(values.get(field), result, index, field)


def _cell_bool(values: dict[str, object], field: str, result: ReadResult, index: int) -> bool:
    return _bool(values.get(field), result, index, field)


def _cell_uuid(values: dict[str, object], field: str, result: ReadResult, index: int) -> UUID:
    return _uuid(values.get(field), result, index, field)


def _cell_optional_uuid(
    values: dict[str, object], field: str, result: ReadResult, index: int
) -> UUID | None:
    return _optional_uuid(values.get(field), result, index, field)


def _cell_datetime(
    values: dict[str, object], field: str, result: ReadResult, index: int
) -> datetime:
    return _datetime(values.get(field), result, index, field)


def _cell_optional_datetime(
    values: dict[str, object], field: str, result: ReadResult, index: int
) -> datetime | None:
    return _optional_datetime(values.get(field), result, index, field)


def _cell_enum(
    enum_type: type[StrEnum],
    values: dict[str, object],
    field: str,
    result: ReadResult,
    index: int,
) -> object:
    return _enum(enum_type, values.get(field), result, index, field)


def parse_instrument_row(row: object, index: int, result: ReadResult) -> Instrument:
    """Parse one ``instruments`` row into an :class:`Instrument`."""
    values = _expect_mapping(row, result, index)
    try:
        return Instrument(
            symbol=_cell_str(values, "symbol", result, index),
            display_name=_cell_str(values, "display_name", result, index),
            kind=cast(InstrumentKind, _cell_enum(InstrumentKind, values, "kind", result, index)),
            min_size=_cell_decimal(values, "min_size", result, index),
            max_size=_cell_decimal(values, "max_size", result, index),
            step_size=_cell_decimal(values, "step_size", result, index),
            price_precision=_cell_int(values, "price_precision", result, index),
            contract_size=_cell_decimal(values, "contract_size", result, index),
            enabled=_cell_bool(values, "enabled", result, index),
        )
    except DomainValidationError as exc:
        raise _bad_row(result, index, str(exc)) from exc


def parse_account_row(row: object, index: int, result: ReadResult) -> Account:
    """Parse one ``trading_accounts`` row into an :class:`Account`."""
    values = _expect_mapping(row, result, index)
    try:
        snapshot = AccountSnapshot(
            balance=_cell_decimal(values, "balance", result, index),
            equity=_cell_decimal(values, "equity", result, index),
            floating_pnl=_cell_decimal(values, "floating_pnl", result, index),
            used_margin=_cell_decimal(values, "used_margin", result, index),
            free_margin=_cell_decimal(values, "free_margin", result, index),
            pending_margin=_cell_decimal(values, "pending_margin", result, index),
            margin_level=_cell_optional_decimal(values, "margin_level", result, index),
        )
        return Account(
            account_id=_cell_uuid(values, "account_id", result, index),
            user_id=_cell_uuid(values, "user_id", result, index),
            snapshot=snapshot,
            leverage=_cell_int(values, "leverage", result, index),
            liquidation_status=cast(
                LiquidationStatus,
                _cell_enum(LiquidationStatus, values, "liquidation_status", result, index),
            ),
            is_active=_cell_bool(values, "is_active", result, index),
            liquidated_at=_cell_optional_datetime(values, "liquidated_at", result, index),
            liquidation_id=_cell_optional_uuid(values, "liquidation_id", result, index),
        )
    except DomainValidationError as exc:
        raise _bad_row(result, index, str(exc)) from exc


# --reads-part-b--


def parse_order_row(row: object, index: int, result: ReadResult) -> Order:
    """Parse one ``orders`` row into an :class:`Order`."""
    values = _expect_mapping(row, result, index)
    try:
        return Order(
            id=_cell_uuid(values, "id", result, index),
            account_id=_cell_uuid(values, "account_id", result, index),
            user_id=_cell_uuid(values, "user_id", result, index),
            symbol=_cell_str(values, "symbol", result, index),
            side=cast(OrderSide, _cell_enum(OrderSide, values, "side", result, index)),
            order_type=cast(OrderType, _cell_enum(OrderType, values, "order_type", result, index)),
            size=_cell_decimal(values, "size", result, index),
            status=cast(OrderStatus, _cell_enum(OrderStatus, values, "status", result, index)),
            leverage=_cell_int(values, "leverage", result, index),
            margin=_cell_decimal(values, "margin", result, index),
            commission=_cell_decimal(values, "commission", result, index),
            pnl=_cell_decimal(values, "pnl", result, index),
            version=_cell_int(values, "version", result, index),
            entry_price=_cell_optional_decimal(values, "entry_price", result, index),
            pending_price=_cell_optional_decimal(values, "pending_price", result, index),
            exit_price=_cell_optional_decimal(values, "exit_price", result, index),
            take_profit=_cell_optional_decimal(values, "take_profit", result, index),
            stop_loss=_cell_optional_decimal(values, "stop_loss", result, index),
            client_request_id=_cell_optional_str(values, "client_request_id", result, index),
            execution_request_id=_cell_optional_uuid(values, "execution_request_id", result, index),
            close_reason=(
                None
                if values.get("close_reason") is None
                else cast(
                    CloseReason,
                    _cell_enum(CloseReason, values, "close_reason", result, index),
                )
            ),
            cancel_reason=_cell_optional_str(values, "cancel_reason", result, index),
            reject_reason=_cell_optional_str(values, "reject_reason", result, index),
            liquidation_id=_cell_optional_uuid(values, "liquidation_id", result, index),
            filled_at=_cell_optional_datetime(values, "filled_at", result, index),
            closed_at=_cell_optional_datetime(values, "closed_at", result, index),
        )
    except DomainValidationError as exc:
        raise _bad_row(result, index, str(exc)) from exc


def _read_kwargs(page_size: int | None, max_rows: int | None) -> dict[str, int]:
    kwargs: dict[str, int] = {}
    if page_size is not None:
        kwargs["page_size"] = page_size
    if max_rows is not None:
        kwargs["max_rows"] = max_rows
    return kwargs


async def load_instruments(
    client: SupabaseClient,
    *,
    page_size: int | None = None,
    max_rows: int | None = None,
) -> tuple[Instrument, ...]:
    """Read every ``instruments`` row and parse it into ``Instrument`` objects."""
    result = await client.read_table(ReadableTable.INSTRUMENTS, **_read_kwargs(page_size, max_rows))
    return tuple(parse_instrument_row(row, index, result) for index, row in enumerate(result.rows))


async def load_trading_accounts(
    client: SupabaseClient,
    *,
    page_size: int | None = None,
    max_rows: int | None = None,
) -> tuple[Account, ...]:
    """Read every ``trading_accounts`` row and parse it into ``Account`` objects."""
    result = await client.read_table(
        ReadableTable.TRADING_ACCOUNTS, **_read_kwargs(page_size, max_rows)
    )
    return tuple(parse_account_row(row, index, result) for index, row in enumerate(result.rows))


async def load_orders(
    client: SupabaseClient,
    *,
    page_size: int | None = None,
    max_rows: int | None = None,
) -> tuple[Order, ...]:
    """Read every ``orders`` row and parse it into ``Order`` objects."""
    result = await client.read_table(ReadableTable.ORDERS, **_read_kwargs(page_size, max_rows))
    return tuple(parse_order_row(row, index, result) for index, row in enumerate(result.rows))
