"""Tests for the composition root: what the engine actually builds."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import httpx
import pytest

from tmtrustmoney_engine.app.composition import (
    build_account_state,
    build_application,
    build_health_monitor,
    build_price_feed_component,
    build_supabase_client,
)
from tmtrustmoney_engine.app.price_feed_component import PRICE_FEED_HEALTH_CHECK, PriceFeedComponent
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.domain.models import SUPPORTED_SYMBOLS, MarketQuote
from tmtrustmoney_engine.health.monitor import EngineState
from tmtrustmoney_engine.integrations.supabase.rpc import SUPABASE_HEALTH_CHECK, SupabaseClient
from tmtrustmoney_engine.marketdata import price_feed_client as pf
from tmtrustmoney_engine.state.account_state import AccountState
from tmtrustmoney_engine.state.market_state import MarketState

ACCOUNT_ID_A = UUID("11111111-1111-4111-8111-111111111111")


def _settings() -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": "https://project.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "composition-secret-key",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-composition",
            "TM_PRICE_STARTUP_TIMEOUT_SECONDS": "0.05",
        }
    )


class HangingFakeConnection:
    async def __aenter__(self) -> object:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


def hanging_connect(url: str, *, open_timeout: float | None = None) -> HangingFakeConnection:
    return HangingFakeConnection()


def _seed_all_fresh(state: object) -> None:
    from tmtrustmoney_engine.state.market_state import MarketState

    assert isinstance(state, MarketState)
    now = datetime.now(UTC)
    for symbol in sorted(SUPPORTED_SYMBOLS):
        quote = MarketQuote(
            symbol=symbol,
            bid=Decimal("100"),
            ask=Decimal("101"),
            mid=Decimal("100.5"),
            timestamp=now,
            received_at=now,
            source="BiQuote",
        )
        assert state.accept(quote, local_received_at=now)


def _mark_feed_connected(feed: PriceFeedComponent) -> None:
    feed.client._connected = True
    feed.client._handshaken = True


def test_build_account_state_returns_a_fresh_empty_state() -> None:
    state = build_account_state()
    assert isinstance(state, AccountState)
    assert state.account_ids() == ()
    assert state.orders(ACCOUNT_ID_A) == ()


def test_health_monitor_requires_the_supabase_and_price_feed_checks() -> None:
    assert build_health_monitor().required_checks == (
        SUPABASE_HEALTH_CHECK,
        PRICE_FEED_HEALTH_CHECK,
    )


def test_supabase_client_is_built_from_validated_settings() -> None:
    client = build_supabase_client(_settings())

    assert isinstance(client, SupabaseClient)
    assert client.is_started is False


def test_application_wires_the_client_into_the_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)
    settings = _settings()
    monitor = build_health_monitor()
    client = build_supabase_client(settings, monitor=monitor)
    feed = build_price_feed_component(settings, monitor=monitor)
    _seed_all_fresh(feed.state)
    _mark_feed_connected(feed)
    application = build_application(
        settings, monitor=monitor, supabase_client=client, price_feed_component=feed
    )

    async def scenario() -> tuple[bool, bool, bool, EngineState]:
        await application.start()
        try:
            return (
                application.is_running,
                client.is_started,
                feed.is_running,
                application.health.state,
            )
        finally:
            await application.stop()

    running, client_started, feed_started, state = asyncio.run(scenario())

    assert running is True
    assert client_started is True
    assert feed_started is True
    assert state is EngineState.RUNNING
    assert client.is_started is False
    assert feed.is_running is False


def test_a_started_application_is_not_ready_before_a_supabase_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)
    settings = _settings()
    monitor = build_health_monitor()
    client = SupabaseClient(
        url=settings.supabase_url,
        service_key=settings.supabase_service_key,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
        monitor=monitor,
    )
    feed = build_price_feed_component(settings, monitor=monitor)
    _seed_all_fresh(feed.state)
    _mark_feed_connected(feed)
    application = build_application(
        settings, monitor=monitor, supabase_client=client, price_feed_component=feed
    )

    async def scenario() -> tuple[bool, bool]:
        await application.start()
        try:
            snapshot = application.health
            return (snapshot.healthy, snapshot.ready)
        finally:
            await application.stop()

    healthy, ready = asyncio.run(scenario())

    assert healthy is True
    assert ready is False


def test_injected_client_must_report_into_the_application_monitor() -> None:
    settings = _settings()
    client = build_supabase_client(settings)  # not wired to any monitor

    with pytest.raises(ValueError, match="health monitor"):
        build_application(settings, supabase_client=client)


def test_injected_price_feed_component_must_report_into_the_application_monitor() -> None:
    settings = _settings()
    feed = build_price_feed_component(settings)  # not wired to any monitor

    with pytest.raises(ValueError, match="health monitor"):
        build_application(settings, price_feed_component=feed)


def test_build_price_feed_component_shares_one_state() -> None:
    settings = _settings()
    component = build_price_feed_component(settings)
    assert component.state is component.client.state


def test_build_price_feed_component_rejects_mismatched_client_state() -> None:
    settings = _settings()
    other_state = MarketState(staleness_seconds=settings.price_staleness_seconds)
    other_client = pf.PriceFeedClient(url=settings.price_feed_url, state=other_state)

    with pytest.raises(ValueError, match="share"):
        build_price_feed_component(settings, client=other_client)
