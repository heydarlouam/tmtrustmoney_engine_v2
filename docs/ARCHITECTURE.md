# Architecture

This document describes the components of TrustMoney Engine V2, their
responsibilities, their boundaries and how they communicate. It reflects the
**current** state of the repository: only the foundation (configuration,
logging, health, lifecycle) is implemented; the trading components are described
as intended design and marked as planned.

## System context

| System | Owns | This repository |
| --- | --- | --- |
| Flutter Web | User interface, user actions | out of scope |
| Supabase | Auth, PostgreSQL, durable event queues, validation, financial source of truth | consumed through existing RPCs only |
| Cloudflare Price Feed Worker | Receiving BiQuote prices, fanning them out to Flutter and the engine | consumed over WebSocket; never rebuilt or redeployed here |
| Python Engine (this repo) | Trading execution, financial calculations, event processing, in-memory market/account state | implemented here |

### Communication paths

- **Price feed → engine:** persistent WebSocket connection to the existing
  Cloudflare worker. Prices carry an exchange timestamp so staleness can be
  detected.
- **Engine → Supabase:** server-side RPC calls using the service key. The engine
  claims events, acknowledges results, and applies financial effects through
  RPCs. It does not write business data directly into tables and does not
  perform schema migrations.
- **Supabase → engine:** durable event queues. The engine claims events in
  batches and tracks them with leases.
- **Flutter ↔ Supabase:** direct (auth, reads). The engine is not an API gateway
  for Flutter; it does not expose HTTP endpoints in this phase.

## Component responsibilities

### Application (`app/`)

`app/lifecycle.py` — start-up and shutdown ordering. It is the only module that
may know about every component at once: it holds the configured components,
starts them in dependency order and stops them in reverse order.

Rules: no business logic, no financial calculation, no direct I/O.

Startup and shutdown semantics:

- a component counts as started only after its `start()` returns;
- if a component fails to start, the components already started are stopped in
  reverse order, health moves to `failed`, and the original exception is
  re-raised (and kept on `Application.failure`). A cleanup failure is logged and
  never replaces the original startup error;
- `is_running` becomes true only after every component started and the
  `running` health transition succeeded, so a failed startup cannot report a
  running engine;
- `stop()` is idempotent, tolerates an engine that never started, and always
  leaves a terminal state (`stopped`, or `failed` when a component fails to
  stop).

Current state: implemented with component tracking, reverse cleanup and the
failure semantics above; component wiring is added in later phases.

`__main__.py` is the bootstrap, not a second composition root: it loads
`Settings`, configures logging, constructs `Application` and owns signal
handling. Component construction belongs in `app/`.

### Process exit codes

The entry point owns a stable operational contract:

| Code | Meaning |
| --- | --- |
| `0` | Clean startup and shutdown |
| `2` | Configuration missing or invalid (nothing started) |
| `3` | Startup failed; partial startup was cleaned up |
| `4` | Shutdown failed |
| `5` | Shutdown aborted by a second termination signal |

Startup failures and shutdown failures are logged as structured events
(`error_type`, `error`, `engine_id`) and never include configuration values. The
first SIGINT/SIGTERM requests a graceful shutdown; a second signal cancels a
shutdown that is not completing so the process cannot hang indefinitely.

### Configuration (`config/`)

`config/settings.py` — reads the process environment once, validates it, and
returns an immutable `Settings` object. It is the **only** module allowed to
read `os.environ`.

Validation covers enumerated values, the `TM_ENGINE_ID` pattern, and endpoint
URLs: Supabase must be `https`, the price feed must be `ws` or `wss`, hosts are
required, and embedded credentials and fragments are rejected. Errors name the
variable and the rule, never the value.

`config/secrets.py` — `Secret`, a plain (non-dataclass) value type that redacts
itself from `repr`, `str`, formatting and therefore from `dataclasses.asdict`;
the real value is only available through `reveal()`.

Rules: fail fast with a typed `ConfigurationError`; no default credentials; no
environment branching inside other modules.

