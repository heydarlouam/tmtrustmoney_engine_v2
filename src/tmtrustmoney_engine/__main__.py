"""Executable entry point: ``python -m tmtrustmoney_engine``.

Loads configuration, configures logging, starts the engine and blocks until the
process receives SIGINT or SIGTERM, then shuts down in an orderly way.

Process exit codes are part of the operational contract:

- ``0`` — clean start and clean shutdown;
- ``2`` — configuration is missing or invalid (the engine never started);
- ``3`` — start-up failed; partially started components were cleaned up;
- ``4`` — shutdown failed;
- ``5`` — shutdown was aborted by a second termination signal.

Signals: the first SIGINT/SIGTERM requests a graceful shutdown. A second signal
while shutdown is in progress escalates: the in-flight shutdown is cancelled and
the process exits with code 5 instead of hanging indefinitely.

Error messages name the failure type and message and never include
configuration values; credentials are handled as
:class:`~tmtrustmoney_engine.config.secrets.Secret` and are not logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from typing import Protocol

from tmtrustmoney_engine.app.composition import build_application
from tmtrustmoney_engine.config.settings import (
    ConfigurationError,
    Settings,
    is_production_environment,
)
from tmtrustmoney_engine.logging.setup import configure_logging

logger = logging.getLogger("tmtrustmoney_engine")

EXIT_OK = 0
EXIT_CONFIGURATION_ERROR = 2
EXIT_STARTUP_FAILURE = 3
EXIT_SHUTDOWN_FAILURE = 4
EXIT_SHUTDOWN_ABORTED = 5


class RunnableEngine(Protocol):
    """The part of :class:`Application` the entry point drives."""

    async def start(self) -> None:
        """Start the engine."""
        ...

    async def stop(self) -> None:
        """Stop the engine."""
        ...


class TerminationSignalGate:
    """Translate termination signals into a stop request, then an escalation."""

    def __init__(self) -> None:
        self.stop_requested = asyncio.Event()
        self.escalated = asyncio.Event()

    def handle(self, signum: int) -> None:
        """Handle one termination signal."""
        if self.stop_requested.is_set():
            logger.warning(
                "second termination signal received; aborting graceful shutdown",
                extra={"signal": signum},
            )
            self.escalated.set()
            return

        logger.info(
            "termination signal received; shutting down",
            extra={"signal": signum},
        )
        self.stop_requested.set()

    def install(self, loop: asyncio.AbstractEventLoop) -> None:
        """Install handlers for SIGINT and SIGTERM where the platform allows it."""
        for signal_number in (signal.SIGINT, signal.SIGTERM):
            # Not supported on every platform / thread; running without graceful
            # signal handling is acceptable, crashing is not.
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(signal_number, self.handle, signal_number)


async def _run(
    settings: Settings,
    *,
    application: RunnableEngine | None = None,
    gate: TerminationSignalGate | None = None,
) -> int:
    """Run the engine until a termination signal is received, then clean up."""
    engine = application if application is not None else build_application(settings)
    signal_gate = gate if gate is not None else TerminationSignalGate()

    if gate is None:
        signal_gate.install(asyncio.get_running_loop())

    startup_failed = False
    exit_code = EXIT_OK

    try:
        try:
            await engine.start()
            await signal_gate.stop_requested.wait()
        except asyncio.CancelledError:
            logger.info("engine run cancelled; shutting down")
        except Exception as exc:
            startup_failed = True
            exit_code = EXIT_STARTUP_FAILURE
            logger.error(
                "engine failed to start",
                extra={
                    "engine_id": settings.engine_id,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )
            logger.debug("startup failure traceback", exc_info=exc)
    finally:
        shutdown_code = await _shutdown(engine, gate=signal_gate)

    if startup_failed:
        if shutdown_code != EXIT_OK:
            logger.error(
                "cleanup after failed startup also failed",
                extra={
                    "engine_id": settings.engine_id,
                    "cleanup_exit_code": shutdown_code,
                },
            )
        return exit_code

    return shutdown_code


async def _shutdown(engine: RunnableEngine, *, gate: TerminationSignalGate) -> int:
    """Stop the engine, unless a second termination signal aborts the shutdown."""

    async def stop_engine() -> None:
        await engine.stop()

    async def wait_for_escalation() -> None:
        await gate.escalated.wait()

    stop_task = asyncio.create_task(stop_engine())
    escalation_task = asyncio.create_task(wait_for_escalation())

    done, pending = await asyncio.wait(
        {stop_task, escalation_task},
        return_when=asyncio.FIRST_COMPLETED,
    )

    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    if stop_task in done:
        if stop_task.cancelled():
            logger.error("engine shutdown was cancelled")
            return EXIT_SHUTDOWN_FAILURE

        error = stop_task.exception()
        if error is not None:
            logger.error(
                "engine shutdown failed",
                extra={"error_type": type(error).__name__, "error": str(error)},
            )
            logger.debug("shutdown failure traceback", exc_info=error)
            return EXIT_SHUTDOWN_FAILURE

        return EXIT_OK

    logger.error("shutdown did not complete; aborted after second termination signal")
    return EXIT_SHUTDOWN_ABORTED


def main() -> int:
    """Configure and run the engine, returning a process exit code."""
    try:
        settings = Settings.from_env()
    except ConfigurationError as exc:
        configure_logging("INFO", json_output=is_production_environment())
        logger.error("invalid configuration: %s", exc)
        return EXIT_CONFIGURATION_ERROR

    configure_logging(settings.log_level, json_output=settings.is_production)

    try:
        return asyncio.run(_run(settings))
    except KeyboardInterrupt:
        logger.warning("engine interrupted before shutdown completed")
        return EXIT_SHUTDOWN_ABORTED


if __name__ == "__main__":
    raise SystemExit(main())
