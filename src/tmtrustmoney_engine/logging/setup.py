"""Root logger configuration.

One stream handler on the root logger. Human-readable output for local
development, single-line JSON for deployed environments so logs can be shipped
and queried as structured events.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, Final

_LEVELS: Final[frozenset[str]] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

# Attributes every LogRecord already has; anything else was passed via `extra`.
_RESERVED_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()
) | {"message", "asctime", "taskName"}

_HUMAN_FORMAT: Final[str] = "%(asctime)s %(levelname)-8s %(name)s %(message)s"


class JsonFormatter(logging.Formatter):
    """Render a log record as a single-line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED_ATTRIBUTES and not key.startswith("_"):
                payload[key] = value
        if record.exc_info is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", *, json_output: bool = False) -> None:
    """Configure the root logger.

    Args:
        level: Log level name, for example ``"INFO"``.
        json_output: Emit JSON lines instead of human-readable text.

    Raises:
        ValueError: if ``level`` is not a standard logging level name.
    """
    normalised = level.upper()
    if normalised not in _LEVELS:
        raise ValueError(f"unknown log level: {level!r}")

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter() if json_output else logging.Formatter(_HUMAN_FORMAT))

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
        # StreamHandler.close() flushes and detaches the handler without
        # closing the underlying stream; not closing leaks handler resources
        # each time logging is reconfigured (including in tests).
        existing.close()
    root.addHandler(handler)
    root.setLevel(normalised)
