# Architecture

This document describes the components of TrustMoney Engine V2, their
responsibilities, their boundaries and how they communicate. It reflects the
**current** state of the repository: the foundation (configuration, logging,
health, lifecycle), the Supabase integration boundary, the market data stack
(quote model and price settings, Phase 4.2, the in-memory market state, Phase
4.3, and the WebSocket price-feed client, Phase 4.4), the in-memory account
state (Phase 5.2), the structural order validator (Phase 5.3), and the typed V2
order-event parser plus the pure execution-calculation module (Phase 5.4A) are
implemented; the trading event pipeline and financial/liquidation processors
are described as intended design and marked as planned.

## System context

| System | Owns | This repository |
| --- | --- | --- |
| Flutter Web | User interface, user actions | out of scope |
| Supabase | Auth, PostgreSQL, durable event queues, validation, financial source of truth | consumed through existing RPCs only |
| Cloudflare Price Feed Worker | Receiving BiQuote prices, fanning them out to Flutter and the engine | consumed over WebSocket; never rebuilt or redeployed here |
| Python Engine (this repo) | Trading execution, financial calculations, event processing, in-memory market/account state | implemented here |

### Communication paths

- **Price feed → engine:** persistent WebSocket connection to the existing
  Cloudflare worker. The engine captures its own receive time for every message
  and measures freshness from that local clock; the worker's timestamps are
  source/ordering metadata, never the freshness basis.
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

`app/composition.py` is the composition root: it builds the health monitor, the
Supabase client, the price feed component (client + shared `MarketState` +
health) and the `Application`, and it is the only place where infrastructure is
constructed. Adding a component means adding it there, not in the bootstrap.
Components are wired in dependency order: Supabase client first, then the price
feed component.

`__main__.py` is the bootstrap: it loads `Settings`, configures logging, calls
`build_application(settings)` and owns signal handling. It contains no wiring.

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

The market quote value object (`MarketQuote`) is implemented (Phase 4.2): a
frozen, all-`Decimal` snapshot (`symbol`, `bid`, `ask`, `mid`, `timestamp`,
`received_at`, `source`) validated against the Cloudflare Price Feed Worker tick
contract, with timestamps normalised to UTC and invalid constructions raising
`DomainValidationError`.

Phase 5.1 added the pure domain entities that the later account-state, order-
validation, event-processing and financial phases will build on. They are
aligned with the actual Supabase table definitions (`public.orders`,
`public.instruments`, `trading_accounts`) and their CHECK constraints:

- `AccountSnapshot` / `Account` — `AccountSnapshot` mirrors the confirmed
  `complete_*_event_v2` snapshot fields (`balance`, `equity`, `floating_pnl`,
  `used_margin`, `free_margin`, `pending_margin` as `Decimal`, `margin_level`
  nullable). The confirmed CHECK constraints are enforced: `used_margin >= 0`
  and `pending_margin >= 0`; `balance`, `equity`, `floating_pnl`,
  `free_margin` and `margin_level` remain sign-unrestricted because the
  liquidation contract permits negative balance/equity/free_margin. `Account`
  adds the confirmed `trading_accounts` state fields: UUID `user_id`, integer
  `leverage` (`> 0`, booleans rejected), `liquidation_status`
  (active/liquidating/liquidated), `is_active`, and nullable `liquidated_at` /
  `liquidation_id`. No other cross-field financial constraints are enforced
  because the SQL contracts do not confirm them.
- `Order` — aligned with the confirmed `public.orders` table: identity, symbol,
  side, order type, size, status, integer leverage, margin, commission, pnl,
  version, account/user ids, execution request id, client request id, and
  nullable entry/pending/exit/take-profit/stop-loss prices, close/cancel/reject
  reasons, liquidation id, and filled/closed timestamps. Confirmed CHECK
  constraints are enforced (`size > 0`, `leverage > 0`, `version > 0`,
  `margin >= 0`, `commission >= 0`, positive optional prices, unrestricted
  `pnl` sign).
  `client_request_id` is nullable (persisted); the stricter new-order RPC
  requirement lives in the integration-layer request contract. No lifecycle
  transitions or cross-field rules are modelled because none are confirmed.
- `Instrument` — aligned with the confirmed `public.instruments` table: symbol,
  display name, kind (crypto/metal/oil/index), min/max/step size, price
  precision (integer 0..10), `contract_size` and `enabled`. The seven-symbol
  worker catalog is not hardcoded here. No extra rules (for example a size-step
  alignment check) are invented because none are confirmed.
