"""Tests for the executable entry point and its signal handling."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

import tmtrustmoney_engine
from tmtrustmoney_engine.__main__ import (
    EXIT_CONFIGURATION_ERROR,
    EXIT_OK,
    EXIT_SHUTDOWN_ABORTED,
    EXIT_SHUTDOWN_FAILURE,
    EXIT_STARTUP_FAILURE,
    TerminationSignalGate,
    _run,
    main,
)
from tmtrustmoney_engine.config.settings import ConfigurationError, Settings

SRC_ROOT = Path(tmtrustmoney_engine.__file__).resolve().parents[1]


def _settings() -> Settings:
    return Settings.from_env(
        {
            "TM_SUPABASE_URL": "https://example.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "entry-point-secret-key",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-test",
        }
    )


class StubEngine:
    """Minimal engine standing in for :class:`Application`."""

    def __init__(
        self,
        *,
        start_error: Exception | None = None,
        stop_error: Exception | None = None,
        stop_hangs: bool = False,
    ) -> None:
        self.start_calls = 0
        self.stop_calls = 0
        self.start_error = start_error
        self.stop_error = stop_error
        self.stop_hangs = stop_hangs

    async def start(self) -> None:
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error

    async def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_hangs:
            await asyncio.Event().wait()
        if self.stop_error is not None:
            raise self.stop_error


def _gate(*, stopped: bool = False) -> TerminationSignalGate:
    gate = TerminationSignalGate()
    if stopped:
        gate.stop_requested.set()
    return gate


def test_graceful_shutdown_returns_ok() -> None:
    engine = StubEngine()

    assert asyncio.run(_run(_settings(), application=engine, gate=_gate(stopped=True))) == EXIT_OK
    assert engine.start_calls == 1
    assert engine.stop_calls == 1


def test_startup_failure_is_cleaned_up_and_returns_startup_code() -> None:
    engine = StubEngine(start_error=RuntimeError("supabase unreachable"))

    assert asyncio.run(_run(_settings(), application=engine, gate=_gate())) == EXIT_STARTUP_FAILURE
    assert engine.stop_calls == 1


def test_startup_failure_is_logged_structurally_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = StubEngine(start_error=RuntimeError("supabase unreachable"))

    with caplog.at_level(logging.ERROR, logger="tmtrustmoney_engine"):
        code = asyncio.run(_run(_settings(), application=engine, gate=_gate()))

    assert code == EXIT_STARTUP_FAILURE
    records = [
        record for record in caplog.records if record.getMessage() == "engine failed to start"
    ]
    assert records
    assert getattr(records[0], "error_type", None) == "RuntimeError"
    assert getattr(records[0], "engine_id", None) == "engine-test"
    assert "entry-point-secret-key" not in caplog.text


def test_shutdown_failure_returns_shutdown_code() -> None:
    engine = StubEngine(stop_error=RuntimeError("supabase down"))

    assert asyncio.run(_run(_settings(), application=engine, gate=_gate(stopped=True))) == (
        EXIT_SHUTDOWN_FAILURE
    )


def test_second_signal_aborts_a_stuck_shutdown() -> None:
    engine = StubEngine(stop_hangs=True)
    gate = _gate(stopped=True)
    gate.escalated.set()

    started_at = time.monotonic()
    code = asyncio.run(_run(_settings(), application=engine, gate=gate))
    elapsed = time.monotonic() - started_at

    assert code == EXIT_SHUTDOWN_ABORTED
    assert elapsed < 5.0


def test_signal_gate_escalates_only_on_the_second_signal() -> None:
    gate = TerminationSignalGate()

    gate.handle(signal.SIGTERM)
    assert gate.stop_requested.is_set()
    assert gate.escalated.is_set() is False

    gate.handle(signal.SIGINT)
    assert gate.stop_requested.is_set()
    assert gate.escalated.is_set() is True


def _fail_from_env(environ: Mapping[str, str] | None = None) -> Settings:
    raise ConfigurationError("Missing required environment variables: TM_SUPABASE_URL")


def test_configuration_error_returns_documented_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Settings, "from_env", _fail_from_env)

    assert main() == EXIT_CONFIGURATION_ERROR


def test_configuration_error_in_production_is_logged_as_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TM_ENVIRONMENT", "production")
    monkeypatch.setattr(Settings, "from_env", _fail_from_env)

    assert main() == EXIT_CONFIGURATION_ERROR

    lines = capsys.readouterr().out.strip().splitlines()
    payload = json.loads(lines[-1])
    assert payload["level"] == "ERROR"
    assert "invalid configuration" in payload["message"]


def _engine_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.update(
        {
            "TM_SUPABASE_URL": "https://example.supabase.co",
            "TM_SUPABASE_SERVICE_KEY": "subprocess-secret-key",
            "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            "TM_ENGINE_ID": "engine-subprocess",
            "TM_PRICE_STARTUP_TIMEOUT_SECONDS": "0.5",
            "PYTHONPATH": str(SRC_ROOT),
        }
    )
    return environment


def _run_entry_point_then(signal_number: int) -> str:
    process = subprocess.Popen(
        [sys.executable, "-m", "tmtrustmoney_engine"],
        env=_engine_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    output: list[str] = []
    running = threading.Event()

    def pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output.append(line)
            if "engine running" in line:
                running.set()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        assert running.wait(timeout=20), "engine never reported running: " + "".join(output)
        process.send_signal(signal_number)
        process.wait(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        reader.join(timeout=5)

    text = "".join(output)
    assert process.returncode == 0, text
    return text


@pytest.mark.parametrize("signal_number", [signal.SIGTERM, signal.SIGINT])
def test_entry_point_shuts_down_cleanly_on_signal(signal_number: int) -> None:
    output = _run_entry_point_then(signal_number)

    assert "engine starting" in output
    assert "supabase client started" in output
    assert "engine stopping" in output
    assert "supabase client stopped" in output
    assert "engine stopped" in output
    assert "subprocess-secret-key" not in output
