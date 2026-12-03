"""Tests for configuration loading and validation."""

from __future__ import annotations

import dataclasses
import json

import pytest

from tmtrustmoney_engine.config.secrets import Secret
from tmtrustmoney_engine.config.settings import (
    ConfigurationError,
    Settings,
    is_production_environment,
)

REQUIRED = {
    "TM_SUPABASE_URL": "https://example.supabase.co",
    "TM_SUPABASE_SERVICE_KEY": "service-key-value",
    "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
}


def _settings(**overrides: str) -> Settings:
    return Settings.from_env({**REQUIRED, **overrides})


def test_defaults_are_applied() -> None:
    settings = _settings()

    assert settings.environment == "development"
    assert settings.log_level == "INFO"
    assert settings.engine_id == "engine-1"
    assert settings.price_feed_token is None
    assert settings.is_production is False


def test_explicit_values_are_normalised() -> None:
    settings = _settings(
        TM_ENVIRONMENT=" Production ",
        TM_LOG_LEVEL="debug",
        TM_ENGINE_ID=" engine-a ",
        TM_PRICE_FEED_TOKEN="token-1",
    )

    assert settings.environment == "production"
    assert settings.log_level == "DEBUG"
    assert settings.engine_id == "engine-a"
    assert settings.price_feed_token is not None
    assert settings.price_feed_token.reveal() == "token-1"
    assert settings.is_production is True


def test_missing_required_variables_are_reported() -> None:
    with pytest.raises(ConfigurationError, match="TM_SUPABASE_URL, TM_PRICE_FEED_URL"):
        Settings.from_env({"TM_SUPABASE_SERVICE_KEY": "service-key-value"})


def test_blank_required_variable_is_missing() -> None:
    with pytest.raises(ConfigurationError, match="TM_SUPABASE_SERVICE_KEY"):
        _settings(TM_SUPABASE_SERVICE_KEY="   ")


def test_unknown_environment_is_rejected() -> None:
    with pytest.raises(ConfigurationError, match="TM_ENVIRONMENT"):
        _settings(TM_ENVIRONMENT="qa")


def test_unknown_log_level_is_rejected() -> None:
    with pytest.raises(ConfigurationError, match="TM_LOG_LEVEL"):
        _settings(TM_LOG_LEVEL="trace")


@pytest.mark.parametrize(
    "engine_id",
    ["bad id", "-leading-dash", "engine/1", "engine!", "a" * 65],
)
def test_invalid_engine_ids_are_rejected(engine_id: str) -> None:
    with pytest.raises(ConfigurationError, match="TM_ENGINE_ID"):
        _settings(TM_ENGINE_ID=engine_id)


