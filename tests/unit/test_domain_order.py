"""Unit tests for the domain ``Order`` model and its enums."""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from uuid import UUID

import pytest

from tmtrustmoney_engine.domain.models import (
    DomainValidationError,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)

ORDER_ID = UUID("11111111-1111-4111-8111-111111111111")
_NUMERIC_FIELDS = ("size", "leverage", "margin", "commission")
_OPTIONAL_PRICE_FIELDS = ("entry_price", "pending_price", "take_profit", "stop_loss")


def _order(**overrides: object) -> Order:
    values: dict[str, object] = {
        "id": ORDER_ID,
        "symbol": "XAUUSD",
        "side": OrderSide.BUY,
        "order_type": OrderType.MARKET,
        "size": Decimal("0.25"),
        "status": OrderStatus.PENDING,
        "leverage": Decimal("100"),
        "margin": Decimal("2500.00"),
        "commission": Decimal("12.50"),
        "client_request_id": "client-1",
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
    assert order.symbol == "XAUUSD"
    assert order.side is OrderSide.BUY
    assert order.order_type is OrderType.MARKET
    assert order.size == Decimal("0.25")
    assert order.status is OrderStatus.PENDING
    assert order.leverage == Decimal("100")
    assert order.margin == Decimal("2500.00")
    assert order.commission == Decimal("12.50")
    assert order.client_request_id == "client-1"
    assert order.entry_price == Decimal("65000.00")
    assert order.pending_price is None
    assert order.take_profit == Decimal("70000.00")
    assert order.stop_loss == Decimal("60000.00")


def test_order_optional_prices_default_to_none() -> None:
    order = Order(
        id=ORDER_ID,
        symbol="XAUUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        size=Decimal("0.25"),
        status=OrderStatus.PENDING,
        leverage=Decimal("100"),
        margin=Decimal("2500.00"),
        commission=Decimal("12.50"),
        client_request_id="client-1",
    )

    for field in _OPTIONAL_PRICE_FIELDS:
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


@pytest.mark.parametrize("field", _NUMERIC_FIELDS)
@pytest.mark.parametrize("bad", [True, False, 1, 1.5, "1.5"])
def test_order_numeric_fields_reject_non_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", _NUMERIC_FIELDS)
@pytest.mark.parametrize(
    "bad",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_order_numeric_fields_reject_non_finite(field: str, bad: Decimal) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("field", _OPTIONAL_PRICE_FIELDS)
@pytest.mark.parametrize("bad", [True, 1, 1.5, "65000", Decimal("NaN")])
def test_order_optional_prices_reject_non_finite_or_non_decimal(field: str, bad: object) -> None:
    with pytest.raises(DomainValidationError, match=field):
        _order(**{field: bad})


@pytest.mark.parametrize("bad", [None, 123, b"XAUUSD", ["XAUUSD"], "", "   "])
def test_order_rejects_invalid_symbol(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="symbol"):
        _order(symbol=bad)


@pytest.mark.parametrize("bad", [None, "", "   ", 42])
def test_order_rejects_invalid_client_request_id(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="client_request_id"):
        _order(client_request_id=bad)


@pytest.mark.parametrize("bad", ["11111111-1111-4111-8111-111111111111", None, 1])
def test_order_rejects_non_uuid_id(bad: object) -> None:
    with pytest.raises(DomainValidationError, match="id"):
        _order(id=bad)


def test_order_missing_required_field_raises_typeerror() -> None:
    with pytest.raises(TypeError):
        Order(  # type: ignore[call-arg]
            id=ORDER_ID,
            symbol="XAUUSD",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            status=OrderStatus.PENDING,
            leverage=Decimal("100"),
            margin=Decimal("2500.00"),
            commission=Decimal("12.50"),
            client_request_id="client-1",
        )  # size omitted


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
