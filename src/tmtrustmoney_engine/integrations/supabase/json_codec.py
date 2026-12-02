"""JSON value typing and codec for the Supabase boundary.

One codec, two directions, one rule: a JSON number never becomes a Python
``float``.

**Decoding** (Supabase → engine). PostgREST returns PostgreSQL ``numeric``
values as JSON numbers. ``json.loads(..., parse_float=Decimal)`` decodes every
fractional or exponent number straight from its literal text, so a price of
``0.25`` is ``Decimal("0.25")`` and never passes through binary floating point.
Integers stay ``int``, strings stay ``str``, booleans and null are unchanged, and
the decoded tree is validated before it leaves this module — a ``float`` cannot
appear, and neither can a non-string object key. Non-standard JSON constants
(``NaN``, ``Infinity``, ``-Infinity``) are rejected rather than accepted.

**Encoding** (engine → Supabase). There are two distinct numeric concepts and
they are serialised differently on purpose (D-020):

- a PostgreSQL ``numeric`` RPC argument is a decimal *string*
  (:func:`decimal_text`), which PostgREST casts to the declared parameter type;
- a ``Decimal`` inside a ``jsonb`` payload is a JSON *number*
  (:func:`encode_json` writes its decimal text directly), because ``jsonb`` has
  no schema-driven cast and a quoted string would change the stored type.

Encoding is deterministic (insertion order, no whitespace, canonical decimal
text), so retrying the same request object produces a byte-identical body.
``float`` is rejected in both directions: the engine's money rule (D-004) does
not allow it, and accepting it outbound would silently lose precision.

Failures are always :class:`JsonCodecError`: invalid JSON, a rejected value type
and a document or payload too deeply nested for the interpreter (where Python
raises ``RecursionError``) are all normalised into that one type, so no codec
failure can escape the RPC boundary unclassified.

This module performs no I/O. It is the only place that knows how engine values
map to JSON text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Union, cast

# A JSON value as this engine represents it: fractional numbers are Decimal,
# never float. ``dict`` keys are always strings.
JsonValue = Union[  # noqa: UP007 - a self-referencing alias needs the typing form on 3.11
    None, bool, int, Decimal, str, list["JsonValue"], dict[str, "JsonValue"]
]


class JsonCodecError(ValueError):
    """Raised when a value cannot be encoded to, or decoded from, JSON."""


def decimal_text(value: Decimal) -> str:
    """Return the canonical plain decimal text of a finite ``Decimal``.

    ``format(value, "f")`` never uses exponent notation and preserves trailing
    zeros, so ``Decimal("1E+2")`` becomes ``"100"`` and ``Decimal("1.50")`` stays
    ``"1.50"``. Non-finite values are rejected: they are not valid JSON and not
    a financial value.
    """
    if not value.is_finite():
        raise JsonCodecError("numeric values must be finite decimals")
    return format(value, "f")


def normalize_json_value(value: object) -> JsonValue:
    """Validate and copy an outbound payload, keeping ``Decimal`` as ``Decimal``.

    Used for ``jsonb`` payloads: the result is encoded later as JSON numbers.
    ``Decimal`` stays a ``Decimal`` (it is *not* stringified here), ``float`` is
    rejected, and JSON object keys must be strings rather than being coerced.

    Raises:
        JsonCodecError: the value is not representable as JSON, is cyclic, or is
            nested too deeply for the interpreter (a ``RecursionError`` is
            normalised into the codec's own error type).
    """
    try:
        return _normalize(value)
    except RecursionError as exc:
        raise JsonCodecError("JSON value is cyclic or nested too deeply") from exc


def _normalize(value: object) -> JsonValue:
    """Recursive body of :func:`normalize_json_value`."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        decimal_text(value)
        return value
    if isinstance(value, float):
        raise JsonCodecError("float is not a financial value type; use Decimal")
    if isinstance(value, Mapping):
        normalized: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise JsonCodecError("JSON object keys must be strings")
            normalized[key] = _normalize(item)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    raise JsonCodecError(f"unsupported JSON value type: {type(value).__name__}")


def encode_json(value: JsonValue) -> str:
    """Encode a JSON value deterministically, writing ``Decimal`` as a number.

    Raises:
        JsonCodecError: the value is not representable as JSON, is cyclic, or is
            nested too deeply for the interpreter.
    """
    try:
        return _encode(value)
    except RecursionError as exc:
        raise JsonCodecError("JSON value is cyclic or nested too deeply") from exc


def _encode(value: object) -> str:
    """Encode an arbitrary outbound value, rejecting anything JSON cannot carry.

    ``object`` rather than :data:`JsonValue` on purpose: a ``float`` is outside
    the declared type, so the runtime guard must stay visible (and reachable) to
    both the type checker and the caller.
    """
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, float):
        raise JsonCodecError("float is not a financial value type; use Decimal")
    if isinstance(value, Mapping):
        parts: list[str] = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise JsonCodecError("JSON object keys must be strings")
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + _encode(item))
        return "{" + ",".join(parts) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    raise JsonCodecError(f"unsupported JSON value type: {type(value).__name__}")


def decode_json(text: str) -> JsonValue:
    """Decode JSON text without ever producing a ``float``.

    Raises:
        JsonCodecError: the text is not valid JSON, uses a non-standard constant
            such as ``NaN``, or contains a value outside :data:`JsonValue`.
    """
    try:
        parsed: object = json.loads(text, parse_float=Decimal, parse_constant=_reject_constant)
        _validate_decoded(parsed)
    except JsonCodecError:
        raise
    except RecursionError as exc:
        # The interpreter's nesting limit is the depth bound; a document deep
        # enough to hit it is a malformed response, not an engine failure.
        raise JsonCodecError("response JSON is nested too deeply") from exc
    except ValueError as exc:
        raise JsonCodecError("response was not valid JSON") from exc

    return cast(JsonValue, parsed)


def _reject_constant(name: str) -> JsonValue:
    """Reject ``NaN``/``Infinity``/``-Infinity`` instead of decoding them."""
    raise JsonCodecError(f"non-standard JSON constant {name!r} is not accepted")


def _validate_decoded(value: object) -> None:
    """Reject anything a decoded JSON document must not contain in this engine."""
    if value is None or isinstance(value, (bool, int, str, Decimal)):
        return
    if isinstance(value, float):
        raise JsonCodecError("JSON numbers must be decoded as Decimal, never float")
    if isinstance(value, list):
        for item in value:
            _validate_decoded(item)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise JsonCodecError("JSON object keys must be strings")
            _validate_decoded(item)
        return
    raise JsonCodecError(f"unsupported decoded JSON type: {type(value).__name__}")
