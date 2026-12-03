# TrustMoney Engine V2

Event-driven execution engine for the TrustMoney demo trading platform.

TrustMoney is a **demo** trading platform, but every financial and trading
calculation must behave exactly like a real one: no simulated prices, no
fabricated fills, no "close enough" float math. This repository holds the Python
engine only.

> **Status: Supabase integration (Phase 2) + event-processing RPC contracts
> (Phase 3) + market data (Phase 4.2–4.5) + account state (Phase 5.2) + order
> validation (Phase 5.3) + typed order-event parsing & execution calculations
> (Phase 5.4A) + read-only state loading (Phase 5.5).**
> The foundation exists and
> is tested (configuration, logging, six-state health, lifecycle, entry point),
> as does the Supabase boundary: confirmed RPC contracts, a typed client with
> classified errors, bounded timeouts and idempotent retries, service-role
> credential handling, and the refusal to invoke user-context RPCs. The 12
> engine event-processing RPC contracts (claim/complete/fail/renew for order,
> financial and liquidation events) are confirmed, typed, validated and
> unit-tested, including the JSONB Decimal/number rules. Phase 4.2 added the
> WebSocket runtime dependency, the immutable all-`Decimal` `MarketQuote` model
> and the price-feed settings; Phase 4.3 added the in-memory `MarketState`;
> Phase 4.4 added the WebSocket price-feed client that feeds it, using
> Engine-local receive time for freshness (a required `MarketState.accept()`
> argument, no fallback to the worker's `received_at`) and treating live ticks
> as the only authoritative price source; reconnect backoff resets only after a
> valid `connected` handshake (strict worker identity: `service`=
> `trustmoney-price-hub`, `provider`=`BiQuote`), and WebSocket connection status
> is not freshness readiness. Phase 4.5 wires the client into the composition
> root and lifecycle via `app/price_feed_component.py`: a bounded startup
> readiness wait that continues degraded on timeout, a required `price_feed`
> health check with a five-way classification, and automatic recovery to
> `running` when all seven symbols become fresh. Phase 5.1 added pure domain
> entities aligned with the confirmed Supabase tables — `Account`/`AccountSnapshot`,
> `Order`, `Instrument` and the SQL-evidenced enums — with the confirmed CHECK
> constraints enforced (positive size/leverage/order version, non-negative
> margin/commission and used_margin/pending_margin, other snapshot signs
> unrestricted, unrestricted PnL, positive optional prices, instrument
> kind/contract_size/enabled and price precision 0–10), all immutable with
> `Decimal`-only, finite, nullable-aware validation. Phase 5.2 added the
> synchronous in-memory `AccountState`: a multi-account store of account
> records and orders (`account_ids`/`accounts`/`account`/`snapshot`/`orders`/
> `order`/`upsert_account`/`upsert_order`/`remove_order`/`replace_account_state`),
> with `account_id`-based ownership, last-call-wins order upsert (no assumed
> version monotonicity), verbatim status storage (no invented transitions),
> atomic authoritative replacement, and read-only tuple/immutable views — a
> disposable cache of Supabase truth, not wired into the lifecycle yet. Phase
> 5.3 added the structural order validator (`orders/validation.py`): pure,
> synchronous and stateless, it validates an `Order` against a resolved
> `Instrument` and the current `MarketState` (instrument existence/enabled,
> symbol consistency, size min/max/step alignment, SL/TP direction, and
> fresh-quote prerequisites for market orders) with a stable
> `OrderValidationReason`, never inferring unconfirmed rules. Phase 5.4A added
> the typed V2 order-event parser (`orders/events.py`: immutable
> `PlaceOrderEvent`/`CancelOrderEvent`/`CloseOrderEvent` models, strict per-type
> payload validation, stable `OrderEventReason` codes, deterministic UUIDv5
> `execution_request_id`) and the pure execution-calculation module
> (`financial/execution.py`: 8-dp half-up rounding, commission/margin formulas,
> the four pending trigger conditions with inclusive Bid/Ask boundaries (buy
> limit/stop against ask, sell limit/stop against bid), Bid/Ask
> execution-price mapping, equity/margin-level formulas, and pending-margin
> transfers on fill/reject). Phase 5.5 added the read-only Supabase state-loading
> foundation: typed PostgREST reads of the confirmed tables with explicit
> projections and bounded pagination, strict row-to-domain parsers, an
> immutable `StateSnapshot` bundle, and validated whole-state replacement via
> `AccountState.replace_snapshot()`, all exercised end-to-end against mocked
> transports — still not wired into the lifecycle (reconciliation remains
> planned). Workers, queue polling/lifecycle, recovery,
> liquidation, application composition, financial RPC processing and all
> remaining runtime wiring are still pending.
> See [docs/ROADMAP.md](docs/ROADMAP.md) for the current state.

## Architecture in one paragraph

Flutter Web is the user interface. Supabase provides authentication, PostgreSQL,
durable event queues, validation and the financial source of truth. This Python
engine performs trading execution, financial calculations, event processing and
keeps in-memory market/account state. Market data arrives from an existing
Cloudflare Price Feed Worker that receives BiQuote prices and distributes them
to Flutter Web and to this engine over WebSocket.

```
 Flutter Web ──RPC/reads──▶ Supabase ◀──RPC/claim/ack── TrustMoney Engine V2
      ▲                   (auth, Postgres,        (execution, Decimal financial
      │                    event queues,          math, in-memory state,
      │                    source of truth)       order/financial/liquidation)
      │                          ▲
      │                          │ durable events
      └──────── prices ────── Cloudflare Price Feed Worker ◀── BiQuote
                                   (already exists, not rebuilt)
```

The engine reads prices only from the price feed worker and writes financial
effects only through the existing Supabase RPCs. It does not own tables, does not
change the schema, and does not create new RPCs.

## Repository layout

```
tmtrustmoney_engine_v2/
├── pyproject.toml              # metadata, pytest / ruff / mypy configuration
├── .env.example                # environment variables, placeholders only
├── docs/
│   ├── ARCHITECTURE.md         # responsibilities, boundaries, flows
│   ├── ROADMAP.md              # phases and completion status
│   ├── DECISIONS.md            # architectural decisions and constraints
│   ├── CHANGELOG.md            # chronological change log
│   └── DEVELOPMENT.md          # workflow, testing, style, conventions
├── src/tmtrustmoney_engine/
│   ├── __main__.py             # entry point: config → logging → lifecycle
│   ├── app/lifecycle.py        # start-up/shutdown orchestration
│   ├── app/composition.py      # runtime wiring (monitor + Supabase client + price feed component)
│   ├── config/settings.py      # immutable validated settings
│   ├── config/secrets.py       # redacting secret value type
│   ├── domain/models.py        # domain entities (quotes, accounts, orders, instruments)
│   ├── marketdata/price_feed_client.py  # price feed client (Phase 4.4)
│   ├── state/                  # market state and account state implemented
│   ├── orders/validation.py    # structural order validator (Phase 5.3)
│   ├── orders/events.py        # typed V2 order-event parser (Phase 5.4A)
│   ├── orders/processor.py     # order processing (planned)
│   ├── financial/execution.py  # execution calculations (Phase 5.4A)
│   ├── financial/processor.py  # financial event processing (planned)
│   ├── liquidation/processor.py# liquidation processing (planned)
│   ├── integrations/supabase/
│   │   ├── contracts.py        # RPC names, auth contexts, typed requests
│   │   ├── errors.py           # error taxonomy and classification
│   │   ├── rpc.py              # single RPC boundary + client lifecycle
│   │   └── responses.py        # typed parsers for event-processing RPC returns
│   ├── events/                 # claiming, leases, retries, recovery (planned)
│   ├── health/monitor.py       # lifecycle state and readiness checks
│   └── logging/setup.py        # root logger configuration
└── tests/
    └── unit/                   # tests for the foundation and the Supabase boundary
```

Each module's docstring states its responsibility, its constraints, and whether
it is implemented or planned.

## Requirements

- Python **3.11** (3.11.x; the package declares `>=3.11,<3.12`)
- `pip` (any recent version) and a virtual environment

Runtime dependencies: `httpx` (async HTTP transport for the Supabase RPC
boundary; see [docs/DECISIONS.md](docs/DECISIONS.md), D-016) and `websockets`
(WebSocket library for the Cloudflare Price Feed Worker client, added in Phase
4.2 and implemented in Phase 4.4).

## Setup

```bash
cd tmtrustmoney_engine_v2
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
cp .env.example .env        # fill in local values; .env is git-ignored
```

The engine reads configuration from the process environment only; load `.env`
into the shell before running (see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)).