Current state: implemented.

### Domain (`domain/`)

Pure business models and rules: accounts, balances, positions, orders,
instruments, and the financial rules that guard them.

Rules:

- no I/O, no Supabase, no WebSocket imports, no logging handlers;
- `Decimal` for every monetary value, price, quantity and rate;
- explicit rounding/quantisation where a value must be rounded;
- no speculative abstractions — entities are added when their rules are known.

Current state: planned (Phase 2).

### Market data (`marketdata/`)

The client for the existing Cloudflare Price Feed Worker: connection, reconnect
with bounded backoff, decoding, staleness detection and publishing accepted
quotes into in-memory market state.

Rules: never fabricate, replay or simulate prices; a stale quote is reported as
unavailable, not used; prices are never persisted by the engine.

Current state: planned (Phase 3).

### State (`state/`)

In-memory market state (latest accepted price per instrument plus timestamp) and
account state (accounts, balances, open positions the engine is actively
working with).

Rules: derived and disposable — rebuildable from Supabase and the feed; never
authoritative; each slice is mutated only by its owning component.

Current state: planned (Phase 3 for market state, Phase 4 for account state).

### Order processing (`orders/`)

Turns claimed order events into validated executions against market and account
state, produces execution results and hands financial consequences to financial
event processing. It is the only owner of the order state machine.

Rules: re-derive quantities and prices from authoritative data, never trust
client-supplied values; reject with a defined reason instead of guessing.

Current state: planned (Phase 4).

### Financial event processing (`financial/`)

Computes and applies monetary effects — fees, realised PnL, balance adjustments,
funding — through the existing Supabase financial RPCs, with `Decimal` math and
a single explicit rounding policy.

Rules (see `DECISIONS.md`, D-014):

- **commit rule** — an operation is successful only after the relevant atomic
  RPC succeeds. In-memory state is not mutated before that point, and an RPC
  failure means the operation did not commit;
- a failed operation stays eligible for the established retry/failure handling;
- idempotent: the durable event identity keyed into the RPC means replaying an
  event cannot apply its effect twice;
- never `float`; all money movement goes through the RPCs so the database stays
  the source of truth.

The processor depends on a port this package owns; the concrete Supabase
adapter implements it and is wired in `app/`.

Current state: planned (Phase 5).

### Liquidation processing (`liquidation/`)

Liquidation is an **atomic, account-level operation**, not a sequence of close
orders (see `DECISIONS.md`, D-013). The processor:

1. evaluates every relevant position of one account against live prices;
2. prepares the complete liquidation result for that account;
3. submits it through exactly one `complete_liquidation_event_v2` call on a port
   this package owns;
4. treats RPC success as the only confirmation that the liquidation completed —
   a failure means no liquidation happened and the event stays eligible for
   retry/failure handling.

It never fans a liquidation out into independent normal close-order events:
that would produce partial liquidation, per-leg fees/PnL outside the single
commit point, and no atomic outcome.

Current state: planned (Phase 6). Margin rules and thresholds are not defined
yet and will be recorded in `DECISIONS.md` before implementation.

### Event pipeline (`events/`)

`events/queue.py` — claim, lease, extend, acknowledge, fail and retry events
using `TM_ENGINE_ID` as the owner.
`events/recovery.py` — find expired-lease events owned by this engine instance
(including a previous process) and decide whether to re-process, treat as
already applied, or fail with a reason.

Rules: two instances never process the same event; a retried event either
completes or fails with a reason; recovery relies on idempotent processors
instead of assuming an interrupted event had no effect.

Current state: planned (Phase 2).

### Supabase integration (`integrations/supabase/`)

Typed wrapper around the **existing** RPCs: service-key authentication, exact
argument shapes, `Decimal` serialised as strings, transport errors translated
into typed exceptions.

Rules: no schema changes, no new tables, no new RPCs, no arbitrary SQL surface.

Current state: planned (Phase 2).

### Health and diagnostics (`health/`)

