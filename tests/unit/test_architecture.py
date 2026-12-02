"""Layering guard for the dependency rules documented in docs/ARCHITECTURE.md.

These tests parse the source instead of importing it, so they also catch rule
violations inside modules that are still documented placeholders.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "src" / "tmtrustmoney_engine"

ALLOWED_IMPORTS: dict[str, frozenset[str]] = {
    "config": frozenset(),
    "health": frozenset(),
    "logging": frozenset(),
    "domain": frozenset(),
    "state": frozenset({"domain"}),
    "marketdata": frozenset({"domain", "state"}),
    "orders": frozenset({"domain", "state", "financial", "events"}),
    "financial": frozenset({"domain", "events"}),
    "liquidation": frozenset({"domain", "state"}),
    "events": frozenset({"domain"}),
    # Adapters implement the ports owned by the consuming layers and are wired
    # only in the application composition root. They may read validated
    # configuration and report into the health monitor.
    "integrations": frozenset({"config", "health", "domain", "events", "financial", "liquidation"}),
    "app": frozenset(
        {
            "config",
            "health",
            "logging",
            "domain",
            "state",
            "marketdata",
            "orders",
            "financial",
            "liquidation",
            "events",
            "integrations",
        }
    ),
}


def _engine_packages(module: str) -> set[str]:
    parts = module.split(".")
    if len(parts) < 2 or parts[0] != "tmtrustmoney_engine":
        return set()
    return {parts[1]}


def _reads_environment(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in {"environ", "getenv"}
    return isinstance(node, ast.Name) and node.id == "getenv"


def _engine_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found |= _engine_packages(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found |= _engine_packages(alias.name)
    return found


@pytest.mark.parametrize("layer", sorted(ALLOWED_IMPORTS))
def test_layer_imports_stay_within_the_documented_graph(layer: str) -> None:
    imported: set[str] = set()
    for path in sorted((PACKAGE_ROOT / layer).rglob("*.py")):
        imported |= _engine_imports(path)
    imported.discard(layer)

    unexpected = imported - ALLOWED_IMPORTS[layer]
    assert unexpected == set(), f"{layer} imports {sorted(unexpected)}"


def test_only_configuration_reads_the_process_environment() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        relative = path.relative_to(PACKAGE_ROOT)
        if relative.parts[0] == "config":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(_reads_environment(node) for node in ast.walk(tree)):
            offenders.append(str(relative))

    assert offenders == []


def test_processors_do_not_import_concrete_adapters() -> None:
    for layer in ("domain", "state", "orders", "financial", "liquidation", "events"):
        for path in sorted((PACKAGE_ROOT / layer).rglob("*.py")):
            assert "integrations" not in _engine_imports(path), path
