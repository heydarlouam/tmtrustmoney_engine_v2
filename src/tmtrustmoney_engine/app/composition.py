"""Composition root for the engine's runtime object graph.

This module is the only place that builds components from configuration and
hands them to :class:`~tmtrustmoney_engine.app.lifecycle.Application`. Phase 1
left it empty because there was nothing to wire; Phase 2 wires the single
Supabase client and the readiness check it reports into.

Adding a component means adding it here (and to the health monitor's required
checks when its readiness must gate the engine), not in ``__main__``.
"""

from __future__ import annotations

from tmtrustmoney_engine.app.lifecycle import Application
from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import HealthMonitor
from tmtrustmoney_engine.integrations.supabase.rpc import (
    SUPABASE_HEALTH_CHECK,
    SupabaseClient,
)


def build_health_monitor() -> HealthMonitor:
    """Create the monitor with the checks this phase can report."""
    return HealthMonitor(required_checks=(SUPABASE_HEALTH_CHECK,))


def build_supabase_client(
    settings: Settings, *, monitor: HealthMonitor | None = None
) -> SupabaseClient:
    """Create the process-wide Supabase client from validated settings."""
    return SupabaseClient(
        url=settings.supabase_url,
        service_key=settings.supabase_service_key,
        monitor=monitor,
    )


def build_application(
    settings: Settings,
    *,
    monitor: HealthMonitor | None = None,
    supabase_client: SupabaseClient | None = None,
) -> Application:
    """Build the application graph: health monitor plus the Supabase client.

    An injected client must report into the monitor used by this application;
    otherwise the declared ``supabase`` check could never be reported and the
    engine would silently run without the readiness signal it advertises.

    Raises:
        ValueError: if an injected client reports into a different monitor.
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
    return Application(settings, monitor=health, components=(client,))
