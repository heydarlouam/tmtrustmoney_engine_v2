"""Tests for the JSON codec: Decimal-preserving decode and deterministic encode."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest

from tmtrustmoney_engine.integrations.supabase.json_codec import (
    JsonCodecError,
    JsonValue,
    decimal_text,
    decode_json,
    encode_json,
    normalize_json_value,
)

# --------------------------------------------------------------------------- #
# Canonical decimal text
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1"), "1"),
        (Decimal("1.50"), "1.50"),
        (Decimal("1E+2"), "100"),
        (Decimal("1E-7"), "0.0000001"),
        (Decimal("-0.00000001"), "-0.00000001"),
        (Decimal("0"), "0"),
        (Decimal("-0"), "-0"),
    ],
)
def test_decimal_text_is_canonical_and_never_uses_exponent_notation(
    value: Decimal, expected: str
) -> None:
    assert decimal_text(value) == expected


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_non_finite_decimals_are_rejected(value: Decimal) -> None:
    with pytest.raises(JsonCodecError):
        decimal_text(value)


# --------------------------------------------------------------------------- #
# Decoding
# --------------------------------------------------------------------------- #


def test_json_fractional_numbers_decode_as_decimal() -> None:
    payload = decode_json('{"size": 0.25, "price": 1e3, "total": -10.500}')

    assert isinstance(payload, dict)
    assert payload["size"] == Decimal("0.25")
    assert isinstance(payload["size"], Decimal)
    assert payload["price"] == Decimal("1000")
    assert isinstance(payload["total"], Decimal)
    assert str(payload["total"]) == "-10.500"


def test_decoded_numbers_never_use_float() -> None:
    payload = decode_json("[0.1, 2.5, 1e-9]")

    assert isinstance(payload, list)
    assert all(isinstance(item, Decimal) for item in payload)
    assert payload[0] == Decimal("0.1")


def test_json_integers_stay_integers() -> None:
    payload = decode_json('{"count": 3, "large": 123456789012345678901234567890}')

    assert isinstance(payload, dict)
    assert payload["count"] == 3
    assert type(payload["count"]) is int
    assert type(payload["large"]) is int


def test_json_strings_stay_strings() -> None:
    payload = decode_json('{"amount": "0.25"}')

    assert isinstance(payload, dict)
    assert payload["amount"] == "0.25"
    assert isinstance(payload["amount"], str)


def test_json_booleans_and_null_are_preserved() -> None:
    payload = decode_json('{"ok": true, "closed": false, "missing": null}')

    assert payload == {"ok": True, "closed": False, "missing": None}
    assert isinstance(payload, dict)
    assert payload["ok"] is True
    assert payload["missing"] is None


def test_nested_objects_and_arrays_preserve_decimals() -> None:
    payload = decode_json('{"positions": [{"size": 0.5, "tags": ["a", 1, null, 2.75]}]}')

    assert isinstance(payload, dict)
    positions = payload["positions"]
    assert isinstance(positions, list)
    position = positions[0]
    assert isinstance(position, dict)
    assert position["size"] == Decimal("0.5")
    assert isinstance(position["size"], Decimal)
    assert position["tags"] == ["a", 1, None, Decimal("2.75")]


@pytest.mark.parametrize(
    "text",
    ["NaN", '{"value": NaN}', "[Infinity]", '{"value": -Infinity}'],
)
def test_non_standard_json_constants_are_rejected(text: str) -> None:
    with pytest.raises(JsonCodecError, match="constant"):
        decode_json(text)


@pytest.mark.parametrize("text", ["not json", "{", '{"a": }', ""])
def test_invalid_json_is_rejected(text: str) -> None:
    with pytest.raises(JsonCodecError):
        decode_json(text)


def test_decoded_payload_contains_no_float_at_any_depth() -> None:
    payload = decode_json('[[[{"b": 1.5}]], 2e-3]')

    assert isinstance(payload, list)
    level_one = payload[0]
    assert isinstance(level_one, list)
    level_two = level_one[0]
    assert isinstance(level_two, list)
    leaf = level_two[0]
    assert isinstance(leaf, dict)
    assert isinstance(leaf["b"], Decimal)
    assert isinstance(payload[1], Decimal)


# --------------------------------------------------------------------------- #
# Normalisation (jsonb payloads)
# --------------------------------------------------------------------------- #


def test_normalisation_keeps_decimal_as_decimal() -> None:
    normalized = normalize_json_value({"amount": Decimal("10.25")})

    assert isinstance(normalized, dict)
    assert normalized["amount"] == Decimal("10.25")
    assert isinstance(normalized["amount"], Decimal)


def test_normalisation_preserves_every_json_type() -> None:
    normalized = normalize_json_value(
        {
            "text": "x",
            "integer": 3,
            "flag": True,
            "nothing": None,
            "list": [1, Decimal("2.5"), "three"],
            "object": {"nested": Decimal("0.125")},
        }
    )

    assert normalized == {
        "text": "x",
        "integer": 3,
        "flag": True,
        "nothing": None,
        "list": [1, Decimal("2.5"), "three"],
        "object": {"nested": Decimal("0.125")},
    }
    assert isinstance(normalized, dict)
    nested = normalized["object"]
    assert isinstance(nested, dict)
    assert isinstance(nested["nested"], Decimal)


def test_normalisation_accepts_tuples_as_arrays() -> None:
    assert normalize_json_value((1, "two")) == [1, "two"]


def test_float_is_rejected_at_every_depth() -> None:
    with pytest.raises(JsonCodecError, match="float"):
        normalize_json_value({"amount": 1.5})
    with pytest.raises(JsonCodecError, match="float"):
        normalize_json_value([1.5])
    with pytest.raises(JsonCodecError, match="float"):
        normalize_json_value({"outer": {"inner": [Decimal("1"), 0.5]}})


def test_non_string_object_keys_are_rejected() -> None:
    with pytest.raises(JsonCodecError, match="keys must be strings"):
        normalize_json_value({1: "value"})
    with pytest.raises(JsonCodecError, match="keys must be strings"):
        normalize_json_value({"outer": {Decimal("1"): "value"}})


@pytest.mark.parametrize("value", [UUID("11111111-1111-4111-8111-111111111111"), object(), {1, 2}])
def test_unsupported_payload_types_are_rejected(value: object) -> None:
    with pytest.raises(JsonCodecError, match="unsupported"):
        normalize_json_value(value)


def test_non_finite_decimal_is_rejected_in_a_payload() -> None:
    with pytest.raises(JsonCodecError):
        normalize_json_value({"amount": Decimal("Infinity")})


# --------------------------------------------------------------------------- #
# Encoding
# --------------------------------------------------------------------------- #


def test_decimal_in_jsonb_is_encoded_as_a_json_number() -> None:
    body = encode_json({"amount": Decimal("10.25"), "label": "10.25"})

    assert body == '{"amount":10.25,"label":"10.25"}'
    assert '"10.25"' in body  # the string keeps its quotes
    assert '"amount":10.25' in body  # the decimal does not


def test_encoded_numbers_are_exact_and_never_use_float_notation() -> None:
    body = encode_json({"a": Decimal("0.1"), "b": Decimal("1E+2"), "c": Decimal("1.50")})

    assert body == '{"a":0.1,"b":100,"c":1.50}'
    assert "e" not in body.lower()


def test_encoder_preserves_every_json_type() -> None:
    value: JsonValue = {
        "text": "hello",
        "integer": 7,
        "true": True,
        "false": False,
        "nothing": None,
        "array": [1, Decimal("2.5"), "three", None],
    }

    body = encode_json(value)

    decoded = json.loads(body, parse_float=Decimal)
    assert decoded == {
        "text": "hello",
        "integer": 7,
        "true": True,
        "false": False,
        "nothing": None,
        "array": [1, Decimal("2.5"), "three", None],
    }


def test_encoder_escapes_strings_and_round_trips() -> None:
    value: JsonValue = {
        "quote": 'he said "hi"',
        "path": "a\\b",
        "line": "a\nb",
        "unicode": "café - ok",
    }

    body = encode_json(value)

    assert json.loads(body) == value


def test_encoder_is_deterministic() -> None:
    value: JsonValue = {"b": Decimal("1.10"), "a": [1, {"c": "x"}]}

    assert encode_json(value) == encode_json(value)


def test_encoder_rejects_float_and_non_string_keys() -> None:
    # ``cast`` expresses that these values are outside the type on purpose: the
    # encoder must reject them at runtime rather than emit invalid JSON.
    with pytest.raises(JsonCodecError, match="float"):
        encode_json(cast(JsonValue, [0.5]))
    with pytest.raises(JsonCodecError, match="keys must be strings"):
        encode_json(cast(JsonValue, {1: "value"}))


def test_round_trip_preserves_decimals_and_types() -> None:
    value: JsonValue = {
        "id": "event-1",
        "size": Decimal("0.00000001"),
        "price": Decimal("65000.50"),
        "count": 2,
        "open": True,
        "note": None,
        "rows": [{"pnl": Decimal("-1.25")}],
    }

    assert decode_json(encode_json(value)) == value


# --------------------------------------------------------------------------- #
# Nesting failures are codec errors, never RecursionError
# --------------------------------------------------------------------------- #


DEEP_JSON = "[" * 50_000 + "]" * 50_000


def test_deeply_nested_response_json_is_a_codec_error() -> None:
    with pytest.raises(JsonCodecError, match="nested too deeply"):
        decode_json(DEEP_JSON)


def test_deeply_nested_outbound_payload_is_a_codec_error() -> None:
    value: object = 1
    for _ in range(5_000):
        value = [value]

    with pytest.raises(JsonCodecError, match="nested too deeply"):
        encode_json(cast(JsonValue, value))


def test_cyclic_outbound_payload_is_a_codec_error() -> None:
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic

    with pytest.raises(JsonCodecError, match="cyclic or nested too deeply"):
        normalize_json_value(cyclic)
    with pytest.raises(JsonCodecError, match="cyclic or nested too deeply"):
        encode_json(cast(JsonValue, cyclic))
