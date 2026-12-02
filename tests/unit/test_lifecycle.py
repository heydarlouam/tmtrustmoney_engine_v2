"""Tests for the application lifecycle."""

from __future__ import annotations

import asyncio

import pytest

from tmtrustmoney_engine.app.lifecycle import Application, ShutdownError
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import EngineState


def _settings() -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": "https://example.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "service-key-value",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-test",
        }
    )


def _running(application: Application) -> bool:
    """Read the running flag without letting mypy narrow the property."""
    return application.is_running


def _state(application: Application) -> EngineState:
    """Read the current state without letting mypy narrow the property chain."""
    return application.health.state


class RecordingComponent:
    """Component that records lifecycle calls and can fail on demand."""

    def __init__(
        self,
        name: str,
        events: list[str],
        *,
        fail_start: bool = False,
        fail_stop: bool = False,
    ) -> None:
        self.name = name
        self.events = events
        self.fail_start = fail_start
        self.fail_stop = fail_stop

    async def start(self) -> None:
        self.events.append(f"start:{self.name}")
        if self.fail_start:
            raise RuntimeError(f"{self.name} failed to start")

    async def stop(self) -> None:
        self.events.append(f"stop:{self.name}")
        if self.fail_stop:
            raise RuntimeError(f"{self.name} failed to stop")


def test_start_and_stop_components_in_order() -> None:
    events: list[str] = []
    application = Application(
        _settings(),
        components=[RecordingComponent("a", events), RecordingComponent("b", events)],
    )

    assert _running(application) is False

    asyncio.run(application.start())
    assert _running(application) is True
    assert _state(application) is EngineState.RUNNING
    assert events == ["start:a", "start:b"]

    asyncio.run(application.stop())
    assert _running(application) is False
    assert _state(application) is EngineState.STOPPED
    assert events == ["start:a", "start:b", "stop:b", "stop:a"]


def test_partial_startup_failure_stops_started_components_in_reverse() -> None:
    events: list[str] = []
    application = Application(
        _settings(),
        components=[
            RecordingComponent("a", events),
            RecordingComponent("b", events, fail_start=True),
            RecordingComponent("c", events),
        ],
    )

    with pytest.raises(RuntimeError, match="b failed to start"):
        asyncio.run(application.start())

    assert events == ["start:a", "start:b", "stop:a"]
    assert application.is_running is False
    assert application.health.state is EngineState.FAILED
    assert isinstance(application.failure, RuntimeError)


def test_cleanup_failure_does_not_replace_the_startup_exception() -> None:
    events: list[str] = []
    application = Application(
        _settings(),
        components=[
            RecordingComponent("a", events, fail_stop=True),
            RecordingComponent("b", events, fail_start=True),
        ],
    )

    with pytest.raises(RuntimeError, match="b failed to start"):
        asyncio.run(application.start())

    assert events == ["start:a", "start:b", "stop:a"]
    assert application.health.state is EngineState.FAILED


def test_stop_after_failed_startup_is_safe_and_terminal() -> None:
    events: list[str] = []
    application = Application(
        _settings(),
        components=[
            RecordingComponent("a", events),
            RecordingComponent("b", events, fail_start=True),
        ],
    )

    with pytest.raises(RuntimeError):
        asyncio.run(application.start())

    asyncio.run(application.stop())

    assert application.is_running is False
    assert application.health.state is EngineState.FAILED
    assert events == ["start:a", "start:b", "stop:a"]


def test_stop_is_idempotent() -> None:
    events: list[str] = []
    application = Application(_settings(), components=[RecordingComponent("a", events)])

    asyncio.run(application.start())
    asyncio.run(application.stop())
    asyncio.run(application.stop())

    assert events == ["start:a", "stop:a"]
    assert application.health.state is EngineState.STOPPED


def test_stop_without_start_reaches_stopped() -> None:
    application = Application(_settings())

    asyncio.run(application.stop())

    assert application.is_running is False
    assert application.health.state is EngineState.STOPPED


def test_shutdown_failure_is_reported_and_terminal() -> None:
    events: list[str] = []
    application = Application(
        _settings(),
        components=[RecordingComponent("a", events, fail_stop=True)],
    )

    asyncio.run(application.start())
    with pytest.raises(ShutdownError):
        asyncio.run(application.stop())

    assert application.is_running is False
    assert application.health.state is EngineState.FAILED

    asyncio.run(application.stop())
    assert events == ["start:a", "stop:a"]


def test_start_twice_is_rejected() -> None:
    application = Application(_settings())

    asyncio.run(application.start())
    try:
        with pytest.raises(RuntimeError, match="already running"):
            asyncio.run(application.start())
    finally:
        asyncio.run(application.stop())


def test_settings_are_exposed_read_only() -> None:
    application = Application(_settings())

    assert application.settings.engine_id == "engine-test"