## Development commands

```bash
pytest                      # run the full test suite
ruff check .                # lint
ruff format --check .       # formatting check
ruff format .               # apply formatting
mypy                        # strict type check of src/ and tests/
python -m tmtrustmoney_engine   # start the engine (blocks until SIGINT/SIGTERM)
```

`python -m tmtrustmoney_engine` exits with a stable code (see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#process-exit-codes)):

| Code | Meaning |
| --- | --- |
| `0` | Clean startup and shutdown |
| `2` | Configuration missing or invalid; the engine never started |
| `3` | Startup failed; partially started components were cleaned up |
| `4` | Shutdown failed |
| `5` | Shutdown aborted by a second termination signal |

The first SIGINT/SIGTERM requests a graceful shutdown; a second signal aborts a
shutdown that is not completing and exits with code `5`.

## Configuration

| Variable | Required | Default | Validation | Purpose |
| --- | --- | --- | --- | --- |
| `TM_ENVIRONMENT` | no | `development` | `development`, `staging` or `production` | Runtime environment |
| `TM_LOG_LEVEL` | no | `INFO` | Standard level name | Log level |
| `TM_ENGINE_ID` | no | `engine-1` | 1-64 chars, letter/digit first, then letters, digits, `.`, `_`, `-` | Identity of this engine instance; owns claims and leases |
| `TM_SUPABASE_URL` | yes | — | `https` only, host required, no credentials, no fragment | Supabase project URL |
| `TM_SUPABASE_SERVICE_KEY` | yes | — | Non-blank, no line breaks; used exactly as provided | Server-side service role key (never exposed to clients) |
| `TM_PRICE_FEED_URL` | yes | — | `ws` or `wss` only, host required, no credentials, no fragment | WebSocket endpoint of the existing price feed worker |
| `TM_PRICE_FEED_TOKEN` | no | — | Blank means absent; otherwise used exactly as provided | Optional bearer token for the price feed worker (reserved; not sent until the worker's accepted header name is verified) |
| `TM_PRICE_STALENESS_SECONDS` | no | `5.0` | Positive finite number; bool, NaN, infinity, zero and negatives rejected | A quote older than this is unavailable, never executable |
| `TM_PRICE_STARTUP_TIMEOUT_SECONDS` | no | `15.0` | Positive finite number; bool, NaN, infinity, zero and negatives rejected | Bounded wait for initial fresh prices on startup |

Validation failures name the variable and the rule, never the value. Secrets are
never committed: `.env.example` contains placeholders only, and credentials are
wrapped in `config/secrets.py:Secret`, which redacts them from `repr`, `str`,
formatting and `dataclasses.asdict`. The real value is available only through an
explicit `reveal()` call.

## Supabase integration

The engine talks to Supabase through exactly one module
(`integrations/supabase/`). It uses the **existing** RPCs only: no schema
changes, no new tables, no migrations, no arbitrary SQL.

- **Contracts are centralised.** `contracts.py` holds the RPC names, their
  authentication context and their confirmed return relation, plus immutable
  typed request models whose argument mappings are the exact `p_*` shapes.
  `Decimal` is serialised as a decimal string, `UUID` as canonical text, and
  `float` is rejected. The 12 engine event-processing contracts
  (claim/complete/fail/renew for order, financial and liquidation events) are
  typed and client-validated against the documented SQL bounds (worker id,
  batch size 1–50, lease 10–300 s, retry delay 1–3600 s with default 30 for
  order, financial and liquidation events — verified against the live SQL).
- **Two authentication contexts.** User-facing request RPCs (order, cancel,
  close, withdrawal, deposit, admin decisions) require an authenticated user's
  JWT and are called by Flutter directly. The engine calls only service-role
  operations: automatic TP/SL events, liquidation enqueue, and the event
  claiming/leases/completion/failure RPCs (contracts implemented; no workers run
  yet). It refuses user-context RPCs rather than standing in for a user, and it
  never assumes admin rights.
- **Errors are classified once** into authentication, authorization, validation
  or business rejection, not found, timeout, network, server, rate limit,
  protocol and boundary failures, each with a fixed retryability.
- **Numbers stay exact.** Responses are decoded so JSON numbers become
  `Decimal`, never `float`; `numeric` arguments are sent as decimal strings and
  a `Decimal` inside a `jsonb` payload is sent as a JSON number. Completion
  account snapshots must be all-`Decimal` numbers (`margin_level` nullable JSON
  null); quoted numerics, `float` and `bool` are rejected. Unknown JSONB fields
  are preserved.
- **Retries are safe or absent.** A call is retried only when the failure proved
  nothing was applied, the request is retry-safe and a durable `p_request_id` is
  present, preserved byte-identically across attempts. An uninterpretable
  success is never retried. The event-processing RPCs send no `p_request_id`,
  so they are never retried by the client: their idempotency is SQL-side.
- **Outcomes are honest.** Errors report how many attempts were made and whether
  the operation may have committed (`requires_reconciliation`); such an outcome
  is resolved by its request id, never by replaying with a new one.
- **Readiness is earned.** Startup performs no network I/O; a successful round
  trip reports the `supabase` check healthy. Until that happens the engine runs
  but is not ready. That check proves connectivity and service-role
  authentication only — not event-processing readiness, since Phase 2 starts no
  workers.

The service key is server-side only. It is wrapped in `Secret`, attached only to
outbound headers, and never appears in logs, exceptions, payloads or client code.

## Health and readiness

The health model distinguishes lifecycle state (`starting`, `running`,
`degraded`, `stopping`, `stopped`, `failed`) from readiness:

- `healthy` — running and no recorded check is failing;
- `ready` — running and every **declared** required check has reported a pass.

An engine that declares no required checks is never ready, so a process whose
readiness probes are not wired cannot look ready by accident. A failing required
check moves the state to `degraded`; it returns to `running` when the check
passes again. Entering `running` immediately reconciles required checks recorded
during `starting`, so a failed pre-startup check degrades the engine right away.
`failed` is terminal for the run.

## Non-negotiable engineering rules

- Python 3.11 and type hints everywhere; `mypy --strict` on `src/` and
  `tests/`.
- `Decimal` for money, prices, quantities, rates and PnL. **`float` is never used
  for a financial or trading calculation.**
- Business rules live in `domain/` and the processors; they never import
  Supabase or WebSocket clients.
- Orders are validated structurally before any execution decision
  (`orders/validation.py`, Phase 5.3): instrument existence/enabled, symbol
  consistency, size min/max/step alignment (`Decimal`-exact), SL/TP direction,
  and fresh-quote availability for market orders (the `MarketQuote` model
  guarantees both bid/ask sides). Unconfirmed rules — per-type price fields and
  open/close discrimination of persisted rows — are documented, never invented.
- Claimed order events are parsed strictly and typed (`orders/events.py`, Phase
  5.4A): `place_order` mirrors the confirmed request contract, `cancel_order`
  payloads must be empty, and `close_order` payloads are empty (manual) or carry
  `close_reason` = `take_profit`/`stop_loss`; malformed events raise
  `OrderEventError` with stable `OrderEventReason` codes, and
  `execution_request_id` is a deterministic UUIDv5 over the order id so retries
  reuse the same durable id.
- Execution calculations are pure and deterministic (`financial/execution.py`,
  Phase 5.4A): 8-dp half-up rounding, commission = `(size / step_size) ×
  0.40`, margin = `(size × contract_size × price) / leverage` (leverage from
  the account), inclusive pending-trigger boundaries against the relevant
  Bid/Ask side (buy limit/stop against ask, sell limit/stop against bid),
  Bid/Ask
  market fills, and `free_margin = equity - used_margin - pending_margin` with
  pending-margin transfers on fill/reject — all `Decimal`-only, no I/O, no
  randomness.
- Supabase is the financial source of truth; in-memory state is derived and
  disposable. A financial mutation counts only after its atomic Supabase RPC
  succeeds; RAM is never updated optimistically before that point.
- RPC calls go through `integrations/supabase/` only. A new RPC is added to the
  contract registry (with its auth context) before anything may call it, and a
  retry never changes the request id.
- Liquidation is one atomic account-level operation committed through
  `complete_liquidation_event_v2`; it is never split into independent normal
  close-order events.
- No fake prices, fake orders or simulated financial results, in code or tests.
- Documentation is part of the deliverable of every task.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — components, boundaries, flows
- [docs/ROADMAP.md](docs/ROADMAP.md) — phases and current status
- [docs/DECISIONS.md](docs/DECISIONS.md) — decisions and constraints
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — chronological changes
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — workflow, testing, style
