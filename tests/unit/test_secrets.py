"""Tests for the redacting secret value type."""

from __future__ import annotations

import dataclasses
import json

from tmtrustmoney_engine.config.secrets import Secret


def test_value_is_redacted_from_every_implicit_representation() -> None:
    secret = Secret.from_value("super-secret")

    assert "super-secret" not in repr(secret)
    assert str(secret) == "***"
    assert f"{secret}" == "***"
    assert format(secret, ">10") == "***"
    assert "super-secret" not in f"{secret!r}"


def test_reveal_returns_the_exact_value() -> None:
    assert Secret.from_value("  spaced value  ").reveal() == "  spaced value  "


def test_dataclass_serialisation_does_not_leak_the_value() -> None:
    @dataclasses.dataclass(frozen=True)
    class Holder:
        secret: Secret

    holder = Holder(secret=Secret.from_value("super-secret"))

    assert "super-secret" not in str(holder)
    assert "super-secret" not in repr(holder)
    assert "super-secret" not in str(dataclasses.asdict(holder))
    assert "super-secret" not in json.dumps(dataclasses.asdict(holder), default=str)
