"""Asynchronous WebSocket client for the existing Cloudflare Price Feed Worker.

This client is the engine's only path for market data (Phase 4.4): it holds a
WebSocket connection to the configured worker endpoint, reconnects with bounded
exponential backoff, decodes ``connected`` and ``tick`` messages into immutable
``MarketQuote`` objects and publishes accepted quotes into ``MarketState``.

Freshness is measured from the Engine-local receive time captured the moment
each message arrives, never from the worker's ``received_at`` (which remains
source/ordering metadata). The initial ``connected`` snapshot is read from the
worker's durable storage and can be arbitrarily old, so snapshot prices are
never inserted into usable market state: only live ``tick`` messages are
authoritative. No prices are fabricated, replayed or simulated, and no price is
ever written to Supabase or any other persistence.

Reconnect backoff resets only after a valid worker ``connected`` handshake is
received — the handshake identity must be exactly ``service`` =
``"trustmoney-price-hub"`` and ``provider`` = ``"BiQuote"``. Merely opening the
WebSocket does not reset it, and a malformed, incomplete or mismatched
``connected`` message does not either. WebSocket connection status
(``is_connected``) indicates an open socket only, never fresh prices or overall
feed readiness.

The client performs no lifecycle, composition or health wiring (Phase 4.5) and
sends no authentication headers in this phase: the deployed worker's accepted
header name is not yet verified, so the configured ``TM_PRICE_FEED_TOKEN`` is
left unused.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

from websockets.asyncio.client import connect

from tmtrustmoney_engine.domain.models import DomainValidationError, MarketQuote
from tmtrustmoney_engine.state.market_state import MarketState

logger = logging.getLogger(__name__)

_DEFAULT_CONNECT_TIMEOUT_SECONDS: Final[float] = 10.0
_DEFAULT_BACKOFF_INITIAL_SECONDS: Final[float] = 0.5
_DEFAULT_BACKOFF_MAX_SECONDS: Final[float] = 30.0

# Strict worker identity for the `connected` handshake (Q-003 / D-023): a
# handshake is valid only when both fields equal these exact values.
_EXPECTED_SERVICE: Final[str] = "trustmoney-price-hub"
_EXPECTED_PROVIDER: Final[str] = "BiQuote"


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


def _payload_to_decimal(value: object, name: str) -> Decimal:
    """Convert a decoded JSON number (``Decimal``/``int``) to ``Decimal``.

    ``bool`` and non-numeric values are rejected so a JSON ``true``/``false``
    cannot be mistaken for a price (``bool`` is an ``int`` subclass).
    """
    if isinstance(value, bool):
        raise DomainValidationError(f"{name} must be a number")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    raise DomainValidationError(f"{name} must be a number")


def _parse_worker_timestamp(value: object, name: str) -> datetime:
    """Parse the worker's ISO-8601 timestamp into an aware UTC ``datetime``."""
    if not isinstance(value, str):
        raise DomainValidationError(f"{name} must be an ISO-8601 string")
    normalised = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalised)
    except ValueError:
        raise DomainValidationError(f"{name} must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DomainValidationError(f"{name} must include a timezone offset")
    return parsed.astimezone(UTC)


def parse_tick_payload(payload: object) -> MarketQuote:
    """Parse and validate one ``tick`` message payload into a ``MarketQuote``.

    Follows the confirmed worker contract (Q-003): prices are JSON numbers
    decoded straight to ``Decimal``; ``mid`` may be absent and is then computed
    as ``(bid + ask) / 2``; ``timestamp`` may be absent and then falls back to
    ``receivedAt``. Invalid payloads raise ``DomainValidationError`` — callers
    drop the message rather than fail the connection.
    """
    if not isinstance(payload, dict):
        raise DomainValidationError("tick must be a JSON object")

    symbol = payload.get("symbol")
    if not isinstance(symbol, str):
        raise DomainValidationError("symbol must be a string")

    bid = _payload_to_decimal(payload.get("bid"), "bid")
    ask = _payload_to_decimal(payload.get("ask"), "ask")
    mid_value = payload.get("mid")
    mid = (bid + ask) / 2 if mid_value is None else _payload_to_decimal(mid_value, "mid")

    received_at = _parse_worker_timestamp(payload.get("receivedAt"), "receivedAt")
    raw_timestamp = payload.get("timestamp")
    if isinstance(raw_timestamp, str):
        timestamp = _parse_worker_timestamp(raw_timestamp, "timestamp")
    else:
        timestamp = received_at

    source = payload.get("source")
    if not isinstance(source, str) or not source.strip():
        raise DomainValidationError("source must be a non-empty string")

    return MarketQuote(
        symbol=symbol,
        bid=bid,
        ask=ask,
        mid=mid,
        timestamp=timestamp,
        received_at=received_at,
        source=source,
    )


class PriceFeedClient:
    """Connects to the price feed worker and publishes ticks into ``MarketState``.

    The lifecycle mirrors ``LifecycleComponent`` (Phase 4.5 wires it): ``start``
    launches the background connect/receive/reconnect loop as a single task and
    returns immediately; ``stop`` requests a clean shutdown, cancels the task and
    awaits it, so no orphan task or socket survives.
    """

    def __init__(
        self,
        url: str,
        state: MarketState,
        *,
        clock: Callable[[], datetime] | None = None,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT_SECONDS,
        backoff_initial: float = _DEFAULT_BACKOFF_INITIAL_SECONDS,
        backoff_max: float = _DEFAULT_BACKOFF_MAX_SECONDS,
    ) -> None:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("url must be a non-empty string")
        if not isinstance(state, MarketState):
            raise TypeError("state must be a MarketState")

        self._url = url
        self._state = state
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._connect_timeout = _require_positive_finite_float(connect_timeout, "connect_timeout")
        self._backoff_initial = _require_positive_finite_float(backoff_initial, "backoff_initial")
        self._backoff_max = _require_positive_finite_float(backoff_max, "backoff_max")
        if self._backoff_max < self._backoff_initial:
            raise ValueError("backoff_max must be >= backoff_initial")

        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._shutting_down = False
        self._connected = False
        self._handshaken = False
        self._connection_attempts = 0
        self._last_error: BaseException | None = None

    @property
    def wss_url(self) -> str:
        """The configured worker WebSocket endpoint."""
        return self._url

    @property
    def state(self) -> MarketState:
        """The market state this client publishes quotes into."""
        return self._state

    @property
    def is_running(self) -> bool:
        """Whether the background receive loop task is alive."""
        return self._task is not None and not self._task.done()

    @property
    def is_connected(self) -> bool:
        """Whether a WebSocket is currently open (not a freshness signal)."""
        return self._connected

    @property
    def is_handshaken(self) -> bool:
        """Whether a valid worker ``connected`` handshake was received.

        True only after a handshake whose identity is exactly ``service`` =
        ``"trustmoney-price-hub"`` and ``provider`` = ``"BiQuote"``; opening the
        WebSocket alone never sets it, and it is cleared when the connection is
        closed, lost, or replaced. It is not a freshness signal.
        """
        return self._handshaken

    @property
    def connection_attempts(self) -> int:
        """Total connection attempts made by this client instance."""
        return self._connection_attempts

    @property
    def last_error(self) -> BaseException | None:
        """The most recent transport error, when any."""
        return self._last_error

    def _stop_requested(self) -> bool:
        """Whether a shutdown has been requested (read freshly each time)."""
        return self._stopped

    async def start(self) -> None:
        """Begin the background receive loop. Returns once the task is created.

        Raises:
            RuntimeError: if this client is already started or is shutting down.
        """
        if self._shutting_down or (self._task is not None and not self._task.done()):
            raise RuntimeError("price feed client is already started or stopping")
        self._stopped = False
        self._task = asyncio.create_task(self._run(), name="tm-price-feed-client")

    async def stop(self) -> None:
        """Request shutdown, cancel and await the loop task.

        Idempotent and safe when the client never started. The loop task
        reference is kept until cancellation and cleanup finish, so a concurrent
        ``start()`` during shutdown cannot spawn a second receive loop (it raises
        ``RuntimeError``). Cancelling the single loop task unwinds any pending
        connect/receive/backoff await and closes the WebSocket through its
        context manager, so nothing is left running.
        """
        self._stopped = True
        self._shutting_down = True
        try:
            task = self._task
            if task is None or task.done():
                return
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        finally:
            self._task = None
            self._shutting_down = False

    async def _run(self) -> None:
        """Connect, receive and reconnect with bounded exponential backoff.

        The backoff is reset only when a valid worker ``connected`` handshake is
        received; opening the WebSocket alone does not reset it, so a socket that
        repeatedly opens and closes before the handshake reconnects with growing
        delays.
        """
        backoff = self._backoff_initial
        while not self._stop_requested():
            self._connection_attempts += 1
            try:
                async with connect(self._url, open_timeout=self._connect_timeout) as ws:
                    self._connected = True
                    self._handshaken = False
                    logger.info(
                        "price feed connected",
                        extra={"url": self._url, "attempt": self._connection_attempts},
                    )
                    async for message in ws:
                        if self._stop_requested():
                            break
                        local_received_at = self._clock()
                        if self._handle_message(message, local_received_at):
                            backoff = self._backoff_initial
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = exc
                logger.warning(
                    "price feed connection lost; reconnecting",
                    extra={
                        "url": self._url,
                        "attempt": self._connection_attempts,
                        "error_type": type(exc).__name__,
                        "backoff_seconds": backoff,
                    },
                )
            finally:
                self._connected = False
                self._handshaken = False
            if self._stop_requested():
                break
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                break
            backoff = min(backoff * 2.0, self._backoff_max)

    def _handle_message(self, message: object, local_received_at: datetime) -> bool:
        """Decode one WebSocket message and dispatch it.

        ``local_received_at`` is captured before this point, so freshness never
        depends on the worker's clock or on parse time. Returns ``True`` only for
        a valid worker ``connected`` handshake so the reconnect backoff can be
        reset; all other messages return ``False``.
        """
        if not isinstance(message, str):
            logger.warning("dropping non-text WebSocket message")
            return False
        try:
            payload: object = json.loads(message, parse_float=Decimal, parse_int=Decimal)
        except (json.JSONDecodeError, RecursionError):
            logger.warning("dropping malformed JSON message")
            return False
        if not isinstance(payload, dict):
            logger.warning("dropping non-object message")
            return False

        message_type = payload.get("type")
        if message_type == "tick":
            try:
                quote = parse_tick_payload(payload)
            except DomainValidationError as exc:
                logger.warning(
                    "dropping invalid tick",
                    extra={"symbol": payload.get("symbol"), "reason": str(exc)},
                )
                return False
            self._state.accept(quote, local_received_at=local_received_at)
            return False
        if message_type == "connected":
            return self._handle_connected(payload)
        logger.info(
            "ignoring unknown message type",
            extra={"type": repr(message_type)},
        )
        return False

    def _handle_connected(self, payload: dict[object, object]) -> bool:
        """Validate and record a worker ``connected`` handshake.

        Returns ``True`` only when the handshake identity is exactly ``service``
        = ``"trustmoney-price-hub"`` and ``provider`` = ``"BiQuote"``, so the
        reconnect backoff is reset only then. A missing, non-string, empty or
        mismatched identity field makes the handshake invalid. ``feed`` is not
        required to be ``"live"``: WebSocket connection confirmation and
        live-price readiness are separate concepts. ``prices`` snapshot entries
        are validated for inspection only and never enter usable
        ``MarketState``.
        """
        service = payload.get("service")
        provider = payload.get("provider")
        if not isinstance(service, str) or service != _EXPECTED_SERVICE:
            logger.warning(
                "dropping connected handshake with unexpected service identity",
                extra={"service": repr(service), "expected": _EXPECTED_SERVICE},
            )
            return False
        if not isinstance(provider, str) or provider != _EXPECTED_PROVIDER:
            logger.warning(
                "dropping connected handshake with unexpected provider identity",
                extra={"provider": repr(provider), "expected": _EXPECTED_PROVIDER},
            )
            return False
        prices = payload.get("prices")
        snapshot_entries = 0
        if isinstance(prices, dict):
            snapshot_entries = len(prices)
            for symbol, entry in prices.items():
                try:
                    parse_tick_payload(entry)
                except DomainValidationError as exc:
                    logger.warning(
                        "ignoring malformed snapshot entry",
                        extra={"symbol": symbol, "reason": str(exc)},
                    )
        logger.info(
            "price feed connected message received",
            extra={
                "service": service,
                "provider": provider,
                "feed": payload.get("feed"),
                "snapshot_entries": snapshot_entries,
            },
        )
        self._handshaken = True
        return True
