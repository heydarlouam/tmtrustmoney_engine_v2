"""Unit tests for the WebSocket price feed client (Phase 4.4).

All tests are fully local: the ``websockets`` connect function is replaced with
fake connection/WebSocket objects, the injectable clock is deterministic, and
``asyncio.sleep`` is monkeypatched so the reconnect loop runs without real
delays. No network access occurs.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from tmtrustmoney_engine.domain.models import DomainValidationError, MarketQuote
from tmtrustmoney_engine.marketdata import price_feed_client as pf
from tmtrustmoney_engine.state.market_state import MarketState

T0 = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
STALENESS = 5.0

TICK_JSON = (
    '{"type":"tick","symbol":"XAUUSD","bid":3644.107,"ask":3644.247,'
    '"mid":3644.177,"timestamp":"2026-12-03T00:00:00.000Z",'
    '"receivedAt":"2026-12-03T00:00:00.050Z","source":"BiQuote"}'
)
SNAPSHOT_JSON = (
    '{"type":"connected","service":"trustmoney-price-hub","provider":"BiQuote","feed":"live",'
    '"timestamp":"2026-12-03T00:00:01.000Z",'
    '"prices":{"XAUUSD":{"symbol":"XAUUSD","bid":3644.1,"ask":3644.25,'
    '"mid":3644.175,"timestamp":"2026-12-02T23:00:00.000Z",'
    '"receivedAt":"2026-12-02T23:00:00.000Z","source":"BiQuote"}}}'
)
INVALID_CONNECTED_JSON = '{"type":"connected","service":"trustmoney-price-hub"}'
WRONG_SERVICE_CONNECTED_JSON = '{"type":"connected","service":"price-feed","provider":"BiQuote"}'
WRONG_PROVIDER_CONNECTED_JSON = (
    '{"type":"connected","service":"trustmoney-price-hub","provider":"SomeOtherSource"}'
)


def make_state() -> MarketState:
    return MarketState(staleness_seconds=STALENESS)


_REAL_SLEEP = asyncio.sleep


class FakeWebSocket:
    """Async-iterable stand-in for a websockets connection.

    When ``close_after`` is false, an exhausted ``messages`` queue makes
    ``__anext__`` block forever, modelling a quiet socket that lets tests cancel
    while receiving. When ``close_after`` is true, exhaustion instead raises
    ``StopAsyncIteration``, modelling a socket that closes after delivering its
    messages — exactly what the reconnect/backoff tests need.
    """

    def __init__(self, messages: list[str] | None = None, *, close_after: bool = False) -> None:
        self._messages = list(messages or [])
        self.close_after = close_after
        self.hung = False

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        if not self._messages:
            if self.close_after:
                raise StopAsyncIteration
            self.hung = True
            await asyncio.Event().wait()
        return self._messages.pop(0)


class FakeConnection:
    """Async context manager stand-in for ``websockets.connect``."""

    def __init__(self, ws: FakeWebSocket, *, connect_error: Exception | None = None) -> None:
        self._ws = ws
        self._connect_error = connect_error
        self.exited = False

    async def __aenter__(self) -> FakeWebSocket:
        if self._connect_error is not None:
            raise self._connect_error
        return self._ws

    async def __aexit__(self, *exc_info: object) -> bool:
        self.exited = True
        return False


class FlakyConnect:
    """Callable replacing ``price_feed_client.connect`` for one client run.

    Each behavior is ``(kind, messages, close_after)``: ``("raise", None,
    False)`` raises; otherwise the connection delivers ``messages`` and, when
    ``close_after`` is true, closes once the messages are exhausted.
    """

    def __init__(self, behaviors: list[tuple[str, list[str] | None, bool]]) -> None:
        self._behaviors = list(behaviors)
        self.connections: list[FakeConnection] = []

    def __call__(self, url: str, *, open_timeout: float | None = None) -> FakeConnection:
        kind, messages, close_after = (
            self._behaviors.pop(0) if self._behaviors else ("ok", [], False)
        )
        error: Exception | None = None
        if kind == "raise":
            error = OSError("connection refused")
        connection = FakeConnection(
            FakeWebSocket(messages, close_after=close_after), connect_error=error
        )
        self.connections.append(connection)
        return connection


async def _pump(rounds: int = 20) -> None:
    # Uses the original asyncio.sleep even when a test monkeypatches it, so
    # pumping event-loop turns never hangs on a patched, blocking sleep.
    for _ in range(rounds):
        await _REAL_SLEEP(0)


def _assert_no_orphan_tasks() -> None:
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert pending == []


def _client(state: MarketState, *, clock: Any = None) -> pf.PriceFeedClient:
    return pf.PriceFeedClient(
        "wss://price-feed.example/ws", state, clock=(clock if clock is not None else lambda: T0)
    )


def test_parse_tick_payload_basic() -> None:
    quote = pf.parse_tick_payload(
        {
            "type": "tick",
            "symbol": "XAUUSD",
            "bid": Decimal("3644.107"),
            "ask": Decimal("3644.247"),
            "mid": Decimal("3644.177"),
            "timestamp": "2026-12-03T00:00:00.000Z",
            "receivedAt": "2026-12-03T00:00:00.050Z",
            "source": "BiQuote",
        }
    )
    assert isinstance(quote, MarketQuote)
    assert quote.symbol == "XAUUSD"
    assert quote.bid == Decimal("3644.107")
    assert quote.ask == Decimal("3644.247")
    assert quote.mid == Decimal("3644.177")
    assert quote.timestamp == T0
    assert quote.received_at == T0 + timedelta(milliseconds=50)
    assert quote.source == "BiQuote"


def test_parse_tick_payload_computes_mid_when_absent() -> None:
    quote = pf.parse_tick_payload(
        {
            "symbol": "XAUUSD",
            "bid": Decimal("3644.10"),
            "ask": Decimal("3644.30"),
            "timestamp": "2026-12-03T00:00:00.000Z",
            "receivedAt": "2026-12-03T00:00:00.050Z",
            "source": "BiQuote",
        }
    )
    assert quote.mid == Decimal("3644.20")


def test_parse_tick_payload_falls_back_timestamp_to_received_at() -> None:
    quote = pf.parse_tick_payload(
        {
            "symbol": "XAUUSD",
            "bid": Decimal("1"),
            "ask": Decimal("2"),
            "receivedAt": "2026-12-03T00:00:00.050Z",
            "source": "BiQuote",
        }
    )
    assert quote.timestamp == quote.received_at == T0 + timedelta(milliseconds=50)


@pytest.mark.parametrize(
    "payload",
    [
        "not-an-object",
        {},
        {
            "symbol": 5,
            "bid": 1,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "EURUSD",
            "bid": 1,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": True,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": "1",
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": 0,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": 2,
            "ask": 1,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": 1,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00",
            "source": "BiQuote",
        },
        {
            "symbol": "XAUUSD",
            "bid": 1,
            "ask": 2,
            "receivedAt": "2026-12-03T00:00:00Z",
            "source": " ",
        },
    ],
)
def test_parse_tick_payload_rejects_invalid(payload: object) -> None:
    with pytest.raises(DomainValidationError):
        pf.parse_tick_payload(payload)


def test_client_constructor_validates_options() -> None:
    state = make_state()
    with pytest.raises(ValueError):
        pf.PriceFeedClient("", state)
    with pytest.raises(ValueError):
        pf.PriceFeedClient("wss://x/ws", state, backoff_initial=0)
    with pytest.raises(ValueError):
        pf.PriceFeedClient("wss://x/ws", state, backoff_initial=10.0, backoff_max=1.0)


def test_client_decodes_tick_and_stores_with_local_receive_time() -> None:
    state = make_state()
    client = _client(state)
    client._handle_message(TICK_JSON, T0)
    quote = state.latest("XAUUSD")
    assert quote is not None
    assert quote.bid == Decimal("3644.107")
    assert state.latest_local_received_at("XAUUSD") == T0
    assert state.is_fresh("XAUUSD", T0 + timedelta(seconds=1))


def test_future_worker_timestamp_does_not_affect_freshness() -> None:
    state = make_state()
    client = _client(state)
    future_tick = (
        '{"type":"tick","symbol":"XAUUSD","bid":3644.107,"ask":3644.247,'
        '"mid":3644.177,"timestamp":"2026-12-03T01:00:00Z",'
        '"receivedAt":"2026-12-03T01:00:00Z","source":"BiQuote"}'
    )
    client._handle_message(future_tick, T0)
    assert state.is_fresh("XAUUSD", T0)
    assert not state.is_fresh("XAUUSD", T0 + timedelta(seconds=STALENESS + 1))


def test_snapshot_never_inserts_usable_quotes() -> None:
    state = make_state()
    client = _client(state)
    client._handle_message(SNAPSHOT_JSON, T0)
    assert not state.has_quote("XAUUSD")
    assert state.latest("XAUUSD") is None
    assert not state.ready(T0)


def test_malformed_snapshot_entry_does_not_affect_valid_tick() -> None:
    state = make_state()
    client = _client(state)
    malformed = SNAPSHOT_JSON.replace('"bid":3644.1', '"bid":"not-a-number"')
    client._handle_message(malformed, T0)
    assert not state.has_quote("XAUUSD")
    client._handle_message(TICK_JSON, T0)
    assert state.fresh_quote("XAUUSD", T0) is not None


def test_invalid_tick_is_dropped_without_changing_state() -> None:
    state = make_state()
    client = _client(state)
    bad = TICK_JSON.replace('"bid":3644.107', '"bid":-1')
    client._handle_message(bad, T0)
    assert not state.has_quote("XAUUSD")


def test_non_text_and_malformed_and_unknown_messages_are_ignored() -> None:
    state = make_state()
    client = _client(state)
    client._handle_message(b"binary", T0)
    client._handle_message("{not json", T0)
    client._handle_message(TICK_JSON.replace('"type":"tick"', '"type":"nope"'), T0)
    client._handle_message('"just-a-string"', T0)
    assert not state.has_quote("XAUUSD")
    client._handle_message(TICK_JSON, T0)
    assert state.has_quote("XAUUSD")


@pytest.mark.parametrize(
    "handshake_json",
    [WRONG_SERVICE_CONNECTED_JSON, WRONG_PROVIDER_CONNECTED_JSON],
)
def test_wrong_identity_connected_handshake_is_rejected(handshake_json: str) -> None:
    state = make_state()
    client = _client(state)
    assert client._handle_message(handshake_json, T0) is False
    assert not state.has_quote("XAUUSD")


def test_stop_is_idempotent_and_safe_when_never_started() -> None:
    async def scenario() -> None:
        client = _client(make_state())
        await client.stop()
        await client.stop()
        assert not client.is_running

    asyncio.run(scenario())


def test_start_twice_raises_runtimeerror() -> None:
    async def scenario() -> None:
        client = _client(make_state())
        await client.start()
        with pytest.raises(RuntimeError):
            await client.start()
        await client.stop()

    asyncio.run(scenario())


def test_reconnect_retries_and_applies_ticks_after_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect(
            [("raise", None, False), ("raise", None, False), ("ok", [TICK_JSON], False)]
        )
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump()
        await client.stop()
        assert client.connection_attempts == 3
        assert state.fresh_quote("XAUUSD", T0) is not None
        assert [d for d in sleeps if d > 0] == [0.5, 1.0]

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())


def test_cancel_during_receive_closes_socket_no_orphans(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect([("ok", [TICK_JSON], False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump(50)
        assert client.connection_attempts == 1
        assert client.is_connected
        await client.stop()
        assert connect_factory.connections[0].exited
        assert not client.is_running
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_cancel_during_connect_leaves_no_orphans(monkeypatch: pytest.MonkeyPatch) -> None:
    class HangingConnection(FakeConnection):
        async def __aenter__(self) -> FakeWebSocket:
            await asyncio.Event().wait()
            return self._ws

    class HangingConnect:
        def __call__(self, url: str, *, open_timeout: float | None = None) -> FakeConnection:
            return HangingConnection(FakeWebSocket([]))

    async def scenario() -> None:
        client = _client(make_state())
        monkeypatch.setattr(pf, "connect", HangingConnect())
        await client.start()
        await _pump(10)
        assert not client.is_connected
        await client.stop()
        assert not client.is_running
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_cancel_during_backoff_leaves_no_orphans(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hanging_sleep(delay: float) -> None:
        await asyncio.Event().wait()

    async def scenario() -> None:
        connect_factory = FlakyConnect([("raise", None, False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(make_state())
        await client.start()
        await _pump(10)
        assert client.connection_attempts == 1
        await client.stop()
        assert not client.is_running
        _assert_no_orphan_tasks()

    monkeypatch.setattr(asyncio, "sleep", hanging_sleep)
    asyncio.run(scenario())


def test_reconnect_backoff_keeps_growing_when_socket_closes_without_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A socket that opens and closes before delivering a valid connected
    # handshake must not reset backoff: the delays keep doubling.
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect([("ok", [], True), ("ok", [], True)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump()
        await client.stop()
        assert sleeps == [0.5, 1.0]
        assert not state.has_quote("XAUUSD")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())


def test_valid_connected_handshake_resets_backoff_and_snapshot_stays_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A valid connected handshake resets the backoff to its initial value, so
    # the delay after it is 0.5 s again, not the doubled 1.0 s. The snapshot
    # prices it carries never enter usable market state.
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect([("raise", None, False), ("ok", [SNAPSHOT_JSON], True)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump()
        await client.stop()
        assert sleeps == [0.5, 0.5]
        assert not state.has_quote("XAUUSD")
        assert state.latest("XAUUSD") is None
        assert not state.ready(T0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())


def test_invalid_connected_handshake_does_not_reset_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A malformed/incomplete connected message (missing provider) is not a valid
    # handshake, so backoff keeps growing instead of resetting.
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect(
            [("raise", None, False), ("ok", [INVALID_CONNECTED_JSON], True)]
        )
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump()
        await client.stop()
        assert sleeps == [0.5, 1.0]
        assert not state.has_quote("XAUUSD")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())


@pytest.mark.parametrize(
    "handshake_json",
    [WRONG_SERVICE_CONNECTED_JSON, WRONG_PROVIDER_CONNECTED_JSON],
)
def test_wrong_identity_handshake_does_not_reset_backoff(
    monkeypatch: pytest.MonkeyPatch,
    handshake_json: str,
) -> None:
    # A connected message with an incorrect worker identity (wrong service or
    # wrong provider) is not a valid handshake, so backoff keeps growing instead
    # of resetting.
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> None:
        state = make_state()
        connect_factory = FlakyConnect([("raise", None, False), ("ok", [handshake_json], True)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(state)
        await client.start()
        await _pump()
        await client.stop()
        assert sleeps == [0.5, 1.0]
        assert not state.has_quote("XAUUSD")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())


def test_start_during_stop_does_not_create_second_receive_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # stop() keeps the loop task alive (and marked as shutting down) until it
    # has finished cancellation and cleanup; a concurrent start() in that window
    # must raise and never spawn a second receive loop.
    gate = asyncio.Event()

    async def scripted_run(self: pf.PriceFeedClient) -> None:
        # Swallow cancellation so the loop stays alive until the test releases
        # gate, giving stop() a deterministic pending window.
        while True:
            try:
                await gate.wait()
            except asyncio.CancelledError:
                continue
            return

    monkeypatch.setattr(pf.PriceFeedClient, "_run", scripted_run)

    async def scenario() -> None:
        client = _client(make_state())
        await client.start()
        stop_task = asyncio.create_task(client.stop())
        await _pump(10)
        # stop() is now awaiting the original task, which is still running.
        with pytest.raises(RuntimeError):
            await client.start()
        gate.set()
        await stop_task
        assert not client.is_running
        _assert_no_orphan_tasks()

    asyncio.run(scenario())


def test_handshake_state_false_before_any_connection() -> None:
    client = _client(make_state())
    assert client.is_handshaken is False


def test_open_socket_alone_does_not_set_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    # A socket that opens and stays quiet must never count as handshaken.
    async def scenario() -> None:
        connect_factory = FlakyConnect([("ok", [], False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(make_state())
        await client.start()
        await _pump()
        assert client.is_connected
        assert client.is_handshaken is False
        await client.stop()

    asyncio.run(scenario())


def test_valid_connected_handshake_sets_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        connect_factory = FlakyConnect([("ok", [SNAPSHOT_JSON], False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(make_state())
        await client.start()
        await _pump()
        assert client.is_handshaken is True
        await client.stop()
        assert client.is_handshaken is False

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "handshake_json",
    [INVALID_CONNECTED_JSON, WRONG_SERVICE_CONNECTED_JSON, WRONG_PROVIDER_CONNECTED_JSON],
)
def test_invalid_or_mismatched_handshake_never_sets_flag(
    monkeypatch: pytest.MonkeyPatch, handshake_json: str
) -> None:
    async def scenario() -> None:
        connect_factory = FlakyConnect([("ok", [handshake_json], False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(make_state())
        await client.start()
        await _pump()
        assert client.is_connected
        assert client.is_handshaken is False
        await client.stop()

    asyncio.run(scenario())


def test_handshake_clears_when_socket_is_lost_and_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A socket that was handshaken closes; a replacement socket opens quiet, so
    # the handshake flag must be cleared and not carried across connections.
    async def fake_sleep(delay: float) -> None:
        return None

    async def scenario() -> None:
        connect_factory = FlakyConnect([("ok", [SNAPSHOT_JSON], True), ("ok", [], False)])
        monkeypatch.setattr(pf, "connect", connect_factory)
        client = _client(make_state())
        await client.start()
        await _pump()
        assert client.connection_attempts == 2
        assert client.is_connected
        assert client.is_handshaken is False
        await client.stop()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())