- Enums `OrderSide`, `OrderType`, `OrderStatus`, `CloseReason`, `InstrumentKind`,
  `LiquidationStatus` restricted to the SQL-evidenced values; no state-transition
  model is implemented because none is confirmed.
- No `Position` entity: an independent position concept is not established by the
  current architecture and is reported as unresolved rather than invented. No
  new error types were added: `DomainValidationError` remains the single domain
  error, and a rejection-reason taxonomy is deferred to order validation.

Confirmed database constraints are enforced in the domain models; Engine-level
business rules that are not confirmed (transitions, quantisation/step alignment,
additional account snapshot sign/cross-field rules beyond the confirmed non-negative
`used_margin` / `pending_margin`) are explicitly deferred to later phases (see
DECISIONS.md, D-026).

Current state: `MarketQuote` (Phase 4.2) and the Phase 5.1 entities implemented;
account state implemented (Phase 5.2); structural order validation implemented
(Phase 5.3, see `orders/validation.py`).

### Market data (`marketdata/`)

The existing Cloudflare Price Feed Worker is the engine's sole source of market
prices. `marketdata/price_feed_client.py` (implemented, Phase 4.4) is the
WebSocket client for that worker: connection, reconnect with bounded exponential
backoff, Decimal-safe decoding, stale-snapshot rejection and publishing accepted
quotes into in-memory market state.

Phase 4.2 laid the foundations: the `websockets` dependency, the immutable
all-`Decimal` `MarketQuote` domain model (see above), and the price settings
`TM_PRICE_STALENESS_SECONDS` (default 5 s) and
`TM_PRICE_STARTUP_TIMEOUT_SECONDS` (default 15 s). The client captures the
Engine-local receive time the moment each message arrives and uses it (not the
worker's `received_at`) as the freshness basis; readiness wiring (health
registration and startup timeout) is a later Phase 4 step.

The client decodes `connected` and `tick` messages with `json.loads(...,`
`parse_float=Decimal)`, so JSON prices become `Decimal` — never `float`. The
initial `connected` snapshot is read from the worker's durable storage and can
be arbitrarily old, so snapshot prices are **never** inserted into usable
market state; only live `tick` messages are authoritative. Malformed or invalid
messages are logged and dropped without failing the connection.

The reconnect backoff resets only after a valid `connected` handshake is
received — the handshake identity must be exactly `service` =
`trustmoney-price-hub` and `provider` = `BiQuote` — so a socket that opens
without the handshake, or delivers a malformed, incomplete or mismatched
`connected` message, does not reset it. Connection status (`is_connected`)
indicates an open socket only and is never equivalent to fresh-price readiness,
which depends on live `tick` arrivals.

Rules: never fabricate, replay or simulate prices; a stale quote is reported as
unavailable, not used; prices are never persisted by the engine, and there are
no per-tick Supabase writes or polling. The client sends no authentication
header in this phase: the deployed worker's accepted header name is not yet
verified, so the configured `TM_PRICE_FEED_TOKEN` is left unused.

Current state: client implemented (Phase 4.4) against a mocked WebSocket.
`app/price_feed_component.py` (Phase 4.5) wraps the client, the shared
`MarketState` and the health monitor into a lifecycle component: `start()` runs a
bounded initial readiness wait (`TM_PRICE_STARTUP_TIMEOUT_SECONDS`, default 15 s)
and continues degraded on timeout without raising; a lightweight periodic
evaluator re-evaluates per-symbol freshness and reports the required
`price_feed` health check, automatically moving the engine back to `running`
when all seven symbols become fresh. The health monitor reconciles
already-recorded required checks when the application enters `running`, so the
engine is `degraded` immediately on startup completion (no evaluator tick
needed). Shutdown cancels and awaits the evaluator and then stops the client.

### State (`state/`)

In-memory market state (latest accepted price per instrument plus timestamp) and
account state (accounts, balances, open positions the engine is actively
working with).

`MarketState` (implemented, Phase 4.3/4.4) stores at most one latest accepted
`MarketQuote` per supported symbol inside a private immutable envelope that also
holds the Engine-local receive time. It answers freshness questions against a
caller-supplied UTC `now`:

