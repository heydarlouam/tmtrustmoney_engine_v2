# Changelog

All meaningful changes to TrustMoney Engine V2 are recorded here, newest first.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries describe the delivered state only: work in progress is listed as planned
in `ROADMAP.md`, not here.

## [Unreleased]

### Phase 5.5 — Read-only Supabase state-loading foundation

Implements a typed, read-only state-loading foundation: confirmed-table reads
through PostgREST with explicit column projections and deterministic ordering,
strict row-to-domain parsers, an immutable validated bundle, and validated
full-state replacement in `AccountState`. Read-only throughout — no SQL
interface, no Supabase schema/RPC changes, no workers or lifecycle wiring; no
new dependencies; no network in tests (`httpx.MockTransport` only).

#### Added

- `integrations/supabase/contracts.py` — `ReadableTable` enum, `TableProjection`
  frozen dataclass and the `TABLE_PROJECTIONS` registry covering `instruments`,
  `trading_accounts` and `orders` with explicit column projections and unique,
  stable ordering keys (page without gaps).
- `integrations/supabase/rpc.py` — `SupabaseClient.read_table(...)` +
  `ReadResult`: bounded `Range`-based pagination (per-request page cap),
  completeness via `Content-Range` total or short-page detection, a hard
  absolute row bound, and reuse of the existing error taxonomy with
  `possibly_committed=False` on every failure (reads never commit).
- `integrations/supabase/reads.py` — strict row→domain parsers
  (`parse_instrument_row`, `parse_account_row`, `parse_order_row`) and public
  fetch functions (`load_instruments`, `load_trading_accounts`,
  `load_orders`); fractional numbers become `Decimal`, UUID/timestamp columns
  are canonicalised to UUID/UTC, and any row the domain rejects is a
  `SupabaseProtocolError` naming the row and cause.
- `state/snapshot.py` — immutable `StateSnapshot` bundle that validates member
  types and internal consistency (no duplicate instrument symbols / account
  ids / order ids; every order references a present account).
- `state/account_state.py` — instrument registry (`instruments()` /
  `instrument(symbol)`) and `replace_snapshot()` whole-state replacement.
- `app/account_state_loader.py` — composition-root orchestration:
  `load_account_state_snapshot(client)` reads the three tables concurrently into
  one validated snapshot; `load_and_replace(client, state)` applies it
  atomically, leaving `state` untouched on any failure.
- Tests — `test_supabase_reads.py` (URL/headers/pagination/completeness/failure
  classification), `test_supabase_read_parsers.py` (happy paths and rejection
  modes for all three tables), `test_state_snapshot.py` (bundle validation) and
  `test_account_state_loader.py` (end-to-end load + atomic replace + failure
  leaves state untouched).

#### Changed

- `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` (new D-030), `docs/ROADMAP.md`,
  `README.md` — document the read-only load path, its bounds and the
  non-atomic multi-table limitation.

#### Corrected (Phase 5.5 review)

- `state/account_state.py` — `replace_snapshot()` no longer overwrites
  same-account orders: it preserves every order, groups by `account_id` then
  order `id`, keeps insertion order per account, and clears orders absent from
  the new snapshot. Replacement is a validated, synchronous/sequential store
  assignment — **not** a thread-safe atomic reference swap.
- `integrations/supabase/rpc.py` — `read_table()` now enforces the hard row
  bound immediately after each page is appended, before the `Content-Range`
  completion and short-page exit conditions; `_validated_max_rows()` rejects
  `max_rows > READ_ABSOLUTE_MAX_ROWS`.
- `state/snapshot.py` — `instruments`, `accounts` and `orders` are normalised
  to tuples in `__post_init__`, so mutable list inputs cannot mutate the frozen
  snapshot after construction.
- `integrations/supabase/contracts.py` — all three fail request contracts
  (`FailOrderEventRequest`, `FailFinancialEventRequest`,
  `FailLiquidationEventRequest`) validate `retry_delay_seconds` against the
  confirmed SQL range 1–3600 s inclusive (default 30), verified against the live
  Supabase functions (Q-007 retry bound closed).
- `integrations/supabase/contracts.py` — `TABLE_PROJECTIONS` for
  `trading_accounts` aliases the real `id` primary key to the parser's expected
  `account_id` response key (`account_id:id`) and orders by `id.asc` (verified
  against the live schema).
- Financial precision confirmed against the live database: the account snapshot
  columns are `numeric(24,8)`, matching the engine's single 8-decimal rounding
  policy.


### Phase 5.4A — Typed V2 order-event parsing & order-execution calculations

Implements the typed parser that turns one claimed order-event row (from
`claim_order_events_v2`) into an immutable, validated order event model, plus the
pure, deterministic financial side of execution (fill prices, trigger
conditions, margin/commission, rounding and account-snapshot transfers). Pure,
stateless code only — no workers, queue polling/lifecycle, recovery, liquidation,
application composition, Cloudflare, or Supabase schema/RPC changes; no new
dependencies; no network access in code or tests.

