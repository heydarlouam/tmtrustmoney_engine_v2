"""Price feed lifecycle and health component (Phase 4.5).

``PriceFeedComponent`` wraps the WebSocket :class:`PriceFeedClient` and the shared
:class:`MarketState` into a :class:`~tmtrustmoney_engine.app.lifecycle.LifecycleComponent`
that the application starts and stops, and it reports a single ``price_feed``
required health check into a :class:`HealthMonitor`.

Health classification, in priority order: ``disconnected``, ``awaiting handshake``
(connected but no valid worker ``connected`` handshake yet), ``missing symbols`` /
``stale symbols`` (per-symbol freshness, with symbols named), and ``ready`` when
all seven supported symbols have a fresh quote. An open WebSocket alone is never
readiness.

Startup performs a bounded initial readiness wait using
``TM_PRICE_STARTUP_TIMEOUT_SECONDS``. If all seven symbols are not fresh by the
timeout, startup continues without raising: the check stays unhealthy and the
application records the degraded state. A lightweight periodic evaluator keeps the
check fresh and automatically reports recovery once all seven symbols become fresh.

Shutdown cancels and awaits the evaluator task, then stops the underlying client.
The component is safe under repeated ``stop()`` calls and partial startup failure.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Final

from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import HealthMonitor
from tmtrustmoney_engine.marketdata.price_feed_client import PriceFeedClient
from tmtrustmoney_engine.state.market_state import MarketState

logger = logging.getLogger(__name__)

PRICE_FEED_HEALTH_CHECK: Final[str] = "price_feed"
_EVALUATOR_PERIOD_SECONDS: Final[float] = 1.0
_STARTUP_POLL_PERIOD_SECONDS: Final[float] = 0.1


def _require_positive_finite_float(value: object, name: str) -> float:
    """Validate a positive finite float option and return it normalised."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive finite number")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be a positive finite number") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


class PriceFeedComponent:
    """Wrap the price feed client and market state in a lifecycle component."""

    def __init__(
        self,
        *,
        settings: Settings,
        state: MarketState,
        client: PriceFeedClient,
        monitor: HealthMonitor | None = None,
        evaluator_period: float = _EVALUATOR_PERIOD_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(state, MarketState):
            raise TypeError("state must be a MarketState")
        if not isinstance(client, PriceFeedClient):
            raise TypeError("client must be a PriceFeedClient")

        self._settings = settings
        self._state = state
        self._client = client
        self._monitor = monitor
        self._period = _require_positive_finite_float(evaluator_period, "evaluator_period")
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._started = False

    @property
    def is_running(self) -> bool:
        """Whether the evaluator task is alive and the component started."""
        return self._started and self._task is not None and not self._task.done()

    @property
    def monitor(self) -> HealthMonitor | None:
        """The health monitor this component reports into, if any."""
        return self._monitor

    @property
    def client(self) -> PriceFeedClient:
        """The wrapped price feed client."""
        return self._client

    @property
    def state(self) -> MarketState:
        """The market state shared with the client."""
        return self._state

    async def start(self) -> None:
        """Start the client, the evaluator, then wait bounded for initial readiness.

        Raises:
            RuntimeError: if already started or stopping.
        """
        if self._started or (self._task is not None and not self._task.done()):
            raise RuntimeError("price feed component is already started or stopping")
        await self._client.start()
        self._started = True
        self._stopped = False
        self._task = asyncio.create_task(self._evaluate_loop(), name="tm-price-feed-evaluator")
        await self._wait_for_initial_readiness()

    async def _wait_for_initial_readiness(self) -> None:
        """Wait up to the startup timeout for all seven symbols to be fresh.

        Never raises solely because prices are not ready: on timeout the check is
        recorded unhealthy and startup continues degraded.
        """
        timeout = self._settings.price_startup_timeout_seconds
        try:
            await asyncio.wait_for(self._wait_until_ready(), timeout=timeout)
        except TimeoutError:
            self._record_health()
            logger.warning(
                "price feed startup timeout; continuing without fresh prices",
                extra={"timeout_seconds": timeout},
            )

    async def _wait_until_ready(self) -> None:
        """Poll readiness until fresh or stop is requested, recording health."""
        while not self._stopped:
            self._record_health()
            if self._state.ready(self._clock()):
                return
            await asyncio.sleep(_STARTUP_POLL_PERIOD_SECONDS)

    async def _evaluate_loop(self) -> None:
        """Periodically re-evaluate freshness and record the health check."""
        while not self._stopped:
            try:
                self._record_health()
                await asyncio.sleep(self._period)
            except asyncio.CancelledError:
                raise

    def _record_health(self) -> None:
        """Record the price-feed check into the monitor, if any."""
        if self._monitor is None:
            return
        healthy, reason = self._classify(self._clock())
        self._monitor.record_check(PRICE_FEED_HEALTH_CHECK, healthy=healthy, reason=reason)

    def _classify(self, now: datetime) -> tuple[bool, str]:
        """Classify feed readiness into a (healthy, reason) pair.

        The classification order is: disconnected, awaiting handshake, missing
        symbols, stale symbols, ready. Reasons name affected symbols and never
        contain tokens, secrets or connection details.
        """
        if not self._client.is_connected:
            return False, "disconnected"
        if not self._client.is_handshaken:
            return False, "awaiting handshake"
        missing = [
            symbol
            for symbol in sorted(self._state.supported_symbols)
            if not self._state.has_quote(symbol)
        ]
        if missing:
            return False, f"missing symbols: {', '.join(missing)}"
        stale = [
            symbol
            for symbol in sorted(self._state.supported_symbols)
            if not self._state.is_fresh(symbol, now)
        ]
        if stale:
            return False, f"stale symbols: {', '.join(stale)}"
        return True, "all seven symbols fresh"

    async def stop(self) -> None:
        """Cancel and await the evaluator, then stop the client cleanly.

        Idempotent and safe when the component never started. ``_stopped`` is set
        first so the evaluator and startup-wait loops exit promptly; the evaluator
        task is cancelled and awaited before the client is stopped, so no orphan
        task or socket survives.
        """
        if self._stopped:
            return
        self._stopped = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await self._client.stop()