- a quote is fresh when `now - local_received_at <= TM_PRICE_STALENESS_SECONDS`
  (default 5 s; the boundary is inclusive);
- freshness is measured exclusively from the Engine-local receive time captured
  when the quote arrived (Phase 4.4), never from the worker's `received_at`, so
  cross-machine clock skew and future-dated worker timestamps cannot affect
  local freshness. The exchange `timestamp` remains informational/opaque.
  `MarketState.accept()` requires an explicit `local_received_at` (timezone-
  aware, normalised to UTC); there is no fallback to the worker's `received_at`,
  which remains the ordering key and source metadata only;
- strictly newer quotes replace the stored quote; older and equal-timestamp
  quotes are rejected without changing state — `received_at` is the acceptance
  ordering key, not a monotonic clock; a future-dated `received_at` can occupy
  a slot and block older worker timestamps (documented clock-skew limitation),
  but never extends local freshness;
- overall market-data readiness requires a fresh quote for **all seven**
  supported symbols; a missing or stale symbol never hides another symbol's
  fresh quote;
- the stored latest quote is kept even after it goes stale so its status can be
  inspected, but only `fresh_quote` / `fresh_snapshot` / `ready` promise usable
  data — stale quotes are never returned by those APIs.

`AccountState` (implemented, Phase 5.2) is a synchronous, in-memory store of
trading accounts and their orders (see `DECISIONS.md`, D-027):

- it holds multiple accounts (each an immutable `Account` record with its
  confirmed `AccountSnapshot`) plus multiple orders per account; order
  ownership is checked by `account_id` and an order id may exist under at most
  one account; no `user_id` equality rule between account and order is
  invented (not confirmed);
- `upsert_account` replaces an account record without touching its orders;
  `upsert_order` is last-call-wins for the same order id and account and
  preserves the supplied `Order.version` (monotonicity is not assumed, so no
  stale-update rejection is applied — stronger protection is deferred until
  the data-source update contract is confirmed); `OrderStatus` values are
  stored verbatim with no invented transition rules and no automatic pruning —
  removal is explicit through idempotent `remove_order`;
- `replace_account_state` atomically replaces an account record and its
  complete order collection: the entire incoming collection is validated
  (types, ownership, duplicate order ids, no order id owned by another
  account) before any state changes, so a failure leaves previous state
  unchanged;
- internal collections are never exposed — read APIs return tuples or
  immutable domain objects, and unknown account ids yield empty tuples or
  `None`;
- Phase 5.5 adds a whole-engine load path: `replace_snapshot()` replaces the
  instrument registry, all accounts and all orders from one validated
  `StateSnapshot`; the snapshot validates its own internal consistency (member
  types, no duplicate account ids / order ids / instrument symbols, every
  order referencing a present account) before anything is changed. The
  replacement then applies the collections sequentially to the store — a
  validated, all-or-nothing replacement, not a thread-safe atomic reference
  swap. `trading_accounts` has no `account_id` column: the projection aliases
  the real `id` primary key to the parser's `account_id` response key and
  orders by `id.asc` (verified against the live schema).

Rules: derived and disposable — rebuildable from Supabase and the feed; never
authoritative; each slice is mutated only by its owning component (the market
data client publishes accepted quotes into `MarketState`).

Current state: market state implemented (Phase 4.3); account state implemented
(Phase 5.2), built by `build_account_state()` in `app/composition.py` as a
non-lifecycle container (not wired into the `Application`, no consumers yet).
Phase 5.5 added the read-only load foundation: `SupabaseClient.read_table`
(typed PostgREST reads with bounded `Range` pagination, `Content-Range`
completeness and a hard row bound), the strict parsers in
`integrations/supabase/reads.py`, the immutable `StateSnapshot`, and
`app/account_state_loader.py` (`load_account_state_snapshot` /
`load_and_replace`). It is not yet wired into the lifecycle; reconciliation
with Supabase remains planned (see ROADMAP).

### Order processing (`orders/`)

Turns claimed order events into validated executions against market and account
state, produces execution results and hands financial consequences to financial
event processing. It is the only owner of the order state machine.

Rules: re-derive quantities and prices from authoritative data, never trust
client-supplied values; reject with a defined reason instead of guessing.

Phase 5.3 added the structural order validator, `orders/validation.py`, the
first implemented piece of this package. It is pure, synchronous and stateless:

