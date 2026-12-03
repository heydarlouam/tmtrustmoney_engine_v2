"""Immutable, validated engine configuration.

Values come from the process environment (``.env`` files are loaded by the
developer shell, not by this module). Credentials are wrapped in
:class:`~tmtrustmoney_engine.config.secrets.Secret`, so they are redacted from
``repr``, ``str`` and ``dataclasses.asdict``.

Validation errors name the offending variable and the rule it broke; they never
include the offending value, so a secret pasted into the wrong variable cannot
be echoed into logs.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast
from urllib.parse import urlsplit

from tmtrustmoney_engine.config.secrets import Secret

Environment = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

_ENVIRONMENTS: Final[frozenset[str]] = frozenset({"development", "staging", "production"})
_LOG_LEVELS: Final[frozenset[str]] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_REQUIRED_VARIABLES: Final[tuple[str, ...]] = (
    "TM_SUPABASE_URL",
    "TM_SUPABASE_SERVICE_KEY",
    "TM_PRICE_FEED_URL",
)

# Every URL that reaches a client is validated against the endpoint contract:
# Supabase is HTTPS-only, the existing Cloudflare worker exposes WebSockets.
_URL_SCHEMES: Final[Mapping[str, frozenset[str]]] = {
    "TM_SUPABASE_URL": frozenset({"https"}),
    "TM_PRICE_FEED_URL": frozenset({"ws", "wss"}),
}

_ENGINE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_ENGINE_ID_RULE: Final[str] = (
    "1-64 characters, starting with a letter or digit, then letters, digits, '.', '_' or '-'"
)

_DEFAULT_ENVIRONMENT: Final[str] = "development"
_DEFAULT_LOG_LEVEL: Final[str] = "INFO"
_DEFAULT_ENGINE_ID: Final[str] = "engine-1"
_DEFAULT_PRICE_STALENESS_SECONDS: Final[float] = 5.0
_DEFAULT_PRICE_STARTUP_TIMEOUT_SECONDS: Final[float] = 15.0


class ConfigurationError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime configuration for one engine process."""

    environment: Environment
    log_level: LogLevel
    engine_id: str
    supabase_url: str
    supabase_service_key: Secret
    price_feed_url: str
    price_feed_token: Secret | None = None
    price_staleness_seconds: float = _DEFAULT_PRICE_STALENESS_SECONDS
    price_startup_timeout_seconds: float = _DEFAULT_PRICE_STARTUP_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "price_staleness_seconds",
            _validate_positive_finite_float(
                "TM_PRICE_STALENESS_SECONDS", self.price_staleness_seconds
            ),
        )
        object.__setattr__(
            self,
            "price_startup_timeout_seconds",
            _validate_positive_finite_float(
                "TM_PRICE_STARTUP_TIMEOUT_SECONDS", self.price_startup_timeout_seconds
            ),
        )

    @property
    def is_production(self) -> bool:
        """Whether this process runs in the production environment."""
        return self.environment == "production"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build settings from environment variables.

        Args:
            environ: Mapping to read instead of ``os.environ`` (useful in tests).

        Raises:
            ConfigurationError: if a required variable is missing or a value is
                not one of the accepted options. Messages never contain values.
        """
        values = os.environ if environ is None else environ

        missing = [name for name in _REQUIRED_VARIABLES if not (values.get(name) or "").strip()]
        if missing:
            raise ConfigurationError(
                "Missing required environment variables: " + ", ".join(missing)
            )

        environment_raw = _read(values, "TM_ENVIRONMENT") or _DEFAULT_ENVIRONMENT
        environment_name = environment_raw.lower()
        if environment_name not in _ENVIRONMENTS:
            raise ConfigurationError(
                f"TM_ENVIRONMENT must be one of {sorted(_ENVIRONMENTS)}, got {environment_raw!r}"
            )

        log_level_raw = (_read(values, "TM_LOG_LEVEL") or _DEFAULT_LOG_LEVEL).upper()
        if log_level_raw not in _LOG_LEVELS:
            raise ConfigurationError(
                f"TM_LOG_LEVEL must be one of {sorted(_LOG_LEVELS)}, got {log_level_raw!r}"
            )

        engine_id = _read(values, "TM_ENGINE_ID") or _DEFAULT_ENGINE_ID
        try:
            validate_engine_id(engine_id)
        except ValueError:
            raise ConfigurationError(f"TM_ENGINE_ID must be {_ENGINE_ID_RULE}") from None

        return cls(
            environment=cast(Environment, environment_name),
            log_level=cast(LogLevel, log_level_raw),
            engine_id=engine_id,
            supabase_url=_validate_url("TM_SUPABASE_URL", _read(values, "TM_SUPABASE_URL")),
            supabase_service_key=Secret.from_value(values.get("TM_SUPABASE_SERVICE_KEY", "")),
            price_feed_url=_validate_url("TM_PRICE_FEED_URL", _read(values, "TM_PRICE_FEED_URL")),
            price_feed_token=_optional_secret(values, "TM_PRICE_FEED_TOKEN"),
            price_staleness_seconds=_read_positive_finite_float(
                "TM_PRICE_STALENESS_SECONDS",
                values.get("TM_PRICE_STALENESS_SECONDS"),
                _DEFAULT_PRICE_STALENESS_SECONDS,
            ),
            price_startup_timeout_seconds=_read_positive_finite_float(
                "TM_PRICE_STARTUP_TIMEOUT_SECONDS",
                values.get("TM_PRICE_STARTUP_TIMEOUT_SECONDS"),
                _DEFAULT_PRICE_STARTUP_TIMEOUT_SECONDS,
            ),
        )


def validate_engine_id(engine_id: str) -> str:
    """Validate an engine/worker identifier and return it unchanged.

    The engine's worker identity (``TM_ENGINE_ID``) is also the value sent as
    ``p_worker_id`` to the event-processing claim/complete/renew/fail RPCs, so
    this is the single authoritative rule for both.

    Raises:
        ValueError: if ``engine_id`` does not match the documented rule.
    """
    if _ENGINE_ID_PATTERN.fullmatch(engine_id) is None:
        raise ValueError(f"engine/worker id must be {_ENGINE_ID_RULE}")
    return engine_id


def is_production_environment(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether ``TM_ENVIRONMENT`` names production, without validating.

    Used by the entry point to pick a log format when full validation fails, so
    a configuration error is still emitted as JSON in production.
    """
    values = os.environ if environ is None else environ
    return _read(values, "TM_ENVIRONMENT").lower() == "production"


