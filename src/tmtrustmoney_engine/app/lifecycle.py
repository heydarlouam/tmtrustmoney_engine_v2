"""Application lifecycle.

``Application`` owns start-up and shutdown ordering. Later phases attach the
price feed client, event workers, processors and Supabase clients here, starting
them in dependency order and stopping them in reverse order.

Failure semantics:

- a component is recorded as started only after its ``start()`` returns;
- if any component fails to start, the components already started are stopped
  in reverse order, health moves to ``FAILED``, and the original exception is
  re-raised (and kept on :attr:`Application.failure`). A cleanup failure is
  logged and never replaces the original startup error;
- ``_running`` becomes true only after every component started and the
  ``RUNNING`` health transition succeeded;
- ``stop()`` is idempotent, tolerates an application that never started, and
  always leaves the monitor in a terminal state (``STOPPED`` or ``FAILED``).

Business logic must never live in this module.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Protocol

from tmtrustmoney_engine.config.settings import Settings
from tmtrustmoney_engine.health.monitor import EngineState, HealthMonitor, HealthSnapshot

logger = logging.getLogger(__name__)


class LifecycleComponent(Protocol):
    """A long-running component the application starts and stops."""

    async def start(self) -> None:
        """Acquire resources and begin work. Raising aborts start-up."""
        ...

    async def stop(self) -> None:
        """Release resources. Called at most once per successful start."""
        ...


class ShutdownError(RuntimeError):
    """Raised when one or more components fail to stop."""


class Application:
    """Owns the engine lifecycle and the components attached to it."""

    def __init__(
        self,
        settings: Settings,
        *,
        monitor: HealthMonitor | None = None,
        components: Sequence[LifecycleComponent] = (),
    ) -> None:
        self._settings = settings
        self._monitor = monitor if monitor is not None else HealthMonitor()
        self._components = tuple(components)
        self._started: list[LifecycleComponent] = []
        self._running = False
        self._stopped = False
        self._failure: BaseException | None = None

    @property
    def settings(self) -> Settings:
        """Configuration this process was started with."""
        return self._settings

    @property
    def health(self) -> HealthSnapshot:
        """Current health snapshot, suitable for diagnostics and health probes."""
        return self._monitor.snapshot()

    @property
    def is_running(self) -> bool:
        """Whether the engine is started and in the running state."""
        return self._running

    @property
    def failure(self) -> BaseException | None:
        """The startup exception, if this run failed to start."""
        return self._failure

    async def start(self) -> None:
        """Start every component, then enter the running state.

        Raises:
            RuntimeError: if the application is already running.
            BaseException: the original start-up exception, after cleanup.
        """
        if self._running:
            raise RuntimeError("Application is already running")

        self._monitor.set_state(EngineState.STARTING)
        self._stopped = False
        self._failure = None
        logger.info(
            "engine starting",
            extra={
                "engine_id": self._settings.engine_id,
                "environment": self._settings.environment,
            },
        )

        try:
            for component in self._components:
                await component.start()
                self._started.append(component)
            self._monitor.set_state(EngineState.RUNNING)
        except BaseException as exc:
            self._failure = exc
            self._monitor.set_state(EngineState.FAILED)
            logger.error(
                "engine failed to start",
                extra={
                    "engine_id": self._settings.engine_id,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )
            cleanup_errors = await self._stop_started_components()
            if cleanup_errors:
                logger.error(
                    "cleanup after failed startup reported errors",
                    extra={
                        "engine_id": self._settings.engine_id,
                        "failed_components": len(cleanup_errors),
                        "startup_error_type": type(exc).__name__,
                    },
                )
            raise

        self._running = True
        logger.info("engine running", extra={"engine_id": self._settings.engine_id})

    async def stop(self) -> None:
        """Stop the engine, moving health to a terminal state.

        Safe to call more than once and safe when the engine never started.
        Components are stopped in reverse start order.

        Raises:
            ShutdownError: if a component fails to stop. Health is then
                ``FAILED`` and later calls are no-ops.
        """
        if self._stopped:
            logger.debug("engine already stopped", extra={"engine_id": self._settings.engine_id})
            return

        if not self._running and not self._started:
            self._stopped = True
            if self._monitor.state is EngineState.FAILED:
                logger.info(
                    "engine did not start; nothing to stop",
                    extra={"engine_id": self._settings.engine_id},
                )
            else:
                self._monitor.set_state(EngineState.STOPPED)
                logger.info(
                    "engine stopped without a running start",
                    extra={"engine_id": self._settings.engine_id},
                )
            return

        self._monitor.set_state(EngineState.STOPPING)
        logger.info("engine stopping", extra={"engine_id": self._settings.engine_id})
        self._running = False

        errors = await self._stop_started_components()
        self._stopped = True

        if errors:
            self._monitor.set_state(EngineState.FAILED)
            raise ShutdownError(f"{len(errors)} component(s) failed to stop") from errors[0]

        self._monitor.set_state(EngineState.STOPPED)
        logger.info("engine stopped", extra={"engine_id": self._settings.engine_id})

    async def _stop_started_components(self) -> list[BaseException]:
        """Stop started components in reverse order, collecting failures."""
        errors: list[BaseException] = []
        while self._started:
            component = self._started.pop()
            try:
                await component.stop()
            except Exception as exc:
                errors.append(exc)
                logger.error(
                    "component stop failed",
                    extra={
                        "engine_id": self._settings.engine_id,
                        "component": type(component).__name__,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    },
                )
        return errors
