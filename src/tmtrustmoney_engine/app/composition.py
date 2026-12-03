"""Composition root for the engine's runtime object graph.

This module is the only place that builds components from configuration and
hands them to :class:`~tmtrustmoney_engine.app.lifecycle.Application`. It wires
the Supabase client (Phase 2) and the price feed component (Phase 4.5): one
``MarketState`` shared by the price feed client and its component, one
``PriceFeedClient``, and one ``PriceFeedComponent`` reporting the required
``price_feed`` health check. It also builds the single in-memory
``AccountState`` (Phase 5.2); that container is not a lifecycle component, so
it is not wired into the ``Application`` and has no consumers yet.

Adding a component means adding it here (and to the health monitor's required
checks when its readiness must gate the engine), not in ``__main__``.
"""

from __future__ import annotations

from tmtrustmoney_engine.app.lifecycle import Application
from tmtrustmoney_engine.app.price_feed_component import (
    PRICE_FEED_HEALTH_CHECK,
    PriceFeedComponent,
)
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import HealthMonitor
from tmtrustmoney_engine.integrations.supabase.rpc import (
    SUPABASE_HEALTH_CHECK,
    SupabaseClient,
)
from tmtrustmoney_engine.marketdata.price_feed_client import PriceFeedClient
from tmtrustmoney_engine.state.account_state import AccountState
from tmtrustmoney_engine.state.market_state import MarketState


def build_health_monitor() -> HealthMonitor:
    """Create the monitor with the checks this phase can report."""
    return HealthMonitor(required_checks=(SUPABASE_HEALTH_CHECK, PRICE_FEED_HEALTH_CHECK))


def build_supabase_client(
    settings: Settings, *, monitor: HealthMonitor | None = None
) -> SupabaseClient:
    """Create the process-wide Supabase client from validated settings."""
    return SupabaseClient(
        url=settings.supabase_url,
        service_key=settings.supabase_service_key,
        monitor=monitor,
    )


def build_market_state(settings: Settings) -> MarketState:
    """Create the single in-memory market state from validated settings."""
    return MarketState(staleness_seconds=settings.price_staleness_seconds)


def build_account_state() -> AccountState:
    """Create the single in-memory account state.

    ``AccountState`` is a synchronous container, not a lifecycle component: it
    has no ``start``/``stop`` and is intentionally not wired into the
    ``Application`` (which holds only lifecycle components) and has no
    consumers yet. Building it here gives order/financial/liquidation
    processing a single construction point (Phase 5.2; D-027).
    """
    return AccountState()


def build_price_feed_client(settings: Settings, state: MarketState) -> PriceFeedClient:
    """Create the price feed client publishing into ``state``."""
    return PriceFeedClient(url=settings.price_feed_url, state=state)


def build_price_feed_component(
    settings: Settings,
    *,
    monitor: HealthMonitor | None = None,
    state: MarketState | None = None,
    client: PriceFeedClient | None = None,
) -> PriceFeedComponent:
    """Build the price feed component: client + shared state + health.

    Exactly one ``MarketState`` is created and shared by the client and the
    component; an injected client must reference the same state instance.
    """
    market_state = state if state is not None else build_market_state(settings)
    feed_client = client if client is not None else build_price_feed_client(settings, market_state)
    if feed_client.state is not market_state:
        raise ValueError("an injected price feed client must share the component's market state")
    return PriceFeedComponent(
        settings=settings,
        state=market_state,
        client=feed_client,
        monitor=monitor,
    )


def build_application(
    settings: Settings,
    *,
    monitor: HealthMonitor | None = None,
    supabase_client: SupabaseClient | None = None,
    price_feed_component: PriceFeedComponent | None = None,
) -> Application:
    """Build the application graph: monitor, then Supabase client and price feed.

    An injected client must report into the monitor used by this application;
    otherwise the declared checks could never be reported and the engine would
    silently run without the readiness signal it advertises. The price feed
    component must report into the same monitor and share the state it was built
    with. Components are wired in dependency order: Supabase client first, then
    the price feed component.

    Raises:
        ValueError: if an injected client/component reports into a different
            monitor or shares a different market state.
    """
    health = monitor if monitor is not None else build_health_monitor()
    client = (
        supabase_client
        if supabase_client is not None
        else build_supabase_client(settings, monitor=health)
    )
    if client.monitor is not health:
        raise ValueError(
            "an injected Supabase client must report into the application's health monitor"
        )
    feed = (
        price_feed_component
        if price_feed_component is not None
        else build_price_feed_component(settings, monitor=health)
    )
    if feed.monitor is not health:
        raise ValueError(
            "an injected price feed component must report into the application's health monitor"
        )
    return Application(settings, monitor=health, components=(client, feed))
