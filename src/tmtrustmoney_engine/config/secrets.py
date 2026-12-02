"""Secret values that do not print themselves.

A :class:`Secret` wraps a sensitive string and redacts it from ``repr``, ``str``,
``format`` and therefore from serialisation helpers such as
``dataclasses.asdict``. The real value is only available through an explicit
:meth:`Secret.reveal` call at the point where a client needs it.

``Secret`` is deliberately **not** a dataclass: ``dataclasses.asdict`` recurses
into dataclass values, which would turn a nested secret into a plain
``{"_value": "..."}`` mapping and defeat the redaction. As a plain object it is
copied opaquely instead.

This module contains no I/O and no configuration logic; it exists so that a
configuration object can be logged, copied or dumped without leaking
credentials.
"""

from __future__ import annotations

REDACTED: str = "***"


class Secret:
    """A string that is hidden from every implicit representation."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    @classmethod
    def from_value(cls, value: str) -> Secret:
        """Wrap ``value`` without modifying it."""
        return cls(value)

    def reveal(self) -> str:
        """Return the underlying value; call this only where it is required."""
        return self._value

    def __repr__(self) -> str:
        return f"Secret({REDACTED})"

    def __str__(self) -> str:
        return REDACTED

    def __format__(self, format_spec: str) -> str:
        return REDACTED

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return self._value == other._value

    def __hash__(self) -> int:
        return hash(self._value)
