"""Unit tests for the price feed lifecycle/health component (Phase 4.5).

Uses a real ``PriceFeedClient`` with the network ``connect`` replaced by a
hanging stub (no network), a deterministic component clock, and a ``HealthMonitor``
scoped to the ``price_feed`` check. Startup timeouts are made tiny via settings.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tmtrustmoney_engine.app.lifecycle import Application
from tmtrustmoney_engine.app.price_feed_component import (
    PRICE_FEED_HEALTH_CHECK,
    PriceFeedComponent,
)
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.domain.models import SUPPORTED_SYMBOLS, MarketQuote
from tmtrustmoney_engine.health.monitor import EngineState, HealthMonitor
from tmtrustmoney_engine.marketdata import price_feed_client as pf
from tmtrustmoney_engine.state.market_state import MarketState

T0 = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
STALENESS = 5.0


class FakeClock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class HangingFakeConnection:
    async def __aenter__(self) -> object:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


def hanging_connect(url: str, *, open_timeout: float | None = None) -> HangingFakeConnection:
    return HangingFakeConnection()


def _settings(*, timeout: float = 0.05, staleness: float = STALENESS) -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": "https://project.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "component-secret-key",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-component",
            "TM_PRICE_STARTUP_TIMEOUT_SECONDS": str(timeout),
            "TM_PRICE_STALENESS_SECONDS": str(staleness),
        }
    )


def make_state(*, staleness: float = STALENESS) -> MarketState:
    return MarketState(staleness_seconds=staleness)


def make_client(state: MarketState) -> pf.PriceFeedClient:
    return pf.PriceFeedClient("wss://price-feed.example/ws", state, clock=lambda: T0)


def make_component(
    *,
    settings: Settings | None = None,
    state: MarketState | None = None,
    client: pf.PriceFeedClient | None = None,
    monitor: HealthMonitor | None = None,
    clock: FakeClock | None = None,
) -> PriceFeedComponent:
    settings = settings if settings is not None else _settings()
    state = state if state is not None else make_state()
    client = client if client is not None else make_client(state)
    monitor = (
        monitor
        if monitor is not None
        else HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
    )
    return PriceFeedComponent(
        settings=settings,
        state=state,
        client=client,
        monitor=monitor,
        clock=clock if clock is not None else FakeClock(),
    )


def seed_state(
    state: MarketState,
    *,
    now: datetime = T0,
    symbols: tuple[str, ...] | None = None,
    age: timedelta = timedelta(0),
) -> None:
    for symbol in symbols or tuple(sorted(SUPPORTED_SYMBOLS)):
        received = now - age
        quote = MarketQuote(
            symbol=symbol,
            bid=Decimal("100"),
            ask=Decimal("101"),
            mid=Decimal("100.5"),
            timestamp=received,
            received_at=received,
            source="BiQuote",
        )
        assert state.accept(quote, local_received_at=received)


def _assert_no_orphan_tasks() -> None:
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert pending == []


def test_classify_disconnected() -> None:
    component = make_component()
    healthy, reason = component._classify(T0)
    assert healthy is False
    assert reason == "disconnected"


def test_classify_awaiting_handshake() -> None:
    component = make_component()
    component.client._connected = True
    healthy, reason = component._classify(T0)
    assert healthy is False
    assert reason == "awaiting handshake"


def test_classify_missing_symbols_lists_names() -> None:
    component = make_component()
    component.client._connected = True
    component.client._handshaken = True
    seed_state(component.state, symbols=("XAUUSD", "BTCUSD"))
    healthy, reason = component._classify(T0)
    assert healthy is False
    assert reason.startswith("missing symbols:")
    assert "ETHUSD" in reason and "XAGUSD" in reason
    assert "XAUUSD" not in reason and "BTCUSD" not in reason


def test_classify_stale_symbols_lists_names_and_keeps_fresh_usable() -> None:
    component = make_component()
    component.client._connected = True
    component.client._handshaken = True
    seed_state(
        component.state,
        symbols=tuple(s for s in sorted(SUPPORTED_SYMBOLS) if s != "XAUUSD"),
    )
    seed_state(
        component.state,
        symbols=("XAUUSD",),
        age=timedelta(seconds=STALENESS + 1),
    )
    healthy, reason = component._classify(T0)
    assert healthy is False
    assert reason == "stale symbols: XAUUSD"
    # Fresh symbols remain individually usable while another is stale.
    assert component.state.fresh_quote("BTCUSD", T0) is not None
    assert component.state.fresh_quote("XAUUSD", T0) is None


def test_classify_ready_when_all_fresh() -> None:
    component = make_component()
    component.client._connected = True
    component.client._handshaken = True
    seed_state(component.state)
    healthy, reason = component._classify(T0)
    assert healthy is True
    assert reason == "all seven symbols fresh"


def test_record_health_reports_readiness() -> None:
    monitor = HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
    component = make_component(monitor=monitor)
    component.client._connected = True
    component.client._handshaken = True
    seed_state(component.state)
    component._record_health()
    snapshot = monitor.snapshot()
    check = snapshot.checks[PRICE_FEED_HEALTH_CHECK]
    assert check.healthy is True
    assert check.reason == "all seven symbols fresh"


def test_no_secret_or_token_leakage_in_reasons() -> None:
    component = make_component()
    for connected, handshaken in ((False, False), (True, False), (True, True)):
        component.client._connected = connected
        component.client._handshaken = handshaken
        healthy, reason = component._classify(T0)
        assert isinstance(healthy, bool)
        assert "secret" not in reason.lower()
        assert "token" not in reason.lower()
        assert "authorization" not in reason.lower()


def test_startup_returns_when_all_seven_already_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)

    async def scenario() -> None:
        monitor = HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
        component = make_component(monitor=monitor)
        component.client._connected = True
        component.client._handshaken = True
        seed_state(component.state)
        await component.start()
        assert component.is_running
        assert monitor.snapshot().checks[PRICE_FEED_HEALTH_CHECK].healthy is True
        await component.stop()
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_startup_timeout_continues_degraded_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)

    async def scenario() -> None:
        monitor = HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
        component = make_component(monitor=monitor)
        await component.start()  # must not raise
        assert component.is_running
        check = monitor.snapshot().checks[PRICE_FEED_HEALTH_CHECK]
        assert check.healthy is False
        assert check.reason == "disconnected"
        # The application transitions to RUNNING after startup. The evaluator's
        # next tick (recorded here deterministically) sees the failing required
        # check and degrades, so the engine never settles in a healthy state.
        monitor.set_state(EngineState.RUNNING)
        component._record_health()
        snapshot = monitor.snapshot()
        assert snapshot.state is EngineState.DEGRADED
        assert snapshot.healthy is False
        assert snapshot.ready is False
        await component.stop()

    asyncio.run(scenario())


def test_recovery_from_degraded_to_running() -> None:
    monitor = HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
    component = make_component(monitor=monitor)
    monitor.set_state(EngineState.RUNNING)
    monitor.record_check(PRICE_FEED_HEALTH_CHECK, healthy=False, reason="disconnected")
    assert monitor.snapshot().state is EngineState.DEGRADED

    component.client._connected = True
    component.client._handshaken = True
    seed_state(component.state)
    component._record_health()

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.RUNNING
    assert snapshot.healthy is True
    assert snapshot.ready is True


def test_stop_cancels_evaluator_and_is_idempotent_no_orphans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)

    async def scenario() -> None:
        component = make_component()
        await component.start()
        assert component.is_running
        await component.stop()
        await component.stop()
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_partial_startup_failure_cleanup_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_start() -> None:
        raise RuntimeError("client failed to start")

    async def scenario() -> None:
        component = make_component()
        monkeypatch.setattr(component.client, "start", failing_start)
        with pytest.raises(RuntimeError, match="client failed to start"):
            await component.start()
        # stop() must be safe after a partial startup failure.
        await component.stop()
        await component.stop()
        assert component.client.is_running is False
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_application_start_after_timeout_is_immediately_degraded_not_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pf, "connect", hanging_connect)

    async def scenario() -> None:
        monitor = HealthMonitor(required_checks=(PRICE_FEED_HEALTH_CHECK,))
        component = make_component(monitor=monitor)
        application = Application(_settings(), monitor=monitor, components=(component,))
        await application.start()

        # Immediately after startup completes following the price-feed startup
        # timeout the engine must already be DEGRADED; the assertion must not
        # rely on the periodic evaluator ticking.
        snapshot = application.health
        assert application.is_running is True
        assert snapshot.state is EngineState.DEGRADED
        assert snapshot.healthy is False
        assert snapshot.ready is False
        assert snapshot.checks[PRICE_FEED_HEALTH_CHECK].healthy is False

        await application.stop()
        _assert_no_orphan_tasks()

    asyncio.run(scenario())