@pytest.mark.parametrize("engine_id", ["engine-1", "engine.local_2", "A1"])
def test_valid_engine_ids_are_accepted(engine_id: str) -> None:
    assert _settings(TM_ENGINE_ID=engine_id).engine_id == engine_id


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TM_SUPABASE_URL", "http://example.supabase.co"),
        ("TM_SUPABASE_URL", "https://"),
        ("TM_SUPABASE_URL", "https://example.supabase.co/#fragment"),
        ("TM_SUPABASE_URL", "https://user:password@example.supabase.co"),
        ("TM_PRICE_FEED_URL", "https://price-feed.example/ws"),
        ("TM_PRICE_FEED_URL", "ftp://price-feed.example/ws"),
        ("TM_PRICE_FEED_URL", "wss://price-feed.example/ws#fragment"),
    ],
)
def test_malformed_endpoint_urls_are_rejected(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=name):
        Settings.from_env({**REQUIRED, name: value})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TM_SUPABASE_URL", "http://secret-marker.example"),
        ("TM_SUPABASE_URL", "https://user:secret-marker@example.supabase.co"),
        ("TM_PRICE_FEED_URL", "https://secret-marker.example/ws"),
        ("TM_PRICE_FEED_URL", "wss://price-feed.example/ws#secret-marker"),
    ],
)
def test_validation_errors_do_not_echo_the_offending_value(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        Settings.from_env({**REQUIRED, name: value})

    assert "secret-marker" not in str(excinfo.value)


def test_validation_errors_do_not_echo_secrets() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        Settings.from_env(
            {
                "TM_SUPABASE_URL": "http://example.supabase.co",
                "TM_SUPABASE_SERVICE_KEY": "SUPER-SECRET-KEY",
                "TM_PRICE_FEED_URL": "wss://price-feed.example/ws",
            }
        )

    assert "SUPER-SECRET-KEY" not in str(excinfo.value)


def test_service_key_contents_are_preserved_exactly() -> None:
    settings = _settings(TM_SUPABASE_SERVICE_KEY="  key-with-spaces  ")

    assert settings.supabase_service_key.reveal() == "  key-with-spaces  "


def test_blank_optional_token_is_absent() -> None:
    assert _settings(TM_PRICE_FEED_TOKEN="   ").price_feed_token is None


def test_secrets_are_absent_from_repr_and_serialisation() -> None:
    settings = _settings(TM_PRICE_FEED_TOKEN="token-1")
    serialised = json.dumps(dataclasses.asdict(settings), default=str)

    assert "service-key-value" not in repr(settings)
    assert "token-1" not in repr(settings)
    assert "service-key-value" not in serialised
    assert "token-1" not in serialised


def test_reads_the_process_environment_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TM_SUPABASE_URL", "https://process.supabase.co")
    monkeypatch.setenv("TM_SUPABASE_SERVICE_KEY", "process-key")
    monkeypatch.setenv("TM_PRICE_FEED_URL", "wss://process.example/ws")

    settings = Settings.from_env()

    assert settings.supabase_url == "https://process.supabase.co"
    assert settings.supabase_service_key.reveal() == "process-key"


def test_production_detection_works_before_full_validation() -> None:
    assert is_production_environment({"TM_ENVIRONMENT": " Production "}) is True
    assert is_production_environment({"TM_ENVIRONMENT": "staging"}) is False
    assert is_production_environment({}) is False


def test_settings_are_immutable() -> None:
    settings = _settings()

    with pytest.raises(AttributeError):
        settings.engine_id = "other"  # type: ignore[misc]


def test_price_settings_defaults() -> None:
    settings = _settings()

    assert settings.price_staleness_seconds == 5.0
    assert settings.price_startup_timeout_seconds == 15.0


def test_price_settings_valid_overrides() -> None:
    settings = _settings(
        TM_PRICE_STALENESS_SECONDS="10.5",
        TM_PRICE_STARTUP_TIMEOUT_SECONDS="20",
    )

    assert settings.price_staleness_seconds == 10.5
    assert settings.price_startup_timeout_seconds == 20.0


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TM_PRICE_STALENESS_SECONDS", "0"),
        ("TM_PRICE_STALENESS_SECONDS", "-1"),
        ("TM_PRICE_STALENESS_SECONDS", "nan"),
        ("TM_PRICE_STALENESS_SECONDS", "inf"),
        ("TM_PRICE_STALENESS_SECONDS", "-inf"),
        ("TM_PRICE_STALENESS_SECONDS", "true"),
        ("TM_PRICE_STALENESS_SECONDS", "abc"),
        ("TM_PRICE_STARTUP_TIMEOUT_SECONDS", "0"),
        ("TM_PRICE_STARTUP_TIMEOUT_SECONDS", "-0.5"),
        ("TM_PRICE_STARTUP_TIMEOUT_SECONDS", "nan"),
        ("TM_PRICE_STARTUP_TIMEOUT_SECONDS", "Infinity"),
        ("TM_PRICE_STARTUP_TIMEOUT_SECONDS", "false"),
    ],
)
def test_invalid_price_settings_are_rejected(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=name):
        _settings(**{name: value})


def test_invalid_price_settings_do_not_echo_the_value() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        _settings(TM_PRICE_STALENESS_SECONDS="nan")

    assert "nan" not in str(excinfo.value)


def test_price_settings_reject_bool_and_nan_at_direct_construction() -> None:
    with pytest.raises(ConfigurationError, match="TM_PRICE_STALENESS_SECONDS"):
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_staleness_seconds=True,
        )

    with pytest.raises(ConfigurationError, match="TM_PRICE_STARTUP_TIMEOUT_SECONDS"):
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_startup_timeout_seconds=float("nan"),
        )


def test_price_settings_reject_invalid_direct_construction_types() -> None:
    with pytest.raises(ConfigurationError, match="TM_PRICE_STALENESS_SECONDS"):
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_staleness_seconds="5",  # type: ignore[arg-type]
        )

    with pytest.raises(ConfigurationError, match="TM_PRICE_STARTUP_TIMEOUT_SECONDS"):
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_startup_timeout_seconds=False,
        )


def test_price_settings_accept_valid_int_and_normalise_to_float() -> None:
    settings = Settings(
        environment="development",
        log_level="INFO",
        engine_id="engine-1",
        supabase_url="https://example.supabase.co",
        supabase_service_key=Secret.from_value("service-key-value"),
        price_feed_url="wss://price-feed.example/ws",
        price_staleness_seconds=10,
        price_startup_timeout_seconds=20,
    )

    assert settings.price_staleness_seconds == 10.0
    assert settings.price_startup_timeout_seconds == 20.0
    assert isinstance(settings.price_staleness_seconds, float)


def test_invalid_price_settings_direct_construction_do_not_echo_value() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_staleness_seconds="5",  # type: ignore[arg-type]
        )

    assert "5" not in str(excinfo.value)


def test_price_settings_reject_extremely_large_int_at_direct_construction() -> None:
    with pytest.raises(ConfigurationError, match="TM_PRICE_STALENESS_SECONDS"):
        Settings(
            environment="development",
            log_level="INFO",
            engine_id="engine-1",
            supabase_url="https://example.supabase.co",
            supabase_service_key=Secret.from_value("service-key-value"),
            price_feed_url="wss://price-feed.example/ws",
            price_staleness_seconds=10**400,
        )
