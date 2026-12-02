# Architectural decisions

Decisions are recorded here when they are made. Each entry states the decision,
the reason, and the constraint it creates for future work. Superseded decisions
are kept and marked as such rather than deleted.

## D-001 — Python 3.11 is the only supported runtime

**Decision:** the engine targets Python 3.11 (`requires-python = ">=3.11,<3.12"`).

**Why:** one known runtime for the engine, predictable typing behaviour, and
3.11 features that keep the code straightforward (`dataclass(slots=True)`,
exception groups for future concurrent work).

**Constraint:** do not raise or lower the floor without updating `pyproject.toml`
and `DEVELOPMENT.md`. Newer syntax that 3.11 does not parse is not allowed.

## D-002 — src layout with setuptools and pip

**Decision:** sources live in `src/tmtrustmoney_engine/`, packaged with
`setuptools` via PEP 621 metadata in `pyproject.toml`; dependencies are installed
into a local `.venv` with `pip`.

**Why:** pytest's `pythonpath = ["src"]` puts `src/` at the front of `sys.path`,
so tests import the package from `src/` and cannot pick up a stray module from
the working directory; the editable install makes the same code importable
outside pytest. setuptools and pip are already present with the supported
interpreter, so no extra tooling is required to build the project.

**Constraint:** runtime dependencies stay in `[project.dependencies]`, developer
tooling in the `dev` extra. Lockfiles or alternate managers are introduced only
if a concrete need appears (see open question Q-001).

## D-003 — No runtime dependencies at initialization

**Decision:** `[project.dependencies]` is empty in Phase 1. `pytest`, `ruff` and
`mypy` are development-only dependencies.

**Why:** the foundation module (configuration, logging, health, lifecycle) is
fully served by the standard library, and unused dependencies are a maintenance
and supply-chain cost.

**Constraint:** a phase that needs a library (WebSocket client, Supabase client)
adds it in that phase, with the version bound and the reason documented here or
in its module docstring.

## D-004 — `Decimal` for all money and trading math; `float` is forbidden

**Decision:** every monetary value, price, quantity, rate and PnL value is a
`decimal.Decimal`. `float` is never used in a financial or trading calculation,
including in tests.

**Why:** the platform is a demo, but it must behave like a real trading platform;
binary floating point silently loses precision on money.

**Constraint:** values crossing the Supabase boundary are serialised as strings,
not JSON numbers, so precision survives the round trip. Rounding is explicit
(`quantize`) and follows one documented policy per value type, introduced in
Phase 5.

## D-005 — Supabase is the financial source of truth

**Decision:** durable financial state lives in Supabase PostgreSQL. Engine state
is a derived, disposable cache.

**Why:** one authority for balances, positions and event durability; the engine
can restart without losing truth.

**Constraint:** after a restart the engine reloads and reconciles from Supabase;
in-memory state is never treated as authoritative, and no recovery path may
"assume" an effect happened. The commit point of a financial mutation is defined
in D-014.

## D-006 — The Cloudflare Price Feed Worker already exists and is not rebuilt

**Decision:** the engine consumes the existing worker's WebSocket stream. It does
not implement, redeploy or replace price distribution.

**Why:** the worker is shared with Flutter Web and is outside this repository's
responsibility.

**Constraint:** price feed integration is client-side only.

## D-007 — No new Supabase tables, RPCs or migrations

**Decision:** the engine uses only existing tables and RPCs. Schema changes and
new RPCs are not part of engine work.

**Why:** schema ownership sits with the Supabase/application side; the current
task also requires it explicitly.

**Constraint:** if a needed operation has no RPC, that is an open question, not a
new function created by the engine.

## D-008 — Business logic independent from infrastructure

**Decision:** `domain/` is pure, processors depend on narrow typed interfaces,
and concrete clients are constructed only in `app/`. Only `config/` reads
environment variables.

**Why:** testable calculations, no circular dependencies, and infrastructure
swappable without touching rules.

**Constraint:** no processor imports `integrations/` or `marketdata/` concrete
classes; they receive them through constructor parameters. Each consuming layer
owns the port it needs (`financial`, `liquidation`, `events`); adapters in
`integrations/supabase/` implement those ports and only `app/` wires them.
`tests/unit/test_architecture.py` enforces the import direction.

## D-009 — Lifecycle and health are in-memory and I/O free

**Decision:** `health/monitor.py` tracks state and named checks but performs no
I/O; components report into it. The application lifecycle owns start/stop order.

**Why:** a health layer that probes the network itself would duplicate ownership,
double the failure surface, and be hard to test.

