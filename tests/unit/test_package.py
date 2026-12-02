"""Smoke tests proving the package skeleton imports cleanly."""

from __future__ import annotations

import importlib
import importlib.metadata
from pathlib import Path

import pytest

import tmtrustmoney_engine

SUBPACKAGES = [
    "tmtrustmoney_engine.app",
    "tmtrustmoney_engine.config",
    "tmtrustmoney_engine.domain",
    "tmtrustmoney_engine.events",
    "tmtrustmoney_engine.financial",
    "tmtrustmoney_engine.health",
    "tmtrustmoney_engine.integrations",
    "tmtrustmoney_engine.integrations.supabase",
    "tmtrustmoney_engine.liquidation",
    "tmtrustmoney_engine.logging",
    "tmtrustmoney_engine.marketdata",
    "tmtrustmoney_engine.orders",
    "tmtrustmoney_engine.state",
]

MODULES = [
    "tmtrustmoney_engine.__main__",
    "tmtrustmoney_engine.app.composition",
    "tmtrustmoney_engine.app.lifecycle",
    "tmtrustmoney_engine.config.secrets",
    "tmtrustmoney_engine.config.settings",
    "tmtrustmoney_engine.domain.models",
    "tmtrustmoney_engine.events.queue",
    "tmtrustmoney_engine.events.recovery",
    "tmtrustmoney_engine.financial.processor",
    "tmtrustmoney_engine.health.monitor",
    "tmtrustmoney_engine.integrations.supabase.contracts",
    "tmtrustmoney_engine.integrations.supabase.errors",
    "tmtrustmoney_engine.integrations.supabase.json_codec",
    "tmtrustmoney_engine.integrations.supabase.rpc",
    "tmtrustmoney_engine.liquidation.processor",
    "tmtrustmoney_engine.logging.setup",
    "tmtrustmoney_engine.marketdata.client",
    "tmtrustmoney_engine.orders.processor",
    "tmtrustmoney_engine.state.account_state",
    "tmtrustmoney_engine.state.market_state",
]


def test_package_declares_a_version() -> None:
    assert tmtrustmoney_engine.__version__


def test_version_matches_installed_metadata() -> None:
    assert importlib.metadata.version("tmtrustmoney-engine-v2") == tmtrustmoney_engine.__version__


def test_py_typed_marker_is_present() -> None:
    module_file = tmtrustmoney_engine.__file__

    assert module_file is not None
    assert (Path(module_file).parent / "py.typed").is_file()


@pytest.mark.parametrize("module_name", SUBPACKAGES + MODULES)
def test_module_imports(module_name: str) -> None:
    assert importlib.import_module(module_name) is not None