- public API: `validate_order(order, *, instrument, quote_state, now=None)`,
  raising `OrderValidationError` (a `ValueError` carrying a stable
  `OrderValidationReason`) on the first violation;
- the caller supplies the resolved `Instrument`; `None` is the explicit
  missing-instrument result (unknown instrument). A disabled instrument, a
  symbol mismatch between order and instrument, size violations (positive,
  min/max, exact `Decimal` step alignment) and the confirmed SL/TP directional
  relationships (buy: SL < entry < TP; sell: TP < entry < SL) are rejected;
- market orders additionally require a fresh quote, checked through the
  existing `MarketState` semantics (never duplicated): unsupported symbol,
  missing quote and stale quote are distinct reasons, plus a final symbol
  consistency check on the fresh quote. The `MarketQuote` domain model itself
  guarantees both sides (bid and ask are mandatory, finite, positive Decimals
  validated at construction), so the validator does not check optional quote
  sides. The confirmed Bid/Ask mapping is captured as the pure helper
  `execution_quote_side(position_side, *, closing)`, whose caller must
  explicitly supply the `closing` boolean; `validate_order` never infers
  open/close intent, so it performs no side mapping;
- none of the unconfirmed rules are invented: per-type required/forbidden price
  fields (for example `pending_price` for limit/stop) are not enforced, and
  authoritative open/close discrimination of persisted close orders is deferred
  until the order-event contract explicitly provides it — the validator never
  infers it from `close_reason`/`exit_price`/`closed_at`
  (see DECISIONS.md, D-026/Q-009).

Phase 5.4A added the typed V2 order-event parser, `orders/events.py`. A claimed
row from `claim_order_events_v2` is an opaque mapping (D-022, Q-007); this
module turns one row into an immutable, validated order event model:

- the operation is decided by `event_type` (`place_order` / `cancel_order` /
  `close_order`) and the order id only — nothing is ever inferred from
  `exit_price` / `close_reason` / any other traded field;
- `parse_order_event(record)` returns a frozen `PlaceOrderEvent` /
  `CancelOrderEvent` / `CloseOrderEvent`; `parse_order_events(records)` parses a
  claimed batch preserving order. The live `claim_order_events_v2` returns
  `SETOF order_events` whose primary key is `id`, mapped to the internal
  `event_id`; the remaining assumed row keys (`request_id`, `user_id`,
  `event_type`, `order_id`, `payload`) are documented assumptions pinned in
  D-029. Unknown top-level row columns are preserved by the claim parser and
  ignored here;
- payloads are validated strictly per type: `place_order` mirrors the confirmed
  `create_order_request_v2` arguments (unknown fields rejected, no `order_id`,
  `Decimal`-only JSON numbers, positive finite sizes/prices, non-empty strings,
  enum membership); `cancel_order`'s payload must be empty `{}`; `close_order`'s
  payload is empty `{}` (manual close) or contains exactly `close_reason` =
  `take_profit` / `stop_loss` (automatic close) — an explicit allow-list, not
  enum membership, because `CloseReason` also contains `LIQUIDATION`;
- malformed events raise `OrderEventError` with a stable `OrderEventReason` code
  (missing/invalid identity fields, unsupported event type, malformed payload,
  unknown payload fields, invalid payload fields);
- `execution_request_id(order_id)` derives a deterministic UUIDv5 execution
  request id over the order id under the fixed documented namespace
  `EXECUTION_REQUEST_NAMESPACE`, so a retry of the same logical execution reuses
  the same durable id (never a freshly generated random UUID; D-029).

Current state: structural order validation (Phase 5.3) and typed order-event
parsing (Phase 5.4A) implemented; order event processing, execution wiring and
financial handoff still planned (Phase 5+).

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

Phase 5.4A added the pure, stateless order-execution calculation module,
`financial/execution.py`, the financial twin of the structural validator: it
computes the values an execution decision needs and the account snapshot that
results from it. It performs no I/O and mutates nothing; every money, price and
quantity is `Decimal` (D-004):

- the single rounding policy: 8 decimal places, half-up
  (`ROUNDING_PRECISION` = `0.00000001`, `ROUNDING_MODE` = `ROUND_HALF_UP`),
  matching PostgreSQL `numeric` round semantics; `quantize` is the shared
  rounding function, applied uniformly to balance, equity, floating PnL, free /
  used / pending margin and margin level;