#### Added

- `orders/events.py` — `parse_order_event(record)` / `parse_order_events(records)`
  returning frozen `PlaceOrderEvent` / `CancelOrderEvent` / `CloseOrderEvent`
  models. The operation is decided by `event_type` and the order id only; nothing
  is inferred from `exit_price` / `close_reason` / traded fields. Payloads are
  validated strictly against the confirmed per-type shape:
  - `place_order` — payload mirrors the confirmed `create_order_request_v2`
    arguments (`symbol`, `side`, `order_type`, `size`, nullable `pending_price` /
    `take_profit` / `stop_loss`, `client_request_id`); an `order_id` is rejected
    (`UNEXPECTED_ORDER_ID`);
  - `cancel_order` — payload must be empty `{}` (emptiness-first,
    `INVALID_PAYLOAD_FIELD`); targets an existing `order_id`;
  - `close_order` — payload is either empty `{}` (manual close, `CloseReason.MANUAL`)
    or contains exactly `close_reason` with `take_profit` / `stop_loss`
    (automatic close); `manual`/`liquidation`/null/non-string payload reasons are
    rejected (explicit allow-list, not enum membership — `CloseReason` also
    contains `LIQUIDATION`);
  - malformed identity fields (the row `id`, `request_id`, `user_id`,
    `order_id`) raise `OrderEventError` with a stable `OrderEventReason` code.
- `orders/events.py` — `execution_request_id(order_id)`: a deterministic UUIDv5
  over the order id under the fixed documented namespace
  `EXECUTION_REQUEST_NAMESPACE`, so a retry of the same logical execution reuses
  the same durable id (never a fresh random UUID).
- `financial/execution.py` — the order-execution calculation module:
  - single rounding policy: 8 decimal places, half-up (`ROUNDING_PRECISION` /
    `ROUNDING_MODE`), matching PostgreSQL `numeric` round semantics;
    `quantize` is the shared rounding function, applied uniformly to balance,
    equity, floating PnL, free/used/pending margin and margin level;
  - `commission_for` = `(size / step_size) × 0.40`; `margin_for` =
    `(size × contract_size × price) / leverage` (leverage from the account,
    never hardcoded);
  - four pending trigger conditions (`PendingTriggerKind` buy/sell ×
    limit/stop) with inclusive boundaries against the relevant Bid/Ask side
    (buy limit/stop against ask, sell limit/stop against bid)
    (`pending_trigger_kind`, `PendingTrigger.is_triggered`);
  - `execution_price`: pending orders fill at the mid (cross) after a triggered
    condition — `PendingOrderNotTriggeredError` otherwise; market orders use the
    confirmed Bid/Ask mapping (open buy → ask, open sell → bid, close buy → bid,
    close sell → ask, mirroring D-028);
  - `compute_equity` (balance + floating PnL), `compute_margin_level`
    (`(equity / used_margin) × 100`, `None` when no margin in use);
  - `apply_pending_fill` (reserved margin moves pending → used, commission
    deducted from balance) and `apply_pending_reject` (reserved margin released
    back into free margin), with `SnapshotCalculationError` for impossible
    transfers. Canonical snapshot invariant `free_margin = equity - used_margin -
    pending_margin` preserved.
- Public exports in `orders/__init__.py` and `financial/__init__.py`.
- Tests: `tests/unit/test_order_events.py` (valid place/cancel/close parses,
  malformed identity fields, unsupported event types, per-type payload strictness,
  UUIDv5 determinism/namespace) and `tests/unit/test_financial_execution.py`
  (rounding policy, commission/margin formulas, four trigger kinds with inclusive
  boundary parametrization, market open/close Bid/Ask mapping, mid-price pending
  fills, equity/margin-level formulas, fill/reject snapshot margin transfers and
  error cases).

#### Changed

- `docs/ARCHITECTURE.md` — order-processing and financial sections document the
  typed event parser (with the assumed claim-row keys pinned in D-029) and the
  execution-calculation module.
- `docs/DECISIONS.md` — new decision D-029 (typed order-event parsing and
  execution calculations); Q-009 updated (close-reason discrimination now
  provided explicitly by the event payload, still never inferred from order
  fields).
- `docs/ROADMAP.md` — Phase 5.4A marked **Done**; remaining Phase 5 items stay
  planned.
- `README.md` — status block and engineering rules updated.

#### Notes

- The live `claim_order_events_v2` returns `SETOF order_events`, whose primary
  key is `id` — parsed and mapped to the internal `event_id`. The remaining
  assumed row keys (`request_id`, `user_id`, `event_type`, `order_id`,
  `payload`) are documented assumptions pinned in D-029; the per-row column set
  of the claim RPC is still an open question (Q-007). Unknown
  top-level row columns are preserved by the claim parser and ignored here.
