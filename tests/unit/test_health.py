"""Tests for the health monitor."""

from __future__ import annotations

import pytest

from tmtrustmoney_engine.health.monitor import EngineState, HealthMonitor


class FakeClock:
    """Deterministic monotonic clock for tests."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_starts_in_starting_state_and_is_neither_healthy_nor_ready() -> None:
    monitor = HealthMonitor(clock=FakeClock())
    snapshot = monitor.snapshot()

    assert snapshot.state is EngineState.STARTING
    assert snapshot.checks == {}
    assert snapshot.healthy is False
    assert snapshot.ready is False


def test_running_without_required_checks_is_not_ready() -> None:
    monitor = HealthMonitor(clock=FakeClock())
    monitor.set_state(EngineState.RUNNING)

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.RUNNING
    assert snapshot.healthy is True
    assert snapshot.ready is False


def test_required_checks_control_readiness() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.set_state(EngineState.RUNNING)

    assert monitor.snapshot().ready is False

    monitor.record_check("price_feed", healthy=True)

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.RUNNING
    assert snapshot.healthy is True
    assert snapshot.ready is True


def test_failing_required_check_degrades_the_engine_and_keeps_the_reason() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.set_state(EngineState.RUNNING)
    monitor.record_check("price_feed", healthy=True)

    monitor.record_check("price_feed", healthy=False, reason="quote older than tolerance")

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.DEGRADED
    assert snapshot.healthy is False
    assert snapshot.ready is False
    assert snapshot.checks["price_feed"].reason == "quote older than tolerance"


def test_passing_required_check_restores_running() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.set_state(EngineState.RUNNING)
    monitor.record_check("price_feed", healthy=False)
    assert monitor.snapshot().state is EngineState.DEGRADED

    monitor.record_check("price_feed", healthy=True)

    assert monitor.snapshot().state is EngineState.RUNNING
    assert monitor.snapshot().ready is True


def test_non_required_failure_does_not_degrade_but_is_unhealthy() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.set_state(EngineState.RUNNING)
    monitor.record_check("price_feed", healthy=True)

    monitor.record_check("diagnostics", healthy=False, reason="exporter unreachable")

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.RUNNING
    assert snapshot.healthy is False
    assert snapshot.ready is True


def test_failed_state_is_neither_healthy_nor_ready() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.set_state(EngineState.RUNNING)
    monitor.record_check("price_feed", healthy=True)

    monitor.set_state(EngineState.FAILED)

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.FAILED
    assert snapshot.healthy is False
    assert snapshot.ready is False


def test_degradation_is_not_recomputed_in_terminal_states() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))

    monitor.set_state(EngineState.FAILED)
    monitor.record_check("price_feed", healthy=True)

    assert monitor.snapshot().state is EngineState.FAILED


def test_check_result_records_its_timestamp() -> None:
    clock = FakeClock()
    monitor = HealthMonitor(clock=clock, required_checks=("price_feed",))

    clock.now = 250.0
    monitor.record_check("price_feed", healthy=True)

    assert monitor.snapshot().checks["price_feed"].checked_at == 250.0


def test_uptime_tracks_clock_and_resets_on_starting() -> None:
    clock = FakeClock()
    monitor = HealthMonitor(clock=clock)
    monitor.set_state(EngineState.RUNNING)

    clock.now += 30.0
    assert monitor.snapshot().uptime_seconds == pytest.approx(30.0)

    clock.now += 5.0
    monitor.set_state(EngineState.STARTING)
    assert monitor.snapshot().uptime_seconds == pytest.approx(0.0)


def test_snapshot_is_isolated_from_later_changes() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.record_check("price_feed", healthy=True)
    snapshot = monitor.snapshot()

    monitor.record_check("supabase", healthy=False)

    assert set(snapshot.checks) == {"price_feed"}
    assert snapshot.required_checks == ("price_feed",)


def test_blank_check_name_is_rejected() -> None:
    monitor = HealthMonitor(clock=FakeClock())

    with pytest.raises(ValueError, match="must not be empty"):
        monitor.record_check("  ", healthy=True)


def test_blank_required_check_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        HealthMonitor(clock=FakeClock(), required_checks=("price_feed", " "))


def test_transition_to_running_reconciles_failed_pre_startup_required_check() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.record_check("price_feed", healthy=False, reason="disconnected")
    assert monitor.snapshot().state is EngineState.STARTING

    monitor.set_state(EngineState.RUNNING)

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.DEGRADED
    assert snapshot.healthy is False
    assert snapshot.ready is False
    assert snapshot.checks["price_feed"].reason == "disconnected"


def test_transition_to_running_stays_running_when_required_checks_passed() -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.record_check("price_feed", healthy=True)
    assert monitor.snapshot().state is EngineState.STARTING

    monitor.set_state(EngineState.RUNNING)

    snapshot = monitor.snapshot()
    assert snapshot.state is EngineState.RUNNING
    assert snapshot.healthy is True
    assert snapshot.ready is True


@pytest.mark.parametrize(
    "target",
    [EngineState.FAILED, EngineState.STOPPING, EngineState.STOPPED],
)
def test_transition_to_terminal_states_is_not_reconciled(target: EngineState) -> None:
    monitor = HealthMonitor(clock=FakeClock(), required_checks=("price_feed",))
    monitor.record_check("price_feed", healthy=False)

    monitor.set_state(target)

    assert monitor.snapshot().state is target