- `commission_for` = `(size / step_size) × 0.40`; `margin_for` =
  `(size × contract_size × price) / leverage`, with leverage taken from the
  account (never hardcoded);
- the four pending trigger conditions (`PendingTriggerKind` buy/sell ×
  limit/stop) with inclusive boundaries against the relevant Bid/Ask side
  (`pending_trigger_kind`, `PendingTrigger.is_triggered`): buy limit/stop
  against the ask, sell limit/stop against the bid — the mid is never used to
  evaluate a trigger;
- `execution_price`: a pending order fills at the mid (cross) once its trigger
  condition is satisfied (`PendingOrderNotTriggeredError` otherwise); a market
  order uses the confirmed Bid/Ask mapping (open buy → ask, open sell → bid,
  close buy → bid, close sell → ask), mirrored intentionally because `financial/`
  cannot import `orders/` (D-008);
- `compute_equity` (balance + floating PnL) and `compute_margin_level`
  (`(equity / used_margin) × 100`, `None` when no margin is in use);
- `apply_pending_fill` (reserved margin moves pending → used, commission
  deducted from balance) and `apply_pending_reject` (reserved margin released
  back into free margin), raising `SnapshotCalculationError` for impossible
  transfers. The canonical snapshot invariant `free_margin = equity - used_margin
  - pending_margin` is preserved.

Current state: the pure execution-calculation module is implemented (Phase
5.4A); the financial processor and its RPC port remain planned (Phase 6).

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

Current state: planned (Phase 7). Margin rules and thresholds are not defined
yet and will be recorded in `DECISIONS.md` before implementation.

### Event pipeline (`events/`)

The event-processing pipeline in this section is planned and not yet
implemented: no event workers, polling or background processing exist, so none
of these steps currently execute retries.

`events/queue.py` — claim, lease, extend, acknowledge, fail and retry events
using `TM_ENGINE_ID` as the owner.
`events/recovery.py` — find expired-lease events owned by this engine instance
(including a previous process) and decide whether to re-process, treat as
already applied, or fail with a reason.

Rules: two instances never process the same event; a retried event either
completes or fails with a reason; recovery relies on idempotent processors
instead of assuming an interrupted event had no effect.

Current state: planned (Phase 2 continuation). The RPC signatures that blocked
this work are confirmed and modelled in Phase 3 (D-022); the worker
implementation itself remains deferred until the returned record columns and
completion-result schemas are confirmed (Q-007).

### Supabase integration (`integrations/supabase/`)

One centralised boundary around the **existing** RPCs. Five modules, one purpose
each:

- `contracts.py` — the single registry of RPC names, their authentication
  context and their confirmed return relation, plus immutable typed request
  models whose `arguments()` methods are the exact `p_*` mappings. Nothing else
  in the engine spells an RPC name or builds an argument dictionary.
- `json_codec.py` — the only JSON codec. It decodes responses with
  `parse_float=Decimal`, validates the decoded tree (no `float`, string keys
  only, `NaN`/`Infinity` rejected), and encodes outbound values deterministically
  with two numeric forms: decimal text for `numeric` arguments, a JSON number for
  a `Decimal` inside a `jsonb` payload (D-019, D-020).
- `errors.py` — the error taxonomy, outcome metadata and the one place where an
  HTTP status is classified.
- `rpc.py` — `SupabaseClient`: owns one `httpx.AsyncClient`, attaches
  `apikey`/`Authorization` from the configured service key, posts to
  `{TM_SUPABASE_URL}/rest/v1/rpc/{name}`, applies timeouts and the retry policy,
  and reports a `supabase` readiness check.
- `responses.py` — typed parsers for the engine event-processing RPC returns:
  claim batches (one row per event record, unknown fields preserved), completion
  objects, fail status strings and renewal booleans. A malformed success is a
  `SupabaseProtocolError` with `possibly_committed=True` (D-022).

#### Serialisation

| Value | `numeric` RPC argument | `jsonb` payload | Response |
| --- | --- | --- | --- |
| `Decimal` | canonical decimal string (`"1.50"`) | JSON number (`1.50`) | `Decimal` |
| `int` | JSON number | JSON number | `int` |
| `str` | JSON string | JSON string | `str` |
| `bool` / `None` | unchanged | unchanged | unchanged |
| `float` | rejected | rejected | never produced |
| `UUID` | canonical text by the request model | rejected (not a JSON type) | n/a |