`health/monitor.py` — lifecycle state plus named readiness checks (price feed
connected and fresh, Supabase reachable, workers alive) reported by components.
It performs no I/O itself.

States: `starting`, `running`, `degraded`, `stopping`, `stopped`, `failed`. A
failing required check moves `running` to `degraded` and back again when it
passes; `failed` is terminal for the run.

Health and readiness are separate properties of a snapshot:

- `healthy` — running and no recorded check is failing;
- `ready` — running and every **declared** required check has reported a pass.
  Declaring no required checks means never ready, so an unwired process cannot
  look ready by accident.

Each check result carries its name, outcome, optional reason and timestamp. Reasons
are diagnostic text and must not contain secrets.

Current state: implemented (states, degradation, readiness, per-check results).
Real checks are registered as the components that own them land.

### Logging (`logging/`)

`logging/setup.py` — one root stream handler, human-readable locally and
single-line JSON in production, with structured `extra` fields preserved.
Modules use `logging.getLogger(__name__)` and never configure handlers.

Current state: implemented.

## Dependencies between layers

```
config       ──▶ (nothing)
health       ──▶ (nothing)
logging      ──▶ (nothing)

domain       ──▶ (nothing outside domain)
state        ──▶ domain
marketdata   ──▶ domain, state
orders       ──▶ domain, state, financial, events
financial    ──▶ domain, events
liquidation  ──▶ domain, state
events       ──▶ domain
integrations ──▶ domain, events, financial, liquidation   (implements their ports)
app          ──▶ all of the above (wiring only)
```

Arrows mean "may import". Rules that keep the graph acyclic:

- `domain` and the foundation modules import nothing from the engine except
  themselves;
- processors never import `integrations/`: they depend on a port that their own
  package owns and receives an implementation through constructor parameters;
- adapters in `integrations/supabase/` implement those ports and are the only
  modules that know a concrete client;
- only `app/` composes everything.

`tests/unit/test_architecture.py` parses the sources and fails if a layer
imports outside its allowed set, if anything besides `config/` reads the
process environment, or if a domain/processor layer imports `integrations/`.

### Port ownership and injection

| Consuming layer | Port it owns (future phase) | Adapter |
| --- | --- | --- |
| `financial` | financial RPC port (atomic money movement) | `integrations/supabase/` |
| `liquidation` | `complete_liquidation_event_v2` port | `integrations/supabase/` |
| `events` | claim/lease/acknowledge port | `integrations/supabase/` |

The port is a narrow `Protocol` defined by the layer that needs the capability.
The processor depends on that protocol only; the concrete Supabase adapter is
constructed in `app/`. This keeps financial rules testable without a Supabase
client and prevents the graph from collapsing into processor → concrete client.

No port, RPC client or business rule is implemented in Phase 1: this section
fixes ownership so the later phases cannot disagree about it.

## End-to-end flow (target design)

1. Flutter submits a user action; Supabase validates it and enqueues a durable
   event.
2. The engine claims a batch of events with a lease owned by `TM_ENGINE_ID`.
3. An order event is processed against price feed state and account state; an
   invalid order is rejected with a recorded reason.
4. Financial consequences are applied through the Supabase RPCs, idempotently.
   The effect commits only when the RPC succeeds; a failure leaves the event
   eligible for retry and no in-memory state has been advanced.
5. The event is acknowledged, or failed with a reason and scheduled for retry.
6. Prices pushed by the Cloudflare worker update market state immediately and
   trigger liquidation evaluation; no database polling is required. An account
   that must be liquidated is evaluated as a whole and committed with one
   `complete_liquidation_event_v2` call.
7. On restart, the engine reloads authoritative state from Supabase and recovers
   events whose lease expired.

## Explicit non-goals of this repository

- Rebuilding, redeploying or replacing the Cloudflare Price Feed Worker.
- Creating Supabase tables, RPCs or migrations.
- Serving HTTP APIs to Flutter.
- Simulating prices, fills or balances for demonstration purposes.
- Container/deployment configuration (revisited only when a concrete need
  appears).