- `financial/execution.py` intentionally mirrors the Bid/Ask mapping from
  `orders/validation.py` (D-028): `financial/` cannot import `orders/`
  (D-008), and both implementations are covered by tests.

### Phase 5.3 — Structural order validation

Implements the dedicated, synchronous, stateless order validator
(`orders/validation.py`) for Phase 5.3: it validates an incoming `Order`
against a resolved `Instrument` and the current `MarketState` before any
execution decision. Pure validator only — no execution, fills, margin/risk
checks, Supabase reader/RPC, event queue or lifecycle wiring. No dependencies
added; no network access in code or tests.

#### Added

- `orders/validation.py` — `validate_order(order, *, instrument, quote_state,
  now=None)`, `OrderValidationError` (a `ValueError` with a stable
  `OrderValidationReason`), `OrderValidationReason`, `QuoteSide`,
  `execution_quote_side`, `is_step_multiple`.
- Validation rules:
  - instrument existence (unknown vs. disabled) and order/instrument symbol
    consistency;
  - size: positive, within `min_size`/`max_size`, exact `Decimal` step-size
    alignment (`size % step_size == 0`);
  - SL/TP directional relationships when entry price is present (buy: SL
    below entry, TP above entry; sell: TP below entry, SL above entry); no
    invented minimum distances;
  - market-order quote prerequisites via existing `MarketState` semantics:
    unsupported symbol, missing quote and stale quote as distinct reasons;
  - confirmed Bid/Ask execution-side mapping captured as the pure helper
    `execution_quote_side(position_side, *, closing)`, which requires callers
    to explicitly supply the `closing` boolean; `validate_order` never infers
    open/close intent, so it performs no side mapping. The `MarketQuote` domain
    model itself guarantees both sides (mandatory, finite, positive Decimals),
    so the validator does not duplicate side-level checks.
- `tests/unit/test_order_validation.py` — 65 unit tests covering valid/invalid
  cases, Decimal precision edge cases, min/max/step boundaries, timezone
  handling, freshness boundary inclusivity, confirmed side mapping, no
  open/close intent inference from persisted fields, no-input-mutation, and the
  intentionally unenforced price-field rules (documented, not invented).

#### Changed

- `orders/__init__.py` — exports the public validator API.
- `docs/ARCHITECTURE.md` — order-processing section documents the validator and
  its confirmed/unconfirmed rule boundary.
- `docs/DECISIONS.md` — new decision D-028 (structural order validation); Q-009
  updated (step alignment and SL/TP direction confirmed, per-type price fields
  and open/close discrimination still open).
- `docs/ROADMAP.md` — Phase 5.3 marked **Done**; remaining Phase 5 items stay
  planned.

#### Notes

- The caller supplies the resolved `Instrument` (or `None` as the explicit
  missing-instrument result) and the `MarketState`; the validator performs no
  I/O, mutates nothing, and delegates quote freshness to the existing
  `MarketState` semantics.
- Unconfirmed rules are intentionally not invented: per-type
  required/forbidden price fields (e.g. `pending_price` for limit/stop) are not
  enforced, and authoritative open/close discrimination of persisted close
  orders is deferred until the order-event contract explicitly provides it — the
  validator does not infer it from `close_reason`/`exit_price`/`closed_at`.
- No excluded scope was touched: no Supabase schema/RPC, Cloudflare, Flutter or
  runtime integration changes.

### Phase 5.2 — Account state foundation

Implements the synchronous, in-memory `AccountState` component: a multi-account
store of account records (immutable `Account` / `AccountSnapshot`) and orders,
following the existing `MarketState` conventions and the confirmed domain
models. State container only — no financial processing, order execution,
Supabase reader, event queue or lifecycle wiring. No dependencies added; no
network access in code or tests.

#### Added

- `state/account_state.py` — `AccountState` with a minimal public API
  (`account_ids`, `accounts`, `account`, `snapshot`, `orders`, `order`,
  `upsert_account`, `upsert_order`, `remove_order`, `replace_account_state`).
  Internal private dictionaries; read views return tuples or immutable domain
  objects; deterministic insertion order.