A `numeric` argument is a string because PostgREST casts it to the declared
parameter type; a `jsonb` value has no such cast, so a quoted number would change
the stored type. Neither path uses `float`.

The event-processing completion RPCs validate `p_account_snapshot` with
`jsonb_typeof(...) = 'number'`. The `AccountSnapshot` request model therefore
requires `balance`, `equity`, `floating_pnl`, `used_margin`, `free_margin` and
`pending_margin` to be `Decimal` (encoded as JSON numbers, never quoted strings),
allows `margin_level` to be `None` (JSON null), and rejects `float` and `bool`;
unknown JSONB fields are preserved (D-022).

A decoded payload containing a `float` is impossible by construction and is
treated as a defect; invalid or non-standard JSON in a 2xx response is a
`SupabaseProtocolError` that is never retried (the mutation may have committed).

#### Authentication boundaries

| Context | RPCs | Called by |
| --- | --- | --- |
| User JWT | create order / cancel / close request, withdrawal request, admin transaction decision, admin balance adjustment, deposit request | Flutter Web, directly against Supabase |
| Engine service role | engine TP/SL close event, liquidation enqueue, claim/lease/complete/fail for every queue | this engine |

`service_role` bypasses row-level security, so it must never stand in for a user.
`SupabaseClient` therefore refuses any request whose contract requires a user
context (`SupabaseBoundaryError`) instead of substituting its key. Admin
authorisation is enforced by the RPC itself, not assumed here. The service key is
server-side only: it is a `Secret`, is attached only to outbound headers,
and appears in no log line, exception or payload.

#### Error classification

| Failure | Type | Retryable |
| --- | --- | --- |
| 401 | `SupabaseAuthenticationError` | no |
| 403 | `SupabaseAuthorizationError` | no |
| 400 / 409 / 422 | `SupabaseValidationError` (validation or business rejection) | no |
| 404 | `SupabaseNotFoundError` (missing RPC or object) | no |
| 429 | `SupabaseRateLimitError` | yes |
| 5xx | `SupabaseServerError` | yes |
| connect / read / timeout | `SupabaseNetworkError`, `SupabaseTimeoutError` | yes |
| unparsable 2xx body | `SupabaseProtocolError` | no |
| unreadable 2xx body (`httpx.DecodingError`) | `SupabaseProtocolError` | no |
| user-context RPC attempted | `SupabaseBoundaryError` | no |

Two failures are easy to miss because they are not `TransportError`s: a body
that cannot be decompressed or decoded (`httpx.DecodingError`) and JSON too
deeply nested for the parser (`RecursionError`, normalised into `JsonCodecError`).
Both are caught at the boundary and classified as a `SupabaseProtocolError`, so
no failure leaves the client as a raw `httpx` or interpreter exception.

Messages carry the operation name, HTTP status, PostgREST code and a truncated
server message; arguments, headers and credentials are never included, so an
exception can be logged as-is. Only the first 8 KiB of an error response is used
for classification and messaging; if that cut leaves invalid JSON, the leading
`code` and `message` fields are recovered textually so the diagnosis survives.

Every error also carries the outcome metadata:

- `attempts` — HTTP attempts actually made (`0` when nothing was sent);
- `possibly_committed` — the database may have committed without confirmation:
  a timeout or transport error after the request could have been written, a 5xx
  or unexpected 3xx, or a 2xx whose body could not be decoded (malformed JSON,
  nested too deeply, or an undecodable compressed body). Statuses that reject the
  request (400, 401, 403, 404, 409, 422, 429) are not marked;
- `requires_reconciliation` — shorthand for `possibly_committed`: resolve by the
  durable request id, never by generating a new one.

#### Retry policy

Three attempts with exponential backoff, and only when **all** of: the error is
classified retryable, the request is marked `retry_safe`, and the request's
declared durable id is a non-nil UUID **and** is the exact value serialised as
`p_request_id`. The check is structural and bound to the wire: a request that
claims retry safety without an id, or whose attribute differs from the argument
it sends, is never retried. The body is serialised once, so the request id and
every other byte are identical on every attempt (D-018). A `Retry-After` integer header on a 429 replaces the backoff
for that attempt (capped at 30 s); absent, invalid or HTTP-date forms fall back to
normal backoff. A transport failure retries; a received-but-uninterpretable
success does not, because the mutation may already have committed (D-014).

