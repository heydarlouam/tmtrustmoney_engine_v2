"""Health monitor.

Tracks the engine lifecycle state and a small set of named readiness checks. It
performs no I/O: components report their own state here, and the diagnostics
layer reads snapshots from it.

Two questions are kept separate:

- ``healthy`` - the engine is running and no recorded check is failing;
- ``ready`` - the engine is running and every *declared* required check has
  reported a pass. An engine with no declared checks is never ready, so a
  process that has not wired its readiness checks cannot look ready by
  accident.

A required check that fails while running moves the state to ``DEGRADED``; when
it passes again the state returns to ``RUNNING``. ``FAILED`` is terminal for the
current run: entering it does not reset on a later check.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum


class EngineState(StrEnum):
    """Lifecycle state of one engine process."""

    STARTING = "starting"
    RUNNING = "running"
    DEGRADED = "degraded"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of one named readiness check."""

    name: str
    healthy: bool
    reason: str | None
    checked_at: float


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    """Point-in-time view of engine health."""

    state: EngineState
    uptime_seconds: float
    checks: Mapping[str, CheckResult]
    required_checks: tuple[str, ...]

    @property
    def healthy(self) -> bool:
        """Whether the engine is running and no recorded check is failing."""
        return self.state is EngineState.RUNNING and all(
            result.healthy for result in self.checks.values()
        )

    @property
    def ready(self) -> bool:
        """Whether every declared required check has reported a pass while running."""
        if self.state is not EngineState.RUNNING:
            return False
        if not self.required_checks:
            return False
        return all(
            name in self.checks and self.checks[name].healthy for name in self.required_checks
        )


class HealthMonitor:
    """In-memory health state for components to report into."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        required_checks: Iterable[str] = (),
    ) -> None:
        names = tuple(name.strip() for name in required_checks)
        if any(not name for name in names):
            raise ValueError("required health check names must not be empty")

        self._clock = clock
        self._required = names
        self._state = EngineState.STARTING
        self._started_at = clock()
        self._checks: dict[str, CheckResult] = {}

    @property
    def state(self) -> EngineState:
        """Current lifecycle state."""
        return self._state

    @property
    def required_checks(self) -> tuple[str, ...]:
        """Names this process must report before it can be ready."""
        return self._required

    def set_state(self, state: EngineState) -> None:
        """Move to a new lifecycle state.

        Entering ``STARTING`` restarts the uptime measurement, so a restarted
        application does not report the uptime of the previous run. Entering
        ``RUNNING`` immediately reconciles already-recorded required checks, so
        an unhealthy check recorded while ``STARTING`` degrades the engine
        (``DEGRADED``) the moment it becomes running instead of leaving a
        transient healthy/ready ``RUNNING`` window.
        """
        if state is EngineState.STARTING:
            self._started_at = self._clock()
        self._state = state
        if state is EngineState.RUNNING:
            self._refresh_degradation()

    def record_check(self, name: str, *, healthy: bool, reason: str | None = None) -> None:
        """Record the outcome of the named readiness check.

        ``reason`` is free-form diagnostic text and must not contain secrets.

        Raises:
            ValueError: if ``name`` is empty.
        """
        if not name.strip():
            raise ValueError("health check name must not be empty")
        self._checks[name] = CheckResult(
            name=name,
            healthy=healthy,
            reason=reason,
            checked_at=self._clock(),
        )
        self._refresh_degradation()

    def snapshot(self) -> HealthSnapshot:
        """Return an immutable snapshot of the current health state."""
        return HealthSnapshot(
            state=self._state,
            uptime_seconds=max(0.0, self._clock() - self._started_at),
            checks=dict(self._checks),
            required_checks=self._required,
        )

    def _refresh_degradation(self) -> None:
        """Reflect required-check outcomes in the running/degraded state."""
        if self._state not in (EngineState.RUNNING, EngineState.DEGRADED):
            return

        failing = any(
            name in self._checks and not self._checks[name].healthy for name in self._required
        )
        complete = bool(self._required) and all(name in self._checks for name in self._required)

        if failing:
            self._state = EngineState.DEGRADED
        elif complete:
            self._state = EngineState.RUNNING
