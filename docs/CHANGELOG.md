# Changelog

All meaningful changes to TrustMoney Engine V2 are recorded here, newest first.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries describe the delivered state only: work in progress is listed as planned
in `ROADMAP.md`, not here.

## [Unreleased]

Phase 1 remediation from the independent code review. No trading, financial,
market-data or liquidation logic was added, and no Supabase object was touched.

### Added

- `config/secrets.py`: `Secret`, a redacting value type that hides credentials
  from `repr`, `str`, formatting and `dataclasses.asdict`; the value is only
  available through `reveal()`.
- Configuration validation for endpoint URLs (`https` for Supabase, `ws`/`wss`
  for the price feed, required host, no embedded credentials, no fragment) and
  for `TM_ENGINE_ID` (documented pattern and 64-character maximum). Validation
  errors name the variable, never the value.
- Six-state health model (`starting`, `running`, `degraded`, `stopping`,
  `stopped`, `failed`), per-check results with reason and timestamp, and
  explicit readiness based on declared required checks.
- `is_production_environment()` so a configuration error is logged as JSON in
  production before validation succeeds.
- Layering test (`tests/unit/test_architecture.py`) enforcing the documented
  import graph, the single environment reader, and processor/port separation.
- Entry-point tests: exit codes, guaranteed cleanup, structured startup-failure
  logging, signal gate escalation, and real SIGINT/SIGTERM subprocess shutdown.

### Changed

- `Application` tracks started components, stops them in reverse order when
  startup fails, moves health to `failed`, keeps the original startup exception
  on `Application.failure`, and only reports `is_running` after startup and the
  `running` transition both succeed.
- `Application.stop()` is idempotent, safe after a failed startup, always reaches
  a terminal state, and raises `ShutdownError` (with health `failed`) when a
  component cannot stop.
- `__main__` places startup inside the cleanup-protected structure, always
  attempts cleanup, logs startup/shutdown failures as structured events, and
  defines exit codes `0`/`2`/`3`/`4`/`5`. A second termination signal aborts a
  shutdown that is not completing.
- `pyproject.toml` takes the version from `tmtrustmoney_engine.__version__`,
  ships `py.typed`, and type-checks `tests/` as well as `src/`.
- `.env.example` documents the validation rules and uses the same default engine
  id as the code and README.

### Fixed

- A failed startup could leave the application reporting `is_running=True` in
  the `starting` state.
- A startup failure skipped `stop()`, leaving partially started components and
  signal handlers behind and exiting with an unhandled traceback.
- Logging reconfiguration leaked the handlers it replaced; they are now closed.
- Liquidation was documented as a fan-out into normal close-order operations,
  contradicting the atomic `complete_liquidation_event_v2` contract (now D-013),
  and the financial commit rule was missing (now D-014).
- The README, roadmap and architecture docs described the previous four-state
  health model, `repr`-only secret protection and the old exit-code behaviour.

## [0.1.0] — 2026-12-02

Phase 1: project initialization. No trading or financial logic.

### Added

- Python 3.11 package `tmtrustmoney_engine` with a src layout and component
  packages: `app`, `config`, `domain`, `marketdata`, `state`, `orders`,
  `financial`, `liquidation`, `integrations.supabase`, `events`, `health`,
  `logging`.
- `config/settings.py`: immutable `Settings` loaded from environment variables
  with validation (`ConfigurationError`) and secrets excluded from `repr()`.
- `logging/setup.py`: `configure_logging()` with a human-readable and a
  single-line JSON formatter that preserves `extra` fields.
- `health/monitor.py`: `HealthMonitor`, `EngineState` and immutable
  `HealthSnapshot` with named readiness checks and an injectable clock.
- `app/lifecycle.py`: minimal `Application` start/stop lifecycle driving
  configuration and health state.
- `__main__.py`: entry point that loads settings, configures logging and runs
  until SIGINT/SIGTERM; exits with code 2 on invalid configuration.
- `pyproject.toml`: PEP 621 metadata, `dev` extra (`pytest`, `ruff`, `mypy`) and
  configuration for pytest, ruff and strict mypy.
- `.env.example` with placeholders only, and `.gitignore` excluding `.env`,
  virtual environments and tool caches.
- Unit tests covering package imports, settings validation, logging
  configuration, health monitor and application lifecycle.
- Documentation: `README.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`,
  `docs/DECISIONS.md`, `docs/CHANGELOG.md`, `docs/DEVELOPMENT.md`.

### Notes

- `[project.dependencies]` is intentionally empty; runtime dependencies are added
  by the phase that uses them.
- Planned components exist as documented modules without implementation, so the
  structure is fixed without guessing at business rules.