Idempotency itself is a database property, and it is documented as identity-only:
both engine mutations return the existing event for a known `request_id`, while
`enqueue_liquidation_v2` does not compare the stored payload with the new one
(D-021).

The engine event-processing RPCs (claim/complete/renew/fail) carry **no**
`p_request_id`, so the structural guard above never retries them; their safety is
SQL-side (claim ownership, atomic completion idempotency, lease renewals), never
client replay (D-022).

#### Readiness

Startup performs no network I/O, so bad credentials do not prevent the process
from booting. Every call reports into the `supabase` health check: a pass on a
decodable success, a failure (with a secret-free reason) on any failure,
including an undecodable success. `check_health()` offers an explicit probe of
the REST root.

This check proves **connectivity and service-role authentication only**. It does
not prove event-processing readiness: Phase 2 starts no workers and claims no
events, so `ready` here means "Supabase reachable and authenticated", and that is
all it means until processing checks are added with the pipeline.

Rules: no schema changes, no new tables, no new RPCs, no arbitrary SQL surface,
no second HTTP path for individual features.

Current state: implemented and unit-tested against mocked transports (Phase 2).
The 12 engine event-processing RPC contracts are confirmed, modelled and tested
(Phase 3), so they are callable through the client; event worker implementations
are still out of scope (Q-007).

### Health and diagnostics (`health/`)

`health/monitor.py` — lifecycle state plus named readiness checks (price feed
connected and fresh, Supabase reachable, workers alive) reported by components.
It performs no I/O itself.

States: `starting`, `running`, `degraded`, `stopping`, `stopped`, `failed`. A
failing required check moves `running` to `degraded` and back again when it
passes; `failed` is terminal for the run. Transitioning into `running`
immediately reconciles already-recorded required checks, so an unhealthy check
recorded while `starting` degrades the engine the moment startup completes —
there is no transient healthy/ready `running` window.

Health and readiness are separate properties of a snapshot:

- `healthy` — running and no recorded check is failing;
- `ready` — running and every **declared** required check has reported a pass.
  Declaring no required checks means never ready, so an unwired process cannot
  look ready by accident.

Each check result carries its name, outcome, optional reason and timestamp. Reasons
are diagnostic text and must not contain secrets.

Current state: implemented (states, degradation, readiness, per-check results).
The `supabase` check is declared as required and reported by `SupabaseClient`
after each round trip. The `price_feed` check is declared as required and
reported by `PriceFeedComponent` (Phase 4.5) with a five-way classification, in
priority order: `disconnected` (no open WebSocket), `awaiting handshake`
(connected but no valid worker `connected` handshake), `missing symbols` /
`stale symbols` (per-symbol freshness against `TM_PRICE_STALENESS_SECONDS`, with
the affected symbols named), and `ready` when all seven supported symbols have a
fresh quote. An open WebSocket alone is never readiness. A failing required check
degrades `running` to `degraded`; when all seven symbols become fresh the check
passes and the engine returns to `running`.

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
integrations ──▶ config, health, domain, events, financial, liquidation
app          ──▶ all of the above (wiring only)
```

Arrows mean "may import". Rules that keep the graph acyclic:

- `domain` and the foundation modules import nothing from the engine except
  themselves;
- processors never import `integrations/`: they depend on a port that their own
  package owns and receives an implementation through constructor parameters;
- adapters in `integrations/supabase/` implement those ports and are the only
  modules that know a concrete client; they may read validated `config` and
  report into `health`, and they import no processor;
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

Phase 2 implements the RPC boundary itself (`integrations/supabase/`), not the
per-capability ports: those are added together with the processor that consumes
them (`financial` in Phase 6, `events` and `liquidation` in Phases 2b/7), so no
speculative interface is written before its rules are known. The ownership table
above is the contract; the boundary module is the single adapter underneath it.

## End-to-end flow (target design)

1. Flutter submits a user action; Supabase validates it and enqueues a durable
   event.
2. The engine claims a batch of events with a lease owned by `TM_ENGINE_ID`.
3. An order event is processed against price feed state and account state; an
   invalid order is rejected with a recorded reason.
4. Financial consequences are applied through the Supabase RPCs, idempotently.
   The effect commits only when the RPC succeeds; a failure leaves the event
   eligible for retry and no in-memory state has been advanced.
5. The event is acknowledged, or failed with a reason and scheduled for retry
   (planned; the event processors are not yet implemented).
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