def _read(values: Mapping[str, str], name: str) -> str:
    """Return a trimmed environment value, or an empty string when unset."""
    return values.get(name, "").strip()


def _optional_secret(values: Mapping[str, str], name: str) -> Secret | None:
    """Wrap an optional secret, keeping its exact bytes.

    Only a blank (whitespace-only) value counts as absent; the value itself is
    never trimmed, because a credential's whitespace is part of the credential.
    """
    raw = values.get(name, "")
    if not raw.strip():
        return None
    return Secret.from_value(raw)


def _read_positive_finite_float(name: str, raw: str | None, default: float) -> float:
    """Parse ``name`` from the environment, or return ``default`` when unset."""
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ConfigurationError(f"{name} must be a positive finite number") from None
    return _validate_positive_finite_float(name, value)


def _validate_positive_finite_float(name: str, value: object) -> float:
    """Validate a positive finite duration for ``name`` and return it as ``float``.

    Accepts ``int`` and ``float`` inputs and returns the normalised ``float``.
    ``bool`` and other non-numeric inputs are rejected, as are non-finite, zero
    and negative values. Errors name the variable and the rule, never the
    offending value.
    """
    if isinstance(value, bool):
        raise ConfigurationError(f"{name} must be a positive finite number")
    if not isinstance(value, (int, float)):
        raise ConfigurationError(f"{name} must be a positive finite number")
    try:
        number = float(value)
    except OverflowError:
        raise ConfigurationError(f"{name} must be a positive finite number") from None
    if not math.isfinite(number) or number <= 0:
        raise ConfigurationError(f"{name} must be a positive finite number")
    return number


def _validate_url(name: str, value: str) -> str:
    """Validate an endpoint URL against the documented contract for ``name``."""
    allowed = _URL_SCHEMES[name]
    expected = " or ".join(sorted(allowed))
    parts = urlsplit(value)

    if parts.scheme.lower() not in allowed:
        raise ConfigurationError(f"{name} must use {expected}; no other scheme is accepted")
    if not parts.hostname:
        raise ConfigurationError(f"{name} must include a host")
    if parts.username or parts.password:
        raise ConfigurationError(f"{name} must not embed credentials")
    if parts.fragment:
        raise ConfigurationError(f"{name} must not contain a fragment")
    return value
