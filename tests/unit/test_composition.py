"""Tests for the composition root: what the engine actually builds."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from tmtrustmoney_engine.app.composition import (
    build_application,
    build_health_monitor,
    build_supabase_client,
)
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import EngineState
from tmtrustmoney_engine.integrations.supabase.rpc import SUPABASE_HEALTH_CHECK, SupabaseClient


def _settings() -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": "https://project.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "composition-secret-key",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-composition",
        }
    )


def test_health_monitor_requires_the_supabase_check() -> None:
    assert build_health_monitor().required_checks == (SUPABASE_HEALTH_CHECK,)


def test_supabase_client_is_built_from_validated_settings() -> None:
    client = build_supabase_client(_settings())

    assert isinstance(client, SupabaseClient)
    assert client.is_started is False


def test_application_wires_the_client_into_the_lifecycle() -> None:
    settings = _settings()
    monitor = build_health_monitor()
    client = build_supabase_client(settings, monitor=monitor)
    application = build_application(settings, monitor=monitor, supabase_client=client)

    async def scenario() -> tuple[bool, bool, EngineState]:
        await application.start()
        try:
            return (application.is_running, client.is_started, application.health.state)
        finally:
            await application.stop()

    running, client_started, state = asyncio.run(scenario())

    assert running is True
    assert client_started is True
    assert state is EngineState.RUNNING
    assert client.is_started is False


def test_a_started_application_is_not_ready_before_a_supabase_round_trip() -> None:
    settings = _settings()
    monitor = build_health_monitor()
    client = SupabaseClient(
        url=settings.supabase_url,
        service_key=settings.supabase_service_key,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
        monitor=monitor,
    )
    application = build_application(settings, monitor=monitor, supabase_client=client)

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
