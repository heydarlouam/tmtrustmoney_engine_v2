# Development guide

How to set up, run, test and change TrustMoney Engine V2.

## Requirements

- Python **3.11** (`python3.11 --version` must report 3.11.x)
- `pip` and `venv` (ships with CPython)

## Setup

```bash
cd tmtrustmoney_engine_v2
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The editable install makes `import tmtrustmoney_engine` resolve to `src/`, so
tests always run against the packaged layout.

### Environment variables

```bash
cp .env.example .env     # fill in real values locally
set -a; source .env; set +a
```

`.env` is git-ignored and must never be committed. The engine reads configuration
from the **process environment only** — there is no `.env` parser at runtime, so
the shell exports are the loading mechanism. `Settings.from_env()` fails fast with
`ConfigurationError` naming any missing variable.

## Daily commands

| Task | Command |
| --- | --- |
| Run all tests | `pytest` |
| Run one file | `pytest tests/unit/test_settings.py` |
| Run one test | `pytest tests/unit/test_health.py::test_starts_in_starting_state` |
| Lint | `ruff check .` |
| Auto-fix lint | `ruff check --fix .` |
| Check formatting | `ruff format --check .` |
| Apply formatting | `ruff format .` |
| Type check | `mypy` |
| Start the engine | `python -m tmtrustmoney_engine` |

Run `pytest`, `ruff check .`, `ruff format --check .` and `mypy` before requesting
review.

### Running the engine

`python -m tmtrustmoney_engine` exits with a stable code: `0` clean, `2` invalid
configuration, `3` startup failure (after cleanup), `4` shutdown failure, `5`
shutdown aborted by a second signal. The first SIGINT/SIGTERM requests a graceful
shutdown; a second one cancels a shutdown that is not completing. Startup and
shutdown failures are logged as structured events and never include configuration
values.

## Testing conventions

- Tests live in `tests/unit/` mirroring the module under test
  (`config/settings.py` → `tests/unit/test_settings.py`).
- pytest configuration lives in `pyproject.toml` (`testpaths`, `pythonpath`,
  `--strict-markers --strict-config`); no `conftest.py` is required for import
  resolution.
- No network, database or clock access in tests. Inject a clock (`HealthMonitor`
  takes one) instead of sleeping.
- Async lifecycle methods are exercised with `asyncio.run(...)` in synchronous
  tests, so no async plugin is needed.
- The entry point is tested both in-process (exit codes, cleanup, structured
  logs, signal gate) and as a subprocess that receives a real SIGINT/SIGTERM and
  must exit `0`. Subprocess tests wait for the child's own `engine running` line
  instead of sleeping.
- `tests/unit/test_architecture.py` parses the sources and fails when a layer
  imports outside its allowed set, when anything except `config/` reads the
  process environment, or when a domain/processor layer imports
  `integrations/`.
- Failed lifecycle paths are tested explicitly: partial startup, reverse
  cleanup, cleanup failure not masking the startup error, `stop()` after failed
  startup, repeated `stop()`, and shutdown failure.
- Tests must not contain fake prices, simulated fills or invented financial
  results; test the calculation or contract directly.
- Use `Decimal` in any test that touches money — never `float`.
- Supabase tests use `httpx.MockTransport` (or a monkeypatched
  `httpx.AsyncClient`) and never a live project: no network, no credentials, no
  writes. Assert the outbound contract (URL, method, `apikey`/`Authorization`
  presence, exact JSON body) and the classified outcome, not only the return
  value. The service key must never appear in captured logs or exception text.
- Tests for the client cover success, retry-and-recover, exhausted retry budget,
  non-retryable rejections, timeout, network failure, malformed success,
  cancellation, start/stop/idempotent stop and the user-context boundary.
- Payload tests assert JSON *types*, not just values: a `Decimal` in a `jsonb`
  payload must appear as an unquoted JSON number, a decimal string must stay
  quoted, and a decoded numeric field must be a `Decimal`. Numeric type
  regressions are the failure mode this boundary exists to prevent.
- Go through `integrations/supabase/json_codec.py` for encoding and decoding in
  tests as well: it is the specification of both directions.

## Code style

- `ruff` enforces lint rules `E, F, W, I, UP, B, SIM, RUF`, line length 100,
  target Python 3.11.
- `mypy` runs in strict mode over `src/` **and** `tests/` (`files = ["src",
  "tests"]`), so test helpers are type-checked too.
- `from __future__ import annotations` is used in every module.
- Docstrings explain responsibility, constraints and current status — not
  obvious mechanics.

## Architectural rules to follow when adding code

1. **Layering.** See the dependency graph in `ARCHITECTURE.md`. New modules may
   only import "downwards"; `app/` is the composition root (`__main__` is the
   bootstrap: settings, logging, `Application`, signals). Each consuming layer
   owns the port it needs; adapters in `integrations/supabase/` implement those
   ports and are passed into processors, never imported by them.
2. **Configuration.** Only `config/settings.py` reads `os.environ`. New variables
   are added to `Settings`, `.env.example` and the README table together, with a
   test. Validate the value, not just its presence, and never interpolate a value
   into a `ConfigurationError` message — credentials go through `Secret` and are
   logged only as redacted text.
3. **Health.** A component that must gate readiness declares its check name in
   the monitor's `required_checks` and reports a result with a secret-free
   reason. No declared required checks means the engine is never `ready`; do not
   weaken that to make a probe pass.
4. **Money.** `Decimal` for money, prices, quantities, rates and PnL. Never
   `float`. Serialise to Supabase as strings; round only with an explicit,
   documented policy. A mutation commits only when its atomic RPC succeeds
   (D-014): no optimistic RAM update, no treating a failure as applied.
5. **Liquidation.** One atomic, account-level `complete_liquidation_event_v2`
   call (D-013). Never decompose it into independent close-order events.
6. **Domain purity.** `domain/` performs no I/O and imports no infrastructure.
7. **State.** In-memory state is derived and disposable; it is never the source
   of truth and can always be rebuilt from Supabase.
8. **No fabrication.** Do not add demo prices, seeded balances, simulated fills
   or placeholder financial results to make a feature look complete.
9. **Scope.** Do not add tables, RPCs, migrations or worker changes as part of
   engine work; raise an open question in `DECISIONS.md` instead.
10. **Supabase boundary.** All RPC access goes through
    `integrations/supabase/`. Add a new RPC by registering its name, auth context
    and return relation in `contracts.py` and adding a typed request model — never
    by building a URL or argument dict at the call site, and never by guessing a
    signature from an RPC name. User-context RPCs are documentation models only;
    the engine must not call them. Retries belong to the client and require a
    retryable classification, `retry_safe`, and a non-nil durable request id that
    is also the exact `p_request_id` serialised into the body; never generate a
    new request id for a retry of the same operation, and treat
    `possibly_committed` as "reconcile by that id". Never catch
    `httpx.TransportError` alone at the boundary: response decoding failures
    (`httpx.DecodingError`) are recorded separately and are ambiguous.
    Event-processing RPCs (claim/complete/renew/fail) deliberately send no
    `p_request_id`, so the client never retries them; parse their responses with
    the typed parsers in `integrations/supabase/responses.py`. Account snapshots
    for completion RPCs must be `Decimal` JSONB numbers (never quoted strings),
    with `margin_level` nullable and `float`/`bool` rejected.
11. **JSON.** Never call `Response.json()`; use `json_codec.decode_json`, which
    yields `Decimal` for numbers. Never serialise a financial value through
    `float`. A `Decimal` in a `numeric` argument is decimal text; a `Decimal` in
    a `jsonb` payload is a JSON number (D-020). Object keys are strings only.
    Keep codec failures typed: a nesting or cycle `RecursionError` must surface
    as `JsonCodecError`, not leak out of the codec.

## Documentation duties

Every implementation task updates, in the same change:

- `README.md` — if setup, commands, configuration or layout changed;
- `docs/ARCHITECTURE.md` — if responsibilities, boundaries or flows changed;
- `docs/ROADMAP.md` — phase status and checkboxes;
- `docs/DECISIONS.md` — any new decision, and removal/resolution of open questions;
- `docs/CHANGELOG.md` — always, under `[Unreleased]`;
- `docs/DEVELOPMENT.md` — if workflow, tooling or conventions changed.

Do not describe planned work as implemented. A phase becomes **Done** only when
its code exists and its tests pass.

## Adding a dependency

1. Confirm the standard library cannot do the job.
2. Add it to `[project.dependencies]` (or the `dev` extra for tooling) with a
   lower bound.
3. Explain the choice in `DECISIONS.md` or the module docstring that uses it.
4. Re-run `python -m pip install -e ".[dev]"`, `pytest`, `ruff check .`, `mypy`.

## Git and review

- Work stays local: do not commit, push or open pull requests until the change is
  reviewed and approved.
- Keep commits scoped to one task; do not mix unrelated refactors with features.
- Never commit `.env`, credentials, service keys, tokens or dumps of production
  data.
