"""Tests for logging configuration."""

from __future__ import annotations

import json
import logging
import sys
from decimal import Decimal
from typing import Any

import pytest

from tmtrustmoney_engine.logging.setup import JsonFormatter, configure_logging


def _record(**extra: Any) -> logging.LogRecord:
    record = logging.LogRecord(
        name="tmtrustmoney_engine.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="engine %s",
        args=("running",),
        exc_info=None,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def _exception_record() -> logging.LogRecord:
    try:
        raise ValueError("boom")
    except ValueError:
        record = _record()
        record.exc_info = sys.exc_info()
    return record


class ClosingHandler(logging.Handler):
    """Handler that records whether it was closed."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    def emit(self, record: logging.LogRecord) -> None:
        """Accept records without writing them anywhere."""

    def close(self) -> None:
        self.closed = True
        super().close()


def test_json_formatter_emits_structured_line() -> None:
    payload = json.loads(JsonFormatter().format(_record(engine_id="engine-a")))

    assert payload["level"] == "INFO"
    assert payload["logger"] == "tmtrustmoney_engine.test"
    assert payload["message"] == "engine running"
    assert payload["engine_id"] == "engine-a"
    assert "timestamp" in payload


def test_json_formatter_keeps_internal_attributes_out() -> None:
    payload = json.loads(JsonFormatter().format(_record()))

    assert "msg" not in payload
    assert "levelno" not in payload
    assert "pathname" not in payload


def test_json_formatter_includes_the_exception() -> None:
    payload = json.loads(JsonFormatter().format(_exception_record()))

    assert "ValueError: boom" in payload["exception"]


def test_json_formatter_serialises_decimal_as_a_string() -> None:
    payload = json.loads(JsonFormatter().format(_record(amount=Decimal("1.10"))))

    assert payload["amount"] == "1.10"
    assert isinstance(payload["amount"], str)


def test_configure_logging_sets_level_and_single_handler() -> None:
    root = logging.getLogger()
    original_level = root.level
    try:
        configure_logging("debug")
        configure_logging("warning", json_output=True)

        assert root.level == logging.WARNING
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
    finally:
        root.setLevel(original_level)


def test_configure_logging_closes_replaced_handlers() -> None:
    root = logging.getLogger()
    previous = ClosingHandler()
    root.addHandler(previous)

    configure_logging("INFO")

    assert previous.closed is True
    assert previous not in root.handlers


def test_unknown_level_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown log level"):
        configure_logging("verbose")