**Constraint:** any new component registers a check through the monitor instead
of being polled by it. The monitor's clock is injectable, so tests need no sleeps.
Health and readiness are distinct; see D-015.

## D-010 — No container or deployment configuration yet

**Decision:** no Dockerfile, compose file or deployment manifests in Phase 1.

**Why:** the initialization task has no concrete deployment need, and premature
packaging would encode unverified runtime assumptions.

**Constraint:** revisit when the deployment target and process supervision for
engine instances are decided.

## D-011 — Structured logging from the start

**Decision:** standard-library logging with one root handler; human-readable
locally, single-line JSON in production; `extra` fields preserved.

**Why:** event-driven engines are debugged from logs; structured fields
(`engine_id`, `event_id`, `attempt`) must survive from day one.

**Constraint:** modules never configure handlers; structured data goes through
`extra`, not string formatting.

## D-012 — Documentation is part of every task

**Decision:** every implementation task updates `README.md`, the relevant
`docs/` files and `CHANGELOG.md` in the same change.

**Why:** the roadmap must never claim more than the code does.

**Constraint:** planned work is described as planned; a phase is only marked done
when implemented and tested.

## D-013 — Liquidation is one atomic, account-level operation

**Decision:** liquidation completes through exactly one
`complete_liquidation_event_v2` call per account. The engine evaluates every
relevant position, prepares the complete account-level result, submits it
through that single RPC, and treats RPC success as the only confirmation that
the liquidation happened. Liquidation is never decomposed into independent
normal close-order events.

**Why:** the confirmed contract is atomic at account level. Fanning out into
close-order events makes the operation non-atomic: some positions could be
closed while others are not, per-leg fees and PnL would land outside the single
commit point, and a crash mid-way would leave a partially liquidated account
with no authoritative outcome.

**Constraint:** no per-position or per-order liquidation path is permitted.
A failed or ambiguous RPC call means no liquidation has occurred and the event
remains eligible for the established retry/failure handling. Margin thresholds,
partial-vs-full policy and ordering stay open (Q-004); the execution mechanism
does not.

## D-014 — An RPC success is the only financial commit point

**Decision:** Supabase is the authoritative financial state. A financial
operation is successful only after the relevant atomic RPC succeeds:

- engine RAM is never mutated optimistically before that point;
- an RPC failure means the operation has not committed;
- a failed operation remains eligible for the established retry/failure
  handling rather than being treated as applied;
- durable event identity is passed into the RPC so replaying the same event
  cannot apply its effect twice.

**Why:** the engine is restartable and disposable by design (D-005). Any
in-memory mutation ahead of the database creates a second, conflicting authority
and makes "did this commit?" unanswerable after a crash or timeout.

**Constraint:** processors apply effects through their port in one atomic call,
read back authoritative values when they need them, and never treat a failed or
timed-out call as success. Idempotency is keyed by the durable event identity,
not by in-memory bookkeeping.

## D-015 — Health is a six-state model with explicit readiness

**Decision:** the lifecycle state is one of `starting`, `running`, `degraded`,
`stopping`, `stopped`, `failed`. `healthy` and `ready` are separate snapshot
properties, and readiness requires declared required checks that have all
reported a pass; zero declared checks is never ready.

**Why:** Phase 1 needs to represent both "running badly" and "did not start",
which a four-state model cannot. Separating readiness prevents a process that
has not wired its probes from reporting itself as able to serve.

**Constraint:** components declare their required checks and report results with
an optional reason and timestamp; a failing required check degrades the state
automatically, and `failed` is terminal for the run. Reasons are diagnostic text
and must not contain secrets.

## Open questions

### Q-001 — Dependency pinning strategy

Should runtime dependencies be pinned exactly (lockfile) once the Supabase and
WebSocket clients are added? Current state: version ranges only, no lockfile.

### Q-002 — Exact Supabase RPC and queue contract

The existing RPC names, argument shapes, event table columns, lease duration,
maximum attempts and backoff schedule must be confirmed before Phase 2. Until
then the event pipeline stays unimplemented.

### Q-003 — Price feed wire format

The quote message schema, heartbeat behaviour and staleness tolerance of the
existing Cloudflare worker need to be documented before the client in Phase 3 is
written.

### Q-004 — Margin and liquidation rules

The execution mechanism is decided (D-013): one atomic, account-level
`complete_liquidation_event_v2` call. Still open: maintenance margin thresholds,
partial vs. full liquidation policy, and the ordering of positions inside the
single prepared result. These must be recorded as decisions before Phase 6, not
invented in code.
