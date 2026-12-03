"""Unit tests for the domain ``Order`` model and its enums."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    CloseReason,
    DomainValidationError,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)

ORDER_ID = UUID("11111111-1111-4111-8111-111111111111")
ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
USER_ID = UUID("33333333-3333-4333-8333-333333333333")
EXECUTION_REQUEST_ID = UUID("44444444-4444-4444-8444-444444444444")
LIQUIDATION_ID = UUID("55555555-5555-4555-8555-555555555555")

_OPTIONAL_PRICE_FIELDS = (
    "entry_price",
    "pending_price",
    "exit_price",
    "take_profit",
    "stop_loss",
)


def _order(**overrides: object) -> Order:
    values: dict[str, object] = {
        "id": ORDER_ID,
        "account_id": ACCOUNT_ID,
        "user_id": USER_ID,
        "symbol": "XAUUSD",
        "side": OrderSide.BUY,
        "order_type": OrderType.MARKET,
        "size": Decimal("0.25"),
        "status": OrderStatus.PENDING,
        "leverage": 100,
        "margin": Decimal("2500.00"),
        "commission": Decimal("12.50"),
        "pnl": Decimal("0.00"),
        "version": 1,
        "entry_price": Decimal("65000.00"),
        "pending_price": None,
        "take_profit": Decimal("70000.00"),
        "stop_loss": Decimal("60000.00"),
    }
    values.update(overrides)
    return Order(**values)  # type: ignore[arg-type]


def test_order_constructs_with_all_fields() -> None:
    order = _order()

    assert order.id == ORDER_ID
    assert order.account_id == ACCOUNT_ID
    assert order.user_id == USER_ID
    assert order.symbol == "XAUUSD"
    assert order.side is OrderSide.BUY
    assert order.order_type is OrderType.MARKET
    assert order.size == Decimal("0.25")
    assert order.status is OrderStatus.PENDING
    assert order.leverage == 100
    assert isinstance(order.leverage, int)
    assert order.margin == Decimal("2500.00")
    assert order.commission == Decimal("12.50")
    assert order.pnl == Decimal("0.00")
    assert order.version == 1
    assert order.entry_price == Decimal("65000.00")
    assert order.pending_price is None
    assert order.take_profit == Decimal("70000.00")
    assert order.stop_loss == Decimal("60000.00")
    assert order.client_request_id is None
    assert order.execution_request_id is None
    assert order.close_reason is None
    assert order.cancel_reason is None
    assert order.reject_reason is None
    assert order.liquidation_id is None
    assert order.filled_at is None
    assert order.closed_at is None


def test_order_optional_fields_default_to_none() -> None:
    order = Order(
        id=ORDER_ID,
        account_id=ACCOUNT_ID,
        user_id=USER_ID,
        symbol="XAUUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        size=Decimal("0.25"),
        status=OrderStatus.PENDING,
        leverage=100,
        margin=Decimal("2500.00"),
        commission=Decimal("12.50"),
        pnl=Decimal("0.00"),
        version=1,
    )

    for field in (
        *_OPTIONAL_PRICE_FIELDS,
        "client_request_id",
        "execution_request_id",
        "close_reason",
        "cancel_reason",
        "reject_reason",
        "liquidation_id",
        "filled_at",
        "closed_at",
    ):
        assert getattr(order, field) is None


def test_order_enums_expose_the_sql_evidenced_vocabulary() -> None:
    assert [side.value for side in OrderSide] == ["buy", "sell"]
    assert [kind.value for kind in OrderType] == ["market", "limit", "stop"]
    assert [status.value for status in OrderStatus] == [
        "open",
        "pending",
        "rejected",
        "cancelled",
        "closed",
    ]
    assert [reason.value for reason in CloseReason] == [
        "manual",
        "take_profit",
        "stop_loss",
        "liquidation",
    ]


@pytest.mark.parametrize("bad", ["buy", None, 1, True])
def test_order_rejects_non_enum_side(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="side"):
        _order(side=bad)


@pytest.mark.parametrize("bad", ["market", None, 1, False])
def test_order_rejects_non_enum_order_type(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="order_type"):
        _order(order_type=bad)


@pytest.mark.parametrize("bad", ["open", None, 1, True])
def test_order_rejects_non_enum_status(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="status"):
        _order(status=bad)


@pytest.mark.parametrize("bad", [True, False, Decimal("100"), 100.5, "100", None])
def test_order_rejects_non_integer_or_bool_leverage(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="leverage"):
        _order(leverage=bad)


@pytest.mark.parametrize("bad", [0, -1, -100])
def test_order_rejects_non_positive_leverage(bad: int) -> None:
    with pytest.raises(DomainValidationError, match="leverage"):
        _order(leverage=bad)


def test_order_accepts_positive_integer_leverage() -> None:
    assert _order(leverage=1).leverage == 1
    assert _order(leverage=500).leverage == 500


@pytest.mark.parametrize("field", ["size", "margin", "commission", "pnl"])
@pytest.mark.parametrize("bad", [True, False, 1, 1.5, "1.5"])
def test_order_decimal_fields_reject_non_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", ["size", "margin", "commission", "pnl"])
@pytest.mark.parametrize(
    "bad",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_order_decimal_fields_reject_non_finite(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("bad", [Decimal("0"), Decimal("-0.01")])
def test_order_size_must_be_positive(bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match="size"):
        _order(size=bad)


@pytest.mark.parametrize("field", ["margin", "commission"])
@pytest.mark.parametrize("bad", [Decimal("-0.01"), Decimal("-100")])
def test_order_margin_and_commission_must_be_non_negative(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", ["margin", "commission"])
def test_order_margin_and_commission_accept_zero(field: str) -> None:
    assert getattr(_order(**{field: Decimal("0")}), field) == Decimal("0")


def test_order_accepts_negative_pnl() -> None:
    order = _order(pnl=Decimal("-123.45"))
    assert order.pnl == Decimal("-123.45")


@pytest.mark.parametrize("field", _OPTIONAL_PRICE_FIELDS)
@pytest.mark.parametrize("bad", [True, 1, 1.5, "65000", Decimal("NaN")])
def test_order_optional_prices_reject_non_finite_or_non_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", _OPTIONAL_PRICE_FIELDS)
@pytest.mark.parametrize("bad", [Decimal("0"), Decimal("-1")])
def test_order_optional_prices_must_be_positive_when_present(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("bad", [None, 123, b"XAUUSD", ["XAUUSD"], "", "   "])
def test_order_rejects_invalid_symbol(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="symbol"):
        _order(symbol=bad)


def test_order_client_request_id_is_nullable() -> None:
    assert _order(client_request_id=None).client_request_id is None


@pytest.mark.parametrize("bad", ["", "   ", 42, ["client-1"], {"id": "x"}])
def test_order_rejects_invalid_client_request_id_when_present(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="client_request_id"):
        _order(client_request_id=bad)


@pytest.mark.parametrize(
    "field",
    ["id", "account_id", "user_id", "execution_request_id", "liquidation_id"],
)
@pytest.mark.parametrize("bad", ["11111111-1111-4111-8111-111111111111", 1])
def test_order_uuid_fields_reject_non_uuid(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("bad", [True, False, 1.5, "1", None])
def test_order_rejects_non_integer_or_bool_version(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="version"):
        _order(version=bad)


@pytest.mark.parametrize("good", [1, 100])
def test_order_accepts_positive_integer_version(good: int) -> None:
    assert _order(version=good).version == good


@pytest.mark.parametrize("bad", [0, -1, -500])
def test_order_rejects_zero_or_negative_version(bad: int) -> None:
    with pytest.raises(DomainValidationError, match="version"):
        _order(version=bad)


@pytest.mark.parametrize("bad", ["manual", 1, True])
def test_order_rejects_non_enum_close_reason(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="close_reason"):
        _order(close_reason=bad)


def test_order_accepts_confirmed_close_reasons() -> None:
    for reason in CloseReason:
        assert _order(close_reason=reason).close_reason is reason


@pytest.mark.parametrize("field", ["cancel_reason", "reject_reason"])
@pytest.mark.parametrize("bad", ["", "   ", 42])
def test_order_rejects_invalid_reason_strings(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", ["filled_at", "closed_at"])
@pytest.mark.parametrize("bad", [datetime(2026, 1, 1), "2026-01-01T00:00:00Z", 0])
def test_order_rejects_non_aware_datetimes(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


def test_order_normalises_aware_datetimes_to_utc() -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)
    order = _order(filled_at=aware, closed_at=aware)
    assert order.filled_at == aware
    assert order.closed_at == aware


@pytest.mark.parametrize("field", ["filled_at", "closed_at"])
def test_order_timestamps_are_nullable(field: str) -> None:
    assert getattr(_order(), field) is None


def test_order_missing_required_field_raises_typeerror() -> None:
    with pytest.raises(TypeError):
        Order(  # type: ignore[call-arg]
            id=ORDER_ID,
            symbol="XAUUSD",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            status=OrderStatus.PENDING,
            leverage=100,
            margin=Decimal("2500.00"),
            commission=Decimal("12.50"),
            pnl=Decimal("0.00"),
            version=1,
        )  # account_id omitted


def test_order_is_frozen() -> None:
    order = _order()

    with pytest.raises(dataclasses.FrozenInstanceError):
        order.size = Decimal("1")  # type: ignore[misc]


def test_order_equality_and_hash() -> None:
    first = _order()
    second = _order()
    different = _order(status=OrderStatus.OPEN)

    assert first == second
    assert hash(first) == hash(second)
    assert {first: "x"}[second] == "x"
    assert first != different
