"""Tests for the read-only state loader composition root (Phase 5.5).

The loader is exercised end-to-end against ``httpx.MockTransport``: real
``SupabaseClient.read_table`` calls -> typed parsers -> ``StateSnapshot``
validation -> ``AccountState.replace_snapshot``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from decimal import Decimal
from typing import TypeVar, cast
from uuid import UUID

import httpx
import pytest

from tmtrustmoney_engine.app.account_state_loader import (
    load_account_state_snapshot,
    load_and_replace,
)
from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.domain.models import (
    Account,
    AccountSnapshot,
    Instrument,
    LiquidationStatus,
)
from tmtrustmoney_engine.integrations.supabase.errors import SupabaseServerError
from tmtrustmoney_engine.integrations.supabase.json_codec import JsonValue, encode_json
from tmtrustmoney_engine.integrations.supabase.rpc import RetryPolicy, SupabaseClient
from tmtrustmoney_engine.state.account_state import AccountState

SERVICE_KEY = "service-role-secret-key"
SUPABASE_URL = "https://project.supabase.co"

ACCOUNT_ID = UUID("22222222-2222-4222-8222-222222222222")
ACCOUNT_ID_2 = UUID("33333333-3333-4333-8333-333333333333")
USER_ID = UUID("44444444-4444-4444-8444-444444444444")
ORDER_ID = UUID("55555555-5555-4555-8555-555555555555")
ORDER_ID_2 = UUID("66666666-6666-4666-8666-666666666666")


async def _no_sleep(delay: float) -> None:
    """Skip backoff delays in tests."""


def _client(handler: httpx.MockTransport) -> SupabaseClient:
    return SupabaseClient(
        url=SUPABASE_URL,
        service_key=Secret.from_value(SERVICE_KEY),
        transport=handler,
        retry=RetryPolicy(backoff_seconds=0.0),
        sleep=_no_sleep,
    )


def _instrument_row(symbol: str = "XAUUSD") -> dict[str, object]:
    return {
        "symbol": symbol,
        "display_name": "Gold",
        "kind": "metal",
        "min_size": Decimal("0.01"),
        "max_size": Decimal("100"),
        "step_size": Decimal("0.01"),
        "price_precision": 2,
        "contract_size": Decimal("100"),
        "enabled": True,
    }


def _account_row(account_id: UUID = ACCOUNT_ID) -> dict[str, object]:
    return {
        "account_id": str(account_id),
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


def _order_row(account_id: UUID = ACCOUNT_ID, order_id: UUID = ORDER_ID) -> dict[str, object]:
    return {
        "id": str(order_id),
        "account_id": str(account_id),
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
        "take_profit": None,
        "stop_loss": None,
        "client_request_id": None,
        "execution_request_id": None,
        "close_reason": None,
        "cancel_reason": None,
        "reject_reason": None,
        "liquidation_id": None,
        "filled_at": None,
        "closed_at": None,
    }


def _encode_rows(rows: list[dict[str, object]]) -> str:
    # encode_json writes Decimal as a bare JSON number (the same shape
    # PostgREST emits for a numeric column), so a mock read exercises the real
    # decode path (parse_float=Decimal).
    return encode_json(cast(JsonValue, rows))


def _table_handler() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = str(request.url)
        if "/instruments" in path:
            rows = [_instrument_row(), _instrument_row("BTCUSD")]
        elif "/trading_accounts" in path:
            rows = [_account_row(), _account_row(ACCOUNT_ID_2)]
        elif "/orders" in path:
            rows = [_order_row(), _order_row(ACCOUNT_ID_2, ORDER_ID_2)]
        else:
            return httpx.Response(404, text="unknown path")
        return httpx.Response(
            200,
            text=_encode_rows(rows),
            headers={"Content-Range": f"0-{len(rows) - 1}/{len(rows)}"},
        )

    return httpx.MockTransport(handler)


T = TypeVar("T")


def _run_with_client(client: SupabaseClient, call: Awaitable[T]) -> T:
    async def scenario() -> T:
        await client.start()
        try:
            return await call
        finally:
            await client.stop()

    return asyncio.run(scenario())


def test_load_account_state_snapshot_reads_and_validates_all_tables() -> None:
    client = _client(_table_handler())
    snapshot = _run_with_client(client, load_account_state_snapshot(client))

    assert len(snapshot.instruments) == 2
    assert snapshot.instruments[0].symbol == "XAUUSD"
    assert len(snapshot.accounts) == 2
    assert {account.account_id for account in snapshot.accounts} == {ACCOUNT_ID, ACCOUNT_ID_2}
    assert len(snapshot.orders) == 2
    assert {order.id for order in snapshot.orders} == {ORDER_ID, ORDER_ID_2}
    assert isinstance(snapshot.instruments[0], Instrument)


def test_load_and_replace_replaces_whole_state() -> None:
    old_account = Account(
        account_id=ACCOUNT_ID,
        user_id=USER_ID,
        snapshot=AccountSnapshot(
            balance=Decimal("1"),
            equity=Decimal("1"),
            floating_pnl=Decimal("0"),
            used_margin=Decimal("0"),
            free_margin=Decimal("1"),
            pending_margin=Decimal("0"),
        ),
        leverage=50,
        liquidation_status=LiquidationStatus.ACTIVE,
        is_active=True,
    )
    state = AccountState()
    state.upsert_account(old_account)

    client = _client(_table_handler())
    snapshot = _run_with_client(client, load_and_replace(client, state))

    assert snapshot.accounts[0].snapshot.balance == Decimal("1000.50")
    assert state.accounts() == snapshot.accounts
    assert state.account(ACCOUNT_ID).snapshot.balance == Decimal("1000.50")  # type: ignore[union-attr]
    assert state.instruments() == snapshot.instruments
    total_orders = sum(len(state.orders(account.account_id)) for account in state.accounts())
    assert total_orders == 2


def test_load_failure_leaves_state_untouched() -> None:
    state = AccountState()
    state.upsert_account(
        Account(
            account_id=ACCOUNT_ID,
            user_id=USER_ID,
            snapshot=AccountSnapshot(
                balance=Decimal("1"),
                equity=Decimal("1"),
                floating_pnl=Decimal("0"),
                used_margin=Decimal("0"),
                free_margin=Decimal("1"),
                pending_margin=Decimal("0"),
            ),
            leverage=50,
            liquidation_status=LiquidationStatus.ACTIVE,
            is_active=True,
        )
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        if "/instruments" in str(request.url):
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=[], headers={"Content-Range": "0--1/0"})

    client = _client(httpx.MockTransport(failing_handler))
    with pytest.raises(SupabaseServerError):
        _run_with_client(client, load_and_replace(client, state))

    assert len(state.accounts()) == 1
    assert state.account(ACCOUNT_ID).snapshot.balance == Decimal("1")  # type: ignore[union-attr]