- `tests/unit/test_account_state.py` — 29 unit tests covering empty state,
  account add/retrieve/replace, single and multiple orders, multiple accounts,
  last-call-wins upsert, cross-account order-id rejection, unknown-account
  rejection, idempotent removal (never another account's order), atomic
  authoritative replacement (invalid item, duplicate ids, foreign-account
  ids), verbatim status storage without transitions/pruning, tuple/detached
  views, invalid runtime types, and no version-monotonicity enforcement. All
  fixtures are deterministic (fixed UUIDs, no clocks, no network).
- `app/composition.py` — `build_account_state()` builds the single in-memory
  account state. It is intentionally not wired into the `Application` (it is
  a non-lifecycle container with no consumers yet), so lifecycle/health
  behaviour is unchanged.

#### Changed

- `docs/ARCHITECTURE.md` — the `state/` section now documents `AccountState`
  (ownership, last-call-wins, atomic replacement, read-only views, D-027);
  the repository-state intro includes account state.
- `docs/DECISIONS.md` — new decision D-027 (in-memory account state: cache of
  Supabase truth, `account_id` ownership only, last-call-wins upsert, no
  version monotonicity assumed, statuses stored verbatim, atomic replacement,
  no internal-collection exposure, no account-read RPC implemented).
- `docs/ROADMAP.md` — Phase 5.2 marked **Done**; later Phase 5 items remain
  planned.

#### Notes

- Supabase is the eventual source of truth; `AccountState` is a disposable,
  non-authoritative cache with no Supabase reader/RPC in this phase (D-027).
- Order `version` monotonicity is not assumed and no status transitions or
  pruning are applied: stronger stale-update protection is deferred until the
  data-source update contract is confirmed.
- No excluded scope was touched: no PnL/margin/liquidation calculations, no
  market-price order validation, no execution, no TP/SL processing, no event
  queue, no Supabase schema/RPC changes, no Cloudflare/Flutter changes, no new
  dependencies.

### Phase 5.1 — Supabase schema alignment correction

Aligns the Phase 5.1 domain models with the actual Supabase table definitions
(`public.orders`, `public.instruments`, `trading_accounts`) and their CHECK
constraints. Domain-only change: no SQL, Supabase, Cloudflare Worker, Flutter,
financial, runtime or dependency changes; no network access in code or tests.

#### Changed

- `Order`:
  - `leverage` is now an `int` (`> 0`, booleans rejected) instead of `Decimal`;
  - `version` must be a positive integer (`> 0`, booleans rejected);
  - `size` must be positive (`> 0`); `margin` and `commission` non-negative;
  - added `pnl` (`Decimal`, sign unrestricted);
  - optional prices (`entry_price`, `pending_price`, `exit_price`,
    `take_profit`, `stop_loss`) must be positive finite Decimals when present;
  - `client_request_id` is now nullable (the persisted row allows null; the
    stricter new-order `place_order_v2` requirement stays in the request
    contract);
  - added confirmed persistence/identity fields: `account_id`, `user_id`,
    `execution_request_id`, `version`, `close_reason` (vocabulary
    manual/take_profit/stop_loss/liquidation), `cancel_reason`,
    `reject_reason`, `liquidation_id`, `filled_at`, `closed_at`.
- `Instrument`:
  - added `display_name`, `kind` (crypto/metal/oil/index), `contract_size`
    (positive finite Decimal) and `enabled` (strict boolean);
  - `price_precision` bounded to 0..10 inclusive, booleans rejected.
- `AccountSnapshot`:
  - `used_margin` and `pending_margin` must be non-negative (`>= 0`) finite
    Decimals; `balance`, `equity`, `floating_pnl`, `free_margin` and
    `margin_level` remain sign-unrestricted (the liquidation contract permits
    negative balance/equity/free_margin).
- `Account`:
  - added `user_id` (UUID), `leverage` (`int` `> 0`, booleans rejected),
    `liquidation_status` (active/liquidating/liquidated), `is_active`
    (strict boolean), and nullable `liquidated_at` / `liquidation_id`.
- New enums `CloseReason`, `InstrumentKind`, `LiquidationStatus`.

#### Notes

- Confirmed SQL constraints are enforced in the domain models; engine-level
  business rules that are not confirmed (transitions, quantisation/step
  alignment, additional account snapshot sign/cross-field rules beyond the
  confirmed non-negative `used_margin` / `pending_margin`) remain deferred
  (D-026).
- No `Position` model was added; the design point stays unresolved (Q-008).
- Decisions D-025/D-026 and open questions Q-008/Q-009 updated; tests updated.

### Phase 5.1 — Domain entities (original record; superseded by the schema-alignment correction above)

Implements the pure domain models required by the later account-state, order-
validation, event-processing and financial phases. No Supabase, Cloudflare
Worker, Flutter, financial-processing or runtime integration changes were made;
no dependencies added; no network access in code or tests.

#### Added

- `domain/models.py` immutable, validated entities: `AccountSnapshot` /
  `Account` (UUID identity plus the confirmed `complete_*_event_v2` snapshot
  fields), `Order` (the confirmed `complete_order_event_v2` contract surface —
  `id`, symbol, side, order type, size, status, leverage, margin, commission,
  client_request_id and nullable entry/pending/take-profit/stop-loss prices),
  and `Instrument` (symbol/min_size/max_size/step_size/price_precision; no
  hardcoded catalog, no `contract_size`).
- SQL-evidenced enums `OrderSide` (`buy`/`sell`), `OrderType`
  (`market`/`limit`/`stop`) and `OrderStatus`
  (`open`/`pending`/`rejected`/`cancelled`/`closed`).
- Construction-time validation: `Decimal`-only monetary values (bool/int/float
  rejected), finite Decimals, nullable optionals, enum membership, UUID
  identity, non-empty strings, and instrument size/precision metadata
  invariants.
- Tests: `tests/unit/test_domain_account.py`, `test_domain_order.py`,
  `test_domain_instrument.py` covering valid construction, invalid types,
  boolean-as-numeric, non-finite values, missing required values, nullable
  prices, enum validation, immutability and equality/hash.
- Decisions D-025; open questions Q-008 (position concept) and Q-009 (order
  numeric sign/quantisation constraints); ARCHITECTURE, ROADMAP and README
  updated.

#### Notes

- No `Position` entity: the current architecture does not establish an
  independent position concept, so none is invented (Q-008).
- No domain rejection-code taxonomy was added: nothing beyond the existing
  `DomainValidationError` is justified by confirmed rules yet; order rejection
  reasons belong to the order-validation phase (5.2).
- Order state transitions are not modelled: none are confirmed, so arbitrary
  transitions are not silently allowed.

### Phase 4.5 — Price feed lifecycle & health integration

Wires the market data client into the application composition root, lifecycle
and health monitor. No Supabase, Cloudflare Worker, Flutter, trading, financial
or order logic changed; no dependencies added; no network access in code or
tests.

#### Added

- `PriceFeedClient.is_handshaken` property: true only after a valid worker
  `connected` handshake (strict identity: `service`=`trustmoney-price-hub`,
  `provider`=`BiQuote`), never on socket open; cleared when the connection is
  closed, lost, or replaced.
- `app/price_feed_component.py`: `PriceFeedComponent` — implements
  `LifecycleComponent`, shares exactly one `MarketState` with the client, runs a
  bounded initial readiness wait (`TM_PRICE_STARTUP_TIMEOUT_SECONDS`, default
  15 s) that continues degraded on timeout without raising, and runs a periodic
  evaluator that reports the required `price_feed` health check (five-way
  classification: disconnected / awaiting handshake / missing symbols / stale
  symbols / ready) and automatically reports recovery when all seven symbols
  become fresh. Shutdown cancels and awaits the evaluator before stopping the
  client; safe under repeated stop and partial startup failure.
- Composition root wiring: one `MarketState`, one `PriceFeedClient`, one
  `PriceFeedComponent`; `price_feed` registered as a required check; dependency
  order Supabase client first, then price feed component; inconsistent injected
  monitor/state/component relationships rejected.
- Tests: `tests/unit/test_price_feed_component.py` (classification, startup
  completes-fresh, startup-timeout degraded without raising, DEGRADED→RUNNING
  recovery, fresh-symbol usability while another is stale, evaluator
  cancellation/await during stop, repeated stop, partial-startup cleanup, no
  orphan tasks, no secret/token leakage in reasons); `is_handshaken` tests in
  `test_price_feed_client.py`; updated `test_composition.py` and `test_main.py`
  (short subprocess startup timeout).
- Decisions D-024; ARCHITECTURE, ROADMAP and README updated.

#### Notes

- Health ordering: `PriceFeedComponent.start()` runs while the application is
  still `starting`; a startup timeout therefore records an unhealthy
  `price_feed` check. Transitioning to `running` now immediately reconciles
  already-recorded required checks, so the engine enters `DEGRADED` (not ready)
  directly on startup completion — no evaluator tick is needed to degrade it.
- The `price_feed` check reasons name affected symbols only; they never contain
  feed tokens, secrets, authorization headers or connection details.
- `TM_PRICE_FEED_TOKEN` remains unused; the deployed worker's accepted header
  name is still unverified.

### Phase 4.4 — Price feed WebSocket client

Implements the async WebSocket client for the existing Cloudflare Price Feed
Worker. No Supabase, Worker, Flutter, trading, financial, lifecycle or health
changes were made; no dependencies added; no network access in code or tests.

#### Added

- `marketdata/price_feed_client.py`: `PriceFeedClient` — one background task
  that connects to the configured worker endpoint, decodes `connected`/`tick`
  messages with Decimal-safe JSON (`parse_float=Decimal`), publishes accepted
  `MarketQuote`s into `MarketState`, reconnects with bounded exponential backoff
  and supports clean cancellation (connect/receive/backoff) without orphan
  tasks or sockets.
- Engine-local receive time captured per message and used exclusively for
  freshness (private immutable envelope in `MarketState`; `MarketQuote`
  unchanged). `MarketState.accept()` requires a keyword-only
  `local_received_at` (timezone-aware, normalised to UTC; no fallback to the
  worker's `received_at`).
- Initial `connected` snapshot is never inserted into usable market state (its
  age cannot be proven); live `tick` messages are authoritative.
- `tests/unit/test_price_feed_client.py`: parsing (incl. absent `mid` and
  `timestamp` fallbacks), Decimal preservation, validation rejections, snapshot
  rejection, malformed-message isolation, reconnect/backoff (including the
  handshake-reset and strict worker-identity cases), the stop/start race, and
  cancellation during connect/receive/backoff; `test_market_state.py` extended
  for local-time
  freshness, ordering and the required-argument rule. All against mocked
  WebSockets; no network.
- Decisions D-023 and Q-003 updated; ARCHITECTURE, ROADMAP and README updated.

#### Fixed

- `MarketState.accept()` no longer falls back to the worker's `received_at`:
  `local_received_at` is required (timezone-aware, normalised to UTC), and
  explicit `None`, naive datetimes and non-datetime values are rejected.
- Reconnect backoff resets only after a valid `connected` handshake — `service`
  must equal `trustmoney-price-hub` and `provider` must equal `BiQuote` — not
  merely when the WebSocket opens; a malformed, incomplete or mismatched
  `connected` message does not reset it. WebSocket connection status stays
  distinct from fresh-price readiness.
- `PriceFeedClient.stop()` keeps the loop-task reference until cancellation
  finishes, so a concurrent `start()` during shutdown raises `RuntimeError`
  instead of spawning a second receive loop.

#### Notes

- `TM_PRICE_FEED_TOKEN` is not sent in this phase: the deployed worker's
  accepted header name is unverified. The setting is kept and documented.
- Ordering stays keyed by the worker's `received_at`; a future-dated `received_at`
  can occupy a slot and block older worker timestamps (documented clock-skew
  limitation) but never extends local freshness.
- Health registration/lifecycle wiring of the client remains Phase 4.5.

### Phase 4.3 — MarketState

Implements the in-memory market state. No WebSocket client, lifecycle, health,
Supabase, Cloudflare Worker or trading logic was changed; no dependencies were
added; no network access occurs in code or tests.

#### Added

- `state/market_state.py`: `MarketState` — at most one latest accepted
  `MarketQuote` per supported symbol, ordered by `received_at` (strictly newer
  replaces; older and equal-timestamp quotes are rejected without mutating
  state; per-symbol independence).
- Freshness APIs against an explicit UTC `now`: `is_fresh`, `fresh_quote`,
  `missing_or_stale`, `ready` and `fresh_snapshot`, plus `has_quote`/`latest`
  for inspecting the stored quote regardless of freshness. The staleness
  threshold is `TM_PRICE_STALENESS_SECONDS` (default 5 s; the boundary is
  inclusive); naive or non-datetime `now` values are rejected with
  `DomainValidationError`.
- Overall readiness requires a fresh quote for all seven supported symbols; a
  missing or stale symbol never hides other symbols' fresh quotes, and stale
  quotes are never returned as usable.
- `tests/unit/test_market_state.py`: empty state, first quote, per-symbol
  independence, newer/older/equal-timestamp handling, non-MarketQuote and
  unsupported-symbol rejection, freshness, staleness, missing-symbol status,
  partial-freshness isolation, readiness true/false cases, the exact threshold
  boundary, UTC-aware input validation, and detach snapshot immutability.
- Decision D-023 (ordering and freshness semantics) and documentation updates
  in ARCHITECTURE, ROADMAP and README.

### Phase 4.2 — Market data foundations

Foundations for consuming the existing Cloudflare Price Feed Worker. No
WebSocket client, market state, lifecycle wiring or health changes were made in
this phase; the worker was not modified.

#### Added

- `websockets>=14.0,<18.0` runtime dependency (Python 3.11-compatible asyncio
  WebSocket library; the client itself lands later in Phase 4).
- `domain/models.py:MarketQuote`: frozen, immutable, all-`Decimal` market quote
  value object (`symbol`, `bid`, `ask`, `mid`, `timestamp`, `received_at`,
  `source`) with construction-time validation — floats/bools/ints rejected,
  non-finite and zero/negative prices rejected, `ask >= bid`, symbols limited to
  the worker's seven supported symbols, naive datetimes rejected, timestamps
  normalised to UTC, source non-empty; no rounding or quantisation. New
  `DomainValidationError(ValueError)` for invalid constructions.
- Configuration `TM_PRICE_STALENESS_SECONDS` (default `5.0`; positive finite;
  bool/NaN/infinity/zero/negative rejected) and
  `TM_PRICE_STARTUP_TIMEOUT_SECONDS` (default `15.0`; same validation), applied
  both from the environment and at direct construction. Existing variable
  meaning and validation unchanged.
- Unit tests for the quote model and the new settings (no network access).

### Phase 3 — Supabase event processing RPC contracts

Adds the typed RPC contracts for the three durable event queues (order,
financial, liquidation). No event workers, polling or background processing were
implemented; no Supabase schema, table, index, policy or function was changed,
and no live project was contacted.

#### Added

- `integrations/supabase/contracts.py`: twelve typed engine-context RPC
  contracts — `claim_*_events_v2`, `complete_*_event_v2`, `fail_*_event_v2`,
  `renew_*_event_lease_v2` for order, financial and liquidation events — with
  the exact `p_*` argument names (including the different argument order of
  `complete_financial_event_v2`) and client-side validation of the documented
  SQL bounds (worker id per the engine-id rule, batch size 1–50, lease duration
  10–300 s, and retry delay 1–3600 s (integer, default 30) for all three of
  the financial, order and liquidation fail requests).
- `AccountSnapshot` JSONB model: `balance`, `equity`, `floating_pnl`,
  `used_margin`, `free_margin`, `pending_margin` must be `Decimal` (encoded as
  JSON numbers, never quoted strings), `margin_level` may be `None` (JSON null),
  `float`/`bool` are rejected, and unknown extra fields are preserved.
- `integrations/supabase/responses.py`: typed parsers for claim batches,
  completion objects, fail status strings and renewal booleans; malformed
  successes raise `SupabaseProtocolError` with `possibly_committed=True`.
- `FailStatus` constants (`not_owned`, `pending`, `failed`, `retry_scheduled`)
  documenting the SQL return values, preserved verbatim.
- A public `validate_engine_id()` shared by `Settings` and the worker-id
  validation of the event contracts.
- Tests for the new contracts: exact mappings, order-independent mapping by
  name, UUID serialisation, worker/batch/lease/retry-delay validation bounds,
  claim/completion/fail/renewal parsing, JSONB Decimal/number/null preservation,
  nested JSONB numerics, malformed responses, no-retry behaviour (no
  `p_request_id` on the wire) and health reporting.

#### Changed

- The twelve event-processing registry entries flipped from
  `arguments_documented=False` to confirmed; `complete_pending_order_v2`
  remains registered but undocumented.
- Added `config/settings.py:validate_engine_id()`; `from_env` uses it, keeping
  the existing `TM_ENGINE_ID` error message and rule.
- Decisions D-022 (event-processing contracts are client-validated and never
  wire-retried) and Q-007 (event record columns / completion-result schemas)
  are recorded; the retry-delay bound for all three queues is confirmed as
  1–3600 s (integer, default 30). Q-002 is resolved for the RPC signatures.
  Phase references in the roadmap, architecture and decisions docs
  are renumbered (price feed is now Phase 4).
- `marketdata/client.py`, `state/market_state.py` and `pyproject.toml` phase
  references updated accordingly.

### Phase 2 — final targeted remediation

Closes the three Important findings of the independent final review. No trading,
order, financial or liquidation logic was implemented, no Supabase object was
touched, and no live project was contacted.

#### Fixed

- **An unreadable response body is classified.** `httpx.DecodingError` is a
  `RequestError`, not a `TransportError`, and used to escape the boundary. It is
  now caught, raised as a `SupabaseProtocolError` with `attempts`,
  `possibly_committed=True` and `requires_reconciliation=True`, recorded in
  health, logged and never retried. The health probe classifies it too, without
  claiming a commit (a probe commits nothing).
- **Deeply nested JSON is a codec/protocol failure.** A parser `RecursionError`
  is normalised into `JsonCodecError`, so the RPC client treats it like any other
  malformed 2xx: protocol error, health failure, structured log, no retry. Cyclic
  and extremely deep outbound payloads fail with `JsonCodecError` instead of
  leaking `RecursionError`. No arbitrary depth cap was added; the interpreter's
  limit remains the bound and is documented.
- **Retry safety is bound to the id actually sent.** A request is retried only
  when its declared `request_id` is a non-nil UUID and is exactly the
  `p_request_id` serialised into the body. Nil ids, ids absent from the wire,
  mismatched ids and missing/malformed wire ids are never retried; matching ids
  still retry with byte-identical bodies. `RpcResult.request_id` reports the wire
  id.

#### Added

- Regression tests for a broken compressed response (call and health probe),
  deeply nested response JSON end-to-end, cyclic and deeply nested outbound
  payloads, and the nil/absent/mismatched/malformed wire-id cases.

### Phase 2 — review remediation

Corrects the findings of the read-only Phase 2 review. No trading, order,
financial or liquidation logic was implemented, no Supabase object was touched,
and no live project was contacted.

#### Fixed

- **Response numbers no longer become `float`.** Responses are decoded with
  `parse_float=Decimal` and validated recursively (integers stay `int`, strings
  stay `str`, booleans/null unchanged, `NaN`/`Infinity` rejected), so a PostgREST
  `numeric` cannot lose precision on the way in (D-019).
- **JSONB decimals are JSON numbers.** The two serialisation concepts are now
  explicit: `numeric` arguments are canonical decimal strings, `jsonb` decimals
  are unquoted JSON numbers, through one deterministic hand-written encoder
  (D-020).
- **Structural retry guard.** A request marked retry-safe is retried only when a
  durable request identifier can be extracted; one without an id is never
  retried. The body is serialised once and reused byte-for-byte.
- **Honest ambiguous outcomes.** Every boundary error carries `attempts` and
  `possibly_committed`, plus `requires_reconciliation`; timeouts after a send, a
  5xx and an undecodable 2xx are conservatively marked as possibly committed.
  D-014 now says a failure means commit is unconfirmed, not absent.
- **Protocol failures reach health and the failure log.** An undecodable 2xx
  records the `supabase` health failure, emits the structured RPC failure and is
  never retried.
- **Timeout validation.** Zero, negative, `NaN` and infinite timeouts are
  rejected at construction and per call (`httpx` would treat `0` as no timeout).
- **Bounded error bodies.** Only the first 8 KiB of an error response is parsed
  or reported; if truncation leaves invalid JSON, the leading PostgREST `code`
  and `message` are recovered textually.
- **`Retry-After`.** A valid integer header on a 429 replaces the backoff for that
  attempt (capped at 30 s); absent or invalid values fall back to exponential
  backoff.
- **Smaller cleanups.** The module docstring no longer says the body is rebuilt
  per attempt; the duplicated `RpcRequest.contract` accessor is removed in favour
  of `contract_for`; non-string JSON keys are rejected instead of stringified;
  a failing `aclose()` is logged with its error before re-raising; an injected
  client must report into the application's health monitor; readiness is
  documented as connectivity/authentication, not processing readiness.

#### Added

- `integrations/supabase/json_codec.py` with its own regression tests
  (decoding, normalisation, deterministic encoding, escaping, round trip).
- Tests for outcome metadata, retry exhaustion, the structural retry guard,
  `Retry-After`, oversized error bodies, invalid timeouts, protocol-failure
  health, shape errors and user-context refusal across all seven documented
  request models.
- Decisions D-019 (Decimal decoding), D-020 (two numeric serialisations),
  D-021 (confirmed idempotency and the enqueue payload limitation) and open
  question Q-006 (liquidation payload structure).

### Phase 2 — Supabase integration and RPC contracts

Adds the Supabase boundary only. No trading, order, financial or liquidation
logic was implemented; no Supabase object was created, altered or dropped, and
no live project was contacted.

#### Added

- `integrations/supabase/contracts.py`: central registry of the confirmed RPC
  names with their authentication context and return relation, immutable typed
  request models with the exact `p_*` argument mappings, and precision-safe
  serialisation (`Decimal` as decimal strings, `UUID` as text, `float`
  rejected). Engine event-processing RPCs are registered with
  `arguments_documented=False`, so their unconfirmed signatures cannot be
  guessed at a call site.
- `integrations/supabase/errors.py`: error taxonomy and the single HTTP
  classification point — authentication, authorization, validation/business
  rejection, not found, timeout, network, server, rate limit, protocol and
  user-context boundary failures, each with a fixed retryability.
- `integrations/supabase/rpc.py`: `SupabaseClient`, the one RPC invocation
  boundary. One `httpx.AsyncClient` with the service-role headers, bounded
  timeouts, cancellation passthrough, bounded retries for retry-safe requests
  with a byte-identical body, `RpcResult` with `rows()`/`first_row()`, an
  explicit `check_health()` probe and a `supabase` health check reported after
  every call.
- `app/composition.py`: composition root that builds the health monitor, the
  Supabase client and the `Application`; `__main__` now calls
  `build_application(settings)` and contains no wiring.
- Tests for the contracts (names, contexts, exact argument mappings, `Decimal`
  and `float` handling, immutability, idempotency identifiers), the error
  taxonomy, the client (success, retry, exhausted budget, non-retryable
  rejection, timeout, network failure, malformed success, user-context refusal,
  start/stop, startup failure, health reporting, secret redaction) and the
  composition root.
- `httpx>=0.27,<1.0` as the project's single runtime dependency, and decisions
  D-016 (one async HTTP boundary instead of a Supabase SDK), D-017 (the engine
  never invokes user-context RPCs) and D-018 (classified errors; retries only
  for proven-nothing-applied failures of retry-safe requests).

#### Changed

- `pyproject.toml` declares `httpx`; `tests/unit/test_architecture.py` allows
  adapters to import validated `config` and report into `health`.
- Documentation describes the delivered boundary, its authentication split,
  error table, retry policy, readiness behaviour and everything explicitly
  deferred to later phases.
- Q-002 is narrowed to the unconfirmed engine event-processing signatures (the
  event pipeline remains unimplemented); Q-005 records the nullable optional
  numeric arguments of `create_order_request_v2`.

#### Notes

- The engine starts without contacting Supabase. Readiness requires a real round
  trip, so a process whose credentials are wrong runs but never reports ready.
- No engine in-memory state is updated by the client; an RPC result is the only
  thing returned, consistent with the commit rule (D-014).

### Phase 1 remediation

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
