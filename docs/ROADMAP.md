# Roadmap

Implementation phases for TrustMoney Engine V2. Status values:

- **Done** — implemented, tested and documented.
- **Planned** — agreed scope, not started.
- **Blocked** — cannot start until an open question is answered.

Every phase delivers code, tests and documentation updates together.

## Phase 1 — Project initialization — **Done**

- [x] Package layout with clear component boundaries
- [x] Python 3.11 packaging (`pyproject.toml`, src layout, editable install)
- [x] Immutable, validated settings loaded from environment variables
- [x] `.env.example` without secrets; `.gitignore` excluding `.env`
- [x] Structured logging configuration (human + JSON)
- [x] Health monitor: six lifecycle states, degraded transitions, explicit
      readiness, per-check result with reason and timestamp
- [x] Application lifecycle: component tracking, reverse rollback on partial
      startup, `failed` state, preserved startup exception, idempotent shutdown
- [x] Executable entry point: guaranteed cleanup, structured failure logging,
      stable exit codes, second-signal shutdown escalation
- [x] Configuration validation: environment, log level, engine id pattern,
      endpoint URL schemes/credentials/fragments, secret-safe errors
- [x] pytest, ruff, mypy (strict over `src/` and `tests/`) and a layering test
- [x] Tests for every implemented module, including the entry point, failure
      paths, signal handling and the architecture rules
- [x] Documentation set: README, ARCHITECTURE, ROADMAP, DECISIONS, CHANGELOG,
      DEVELOPMENT

Planned packages (`domain`, `marketdata`, `state`, `orders`, `financial`,
`liquidation`, `events`, `integrations/supabase`) contain documentation only in
Phase 1; their import smoke test is not a behavioural test.

No trading, financial or liquidation logic is part of Phase 1.

## Phase 2 — Supabase integration and RPC contracts — **Done**

- [x] Central RPC contract registry: exact names, authentication context and
      confirmed return relation for every request RPC
- [x] Typed, immutable request models with exact `p_*` argument mappings;
      `Decimal` as decimal strings, `UUID` as canonical text, `float` rejected
- [x] Supabase client lifecycle: one `httpx.AsyncClient`, started by the
      application and closed on shutdown
- [x] Service-role headers built from `Secret` configuration; never logged
- [x] Authentication boundary: user-context RPCs are refused by the engine
- [x] Structured error classification (auth, authorization, validation, not
      found, timeout, network, 5xx, rate limit, protocol, boundary)
- [x] Bounded timeout, cancellation passthrough and retry only for retry-safe
      requests with an unchanged `p_request_id`
- [x] Response decoding preserves decimal precision: JSON numbers become
      `Decimal` (never `float`), integers stay integers, non-standard constants
      are rejected
- [x] Serialisation policy split: `numeric` arguments as decimal strings,
      `jsonb` decimals as JSON numbers, deterministic hand-written encoder
- [x] Structural retry guard: a retry-safe request without an extractable
      durable id is never retried
- [x] Ambiguous-outcome metadata (`attempts`, `possibly_committed`,
      `requires_reconciliation`) and documented reconciliation by request id
- [x] Protocol failures recorded in health and logged as structured failures;
      per-call timeout validation; error bodies bounded to 8 KiB
- [x] `Retry-After` honoured on 429 with a 30 s cap, exponential backoff
      otherwise
- [x] `supabase` readiness check reported into the health monitor; composition
      root wiring in `app/composition.py` enforces the monitor relationship
- [x] Unit tests against mocked transports (no network, no live credentials)
- [x] Documentation of the confirmed RPC contracts, idempotency limits,
      boundaries, serialisation policy and retry policy

### Phase 2 continuation — Event pipeline — **Deferred**

- [ ] Event claiming with `TM_ENGINE_ID` ownership and batch size limits
- [ ] Lease acquisition, extension and expiry handling
- [ ] Acknowledgement, typed failure recording, bounded retry with backoff
- [ ] Expired-lease recovery on start-up and periodically

The RPC contracts that previously blocked these items are now confirmed, modelled
and unit-tested in Phase 3 (claim/complete/renew/fail for order, financial and
liquidation events). Implementing the pipeline itself — workers, leases,
recovery — remains a later phase and is **not** part of Phase 3.

## Phase 3 — Supabase event processing RPC contracts — **Done**

- [x] Twelve typed RPC contracts registered: claim/complete/fail/renew for
      order, financial and liquidation events, with exact `p_*` argument names
      and engine (service-role) context; `complete_pending_order_v2` stays
      registered but undocumented
- [x] Client-side validation of the documented SQL bounds: worker id (engine id
      rule), batch size 1–50, lease duration 10–300 s, retry delay 1–3600 s
      (integer, default 30) for financial, order and liquidation fails —
      verified against the live SQL functions
- [x] `AccountSnapshot` JSONB model: balance/equity/floating_pnl/used_margin/
      free_margin/pending_margin as `Decimal` (JSON numbers, never quoted
      strings), `margin_level` nullable, `float`/`bool` rejected, unknown extra
      fields preserved
- [x] Typed response parsers (`responses.py`) for claim batches, completion
      objects, fail status strings and renewal booleans; malformed successes
      become `SupabaseProtocolError` with `possibly_committed=True`
- [x] No wire retry: these RPCs carry no `p_request_id`, so the Phase 2 retry
      guard never replays them; completion idempotency and lease ownership are
      SQL-side
- [x] Unit tests for mappings, validation bounds, JSONB Decimal/number/null
      preservation, malformed responses, no-retry behaviour and Phase 2
      regression coverage
- [x] Documentation of the contracts and the JSONB numeric rules; worker
      implementation explicitly deferred

## Phase 4 — Price feed and market state — **In progress**

Phase 4.2 (foundations) — **Done**:

- [x] WebSocket runtime dependency (`websockets>=14.0,<18.0`)
- [x] Immutable all-`Decimal` `MarketQuote` domain model (symbol/bid/ask/mid/
      timestamp/received_at/source) with construction-time validation
- [x] Price feed configuration: `TM_PRICE_STALENESS_SECONDS` (default 5 s),
      `TM_PRICE_STARTUP_TIMEOUT_SECONDS` (default 15 s)
- [x] Unit tests and documentation; no network access

Phase 4.3 (market state) — **Done**:

- [x] In-memory `MarketState`: latest accepted quote per supported symbol, keyed
      by `received_at` (newer replaces; older and equal-timestamp rejected)
- [x] Per-symbol freshness against `TM_PRICE_STALENESS_SECONDS` with an explicit,
      deterministic UTC `now`; the threshold boundary is inclusive
- [x] Overall readiness requires a fresh quote for all seven symbols; stored
      latest quotes remain inspectable after going stale but are never returned
      as usable by the fresh-quote APIs
- [x] Unit tests (no network, no sleeps) and documentation (D-023)

Phase 4.4 (price feed client) — **Done**:

- [x] `marketdata/price_feed_client.py`: async WebSocket client for the existing
      Cloudflare Price Feed Worker (connection, decode, publish, reconnect with
      bounded exponential backoff, clean cancellation on shutdown)
- [x] Engine-local receive time captured per message and used exclusively for
      freshness — a required `MarketState.accept()` argument (timezone-aware,
      normalised to UTC; no fallback to the worker's `received_at`, which stays
      source/ordering metadata) (private immutable envelope in `MarketState`;
      `MarketQuote` unchanged)
- [x] Decimal-safe JSON decoding (`parse_float=Decimal`); optional `mid`
      computed as `(bid + ask) / 2`; `timestamp` fallback to `receivedAt`
- [x] Initial `connected` snapshot is never inserted into usable `MarketState`
      (age cannot be proven); live `tick` messages are the authoritative source
- [x] Final review corrections (Phase 4.4): reconnect backoff resets only after
      a valid `connected` handshake with strict worker identity (`service` =
      `trustmoney-price-hub`, `provider` = `BiQuote`), never on socket open;
      malformed/incomplete/mismatched `connected` messages do not reset it;
      WebSocket connection status is not freshness readiness; concurrent
      `start()` during `stop()` cannot spawn a second receive loop
- [x] No authentication header sent (deployed worker header name unverified);
      `TM_PRICE_FEED_TOKEN` unused in this phase
- [x] Unit tests with mocked WebSocket (no network, no sleeps in production
      tests): parsing, Decimal preservation, snapshot rejection, malformed
      messages, reconnect/backoff, cancellation during connect/receive/backoff
      with no orphan tasks or sockets
- [x] Documentation updates (ARCHITECTURE, ROADMAP, DECISIONS, CHANGELOG, README)

Phase 4.5 (price feed lifecycle & health) — **Done**:

- [x] `PriceFeedClient.is_handshaken` property: true only after a valid worker
      `connected` handshake (strict identity: `service`=`trustmoney-price-hub`,
      `provider`=`BiQuote`), never on socket open; cleared when the connection is
      closed, lost, or replaced
- [x] `app/price_feed_component.py`: lifecycle component wrapping the client, one
      shared `MarketState` and the health monitor; bounded startup readiness wait
      (`TM_PRICE_STARTUP_TIMEOUT_SECONDS`) that continues degraded on timeout
      without raising; lightweight periodic evaluator re-evaluating freshness and
      reporting recovery
- [x] Required `price_feed` health check with a five-way classification
      (`disconnected`, `awaiting handshake`, `missing symbols`, `stale symbols`,
      `ready`), naming affected symbols and never leaking tokens/secrets
- [x] Composition root wiring: one `MarketState` shared by client and component,
      one client, one component, registered as required; dependency order
      Supabase client first, then price feed component; inconsistent injected
      monitor/state/component relationships rejected
- [x] Unit tests for the component (classification, startup completes
      fresh/timeout-degraded, DEGRADED→RUNNING recovery, fresh-symbol usability,
      evaluator cancellation, repeated stop, partial-startup cleanup, no orphan
      tasks, no secret leakage), the handshake property, updated composition and
      entry-point tests (short subprocess startup timeout)
- [x] Documentation updates (ARCHITECTURE, ROADMAP, DECISIONS D-024, CHANGELOG,
      README); no Supabase, Worker, Flutter or trading changes

Still open in Phase 4:

- [ ] Verify the deployed worker's accepted header name before any auth header
      is sent; the configured `TM_PRICE_FEED_TOKEN` stays unused until then

## Phase 5 — Account state and order processing — **In progress**

Phase 5.1 (domain entities) — **Done**:

- [x] Immutable, validated domain entities in `domain/models.py` aligned with
      the confirmed Supabase tables (`public.orders`, `public.instruments`,
      `trading_accounts`): `Account` / `AccountSnapshot`, `Order`, `Instrument`
      and the SQL-evidenced enums `OrderSide` / `OrderType` / `OrderStatus` /
      `CloseReason` / `InstrumentKind` / `LiquidationStatus`
- [x] Confirmed SQL CHECK constraints enforced: integer positive leverage,
      positive order version, positive size, non-negative margin/commission,
      unrestricted PnL, positive optional prices, nullable persisted
      client_request_id, instrument kind / contract_size / enabled /
      price_precision 0–10, account state fields, non-negative used_margin /
      pending_margin (other snapshot signs unrestricted)
- [x] Schema-alignment correction (Phase 5.1) applied after receiving the actual
      Supabase table definitions
- [x] No position entity: an independent position concept is not established by
      the current architecture; documented as unresolved (Q-008)
- [x] No new domain error types: `DomainValidationError` remains the single
      domain error; rejection-reason taxonomy deferred to order validation
- [x] Unit tests for every model and validation rule (no network access)
- [x] Documentation updates (ARCHITECTURE, DECISIONS D-025 / D-026 / Q-008 /
      Q-009, CHANGELOG, README)

Phase 5.2 (account state foundation) — **Done**:

- [x] Synchronous in-memory `AccountState` in `state/account_state.py`:
      multiple accounts (immutable `Account` / `AccountSnapshot`) with
      multiple orders per account, using private internal dictionaries (no
      mutable collections exposed; not a frozen dataclass containing mutable
      dicts)
- [x] Ownership checked by `account_id` only: orders require a stored account,
      an order id may exist under at most one account, and no unconfirmed
      `user_id` equality rule is invented (D-027)
- [x] `upsert_order` last-call-wins replacement for the same order id and
      account, preserving the supplied `Order.version`; no monotonic version
      assumption and no stale-update rejection / conflict-resolution algorithm
      (stronger protection deferred until the data-source contract is
      confirmed)
- [x] `OrderStatus` stored verbatim with no invented transitions and no
      automatic pruning; removal is explicit through idempotent `remove_order`
      that never removes another account's order
- [x] `replace_account_state` validates the entire incoming collection before
      changing anything (types, ownership, duplicate order ids, no order id
      owned by another account) and atomically replaces the account record and
      its complete order collection; no version comparison
- [x] Read-only views return tuples or immutable domain objects; unknown
      account ids yield empty tuples or `None`; deterministic insertion order
- [x] No Supabase reader/RPC, no contracts/schema/SQL changes, no speculative
      source ports; `AccountState` depends only on the domain layer
- [x] `build_account_state()` in `app/composition.py` builds the single state;
      it is intentionally not wired into the lifecycle (non-lifecycle
      container, no consumers yet); `MarketState` / price-feed behaviour
      unchanged
- [x] Unit tests (`tests/unit/test_account_state.py`) with deterministic
      fixtures; no network, Supabase, real clocks or random IDs
- [x] Documentation updates (ARCHITECTURE, DECISIONS D-027, CHANGELOG,
      README)

Phase 5.3 (order validation) — **Done**:

- [x] Dedicated, synchronous, stateless structural validator in
      `orders/validation.py` with the public API
      `validate_order(order, *, instrument, quote_state, now=None)` raising
      `OrderValidationError` (a `ValueError` with a stable
      `OrderValidationReason`) on the first violation
- [x] Instrument existence (unknown vs. disabled) and order/instrument symbol
      consistency
- [x] Size rules: positive, within `min_size`/`max_size`, and exact `Decimal`
      step-size alignment (`size % step_size == 0`)
- [x] SL/TP directional relationships (buy: SL below entry, TP above entry;
      sell: TP below entry, SL above entry) with no invented minimum distances
- [x] Market-order quote prerequisites via existing `MarketState` semantics:
      unsupported symbol, missing quote and stale quote as distinct reasons
- [x] Confirmed Bid/Ask execution-side mapping captured as the pure helper
      `execution_quote_side(position_side, *, closing)` (open buy → ask, open
      sell → bid, close buy → bid, close sell → ask); the caller must supply
      the `closing` boolean explicitly — `validate_order` never infers intent
- [x] Unconfirmed rules intentionally not invented: per-type required/forbidden
      price fields (e.g. `pending_price` for limit/stop) and the authoritative
      open/close discrimination of persisted close orders, deferred until the
      order-event contract provides it (Q-009/D-028)
- [x] Unit tests (`tests/unit/test_order_validation.py`, 65 tests): valid and
      invalid cases, Decimal precision edge cases, timezone handling, freshness
      boundary, confirmed side mapping, no open/close intent inference, and
      no-input-mutation
- [x] Documentation updates (ARCHITECTURE, DECISIONS D-028 / Q-009,
      CHANGELOG, README); no Supabase, Cloudflare, Flutter or runtime wiring

Phase 5.4A (typed V2 order-event parsing & execution calculations) — **Done**:

- [x] `orders/events.py`: typed parser `parse_order_event` /
      `parse_order_events` turning one claimed `claim_order_events_v2` row into
      an immutable, validated `PlaceOrderEvent` / `CancelOrderEvent` /
      `CloseOrderEvent`; the operation is decided by `event_type` and the order
      id only (nothing inferred from `exit_price` / `close_reason`)
- [x] Strict per-type payload validation: `place_order` mirrors the confirmed
      `create_order_request_v2` arguments (unknown fields rejected, `order_id`
      rejected, `Decimal`-only JSON numbers, positive finite sizes/prices,
      non-empty strings, enum membership); `cancel_order` payload must be empty
      `{}`; `close_order` payload is empty (manual close) or exactly
      `close_reason` = `take_profit` / `stop_loss` (automatic close; explicit
      allow-list, not enum membership — `manual`/`liquidation`/null/non-string
      rejected)
- [x] Stable `OrderEventError` with `OrderEventReason` codes for malformed
      identity fields and payload violations; `collections.abc` `Mapping` /
      `Sequence` typing
- [x] Deterministic `execution_request_id(order_id)` (UUIDv5 over the order id
      under the fixed documented `EXECUTION_REQUEST_NAMESPACE`) so retries reuse
      the same durable id (D-029)
- [x] `financial/execution.py`: pure, stateless order-execution calculations —
      8-dp half-up rounding (`quantize`, `ROUNDING_PRECISION` /
      `ROUNDING_MODE`), `commission_for` =
      `(size / step_size) × 0.40`, `margin_for` =
      `(size × contract_size × price) / leverage` (leverage from the account),
      four `PendingTriggerKind` conditions with inclusive Bid/Ask boundaries
      (buy limit/stop against ask, sell limit/stop against bid)
      (`pending_trigger_kind`, `PendingTrigger.is_triggered`),
      `execution_price` (pending fills at the mid; market orders use the
      confirmed Bid/Ask mapping), `compute_equity` / `compute_margin_level`,
      `apply_pending_fill` / `apply_pending_reject` with the canonical
      `free_margin = equity - used_margin - pending_margin` invariant
- [x] Public exports in `orders/__init__.py` and `financial/__init__.py`
- [x] Unit tests (`tests/unit/test_order_events.py`,
      `tests/unit/test_financial_execution.py`) with deterministic fixtures; no
      network, Supabase, real clocks or random IDs
- [x] Documentation updates (ARCHITECTURE, DECISIONS D-029 / Q-009,
      CHANGELOG, README); no workers, queue lifecycle, recovery, liquidation,
      application composition, Cloudflare or Supabase schema/RPC changes

Phase 5.4B (complete pending order RPC contract) — **Done**:

- [x] SQL contract confirmed for `complete_pending_order_v2` (ENGINE context,
      returns `jsonb`): exactly four arguments — `p_order_id uuid`,
      `p_execution_request_id uuid`, `p_order_result jsonb`,
      `p_account_snapshot jsonb`; registry entry `COMPLETE_PENDING_ORDER`
      flipped to documented (`arguments_documented=True`)
- [x] `CompletePendingOrderRequest` typed request model (extends `RpcRequest`):
      strict UUID validation for both ids, JSON nonisation via
      `normalize_json_value` for the order result, `AccountSnapshot`
      integration-layer snapshot, Decimals preserved as JSON numbers (never
      float), exact four `p_*` arguments, no `p_request_id`, not generically
      retry-safe (the deterministic `execution_request_id` is the SQL
      idempotency key)
- [x] `CompletePendingOrderResponse` + `parse_complete_pending_order` parser:
      distinguishes the normal (`idempotent: false`; `outcome` `filled`/
      `rejected`, consistent `status`, `reason`, `account_snapshot` object)
      and idempotent (`idempotent: true`; `status`/`entry_price`/`margin`/
      `commission`/`reject_reason`) variants; malformed successes raise
      `SupabaseProtocolError` with `possibly_committed=True`; existing generic
      `parse_completion` unchanged
- [x] Unit tests: all RPCs documented, ENGINE context, exact argument mapping,
      invalid UUIDs/JSON rejected, Decimal preservation in JSON encoding, not
      generically retry-safe; dedicated response tests for both variants and
      malformed shapes
- [x] Documentation updates (DECISIONS Q-002); no SQL/schema changes, no
      pending-order matching, execution orchestration or lifecycle wiring
      (still future work)

Phase 5.5 (read-only Supabase state-loading foundation) — **Done**:

- [x] `ReadableTable` / `TableProjection` / `TABLE_PROJECTIONS` registry for the
       three confirmed tables (explicit select projection + unique, stable
       ordering key); `trading_accounts` aliases its real `id` primary key to
       `account_id` and orders by `id.asc`
- [x] `SupabaseClient.read_table(...)` / `ReadResult`: bounded `Range`-based
       pagination (per-request page cap), completeness via `Content-Range`
       total or short-page detection, a hard absolute row bound, and the
       existing error taxonomy with `possibly_committed=False` (reads never
       commit)
- [x] Strict row→domain parsers (`integrations/supabase/reads.py`) for
       Instrument/Account/Order: `Decimal` never float, UUID canonicalised,
       timestamps normalised to UTC, domain-rejected rows become
       `SupabaseProtocolError` naming the row and cause
- [x] Immutable `StateSnapshot` bundle with internal-consistency validation
       (no duplicate symbols / account ids / order ids; orders reference
       present accounts)
- [x] Instrument registry + atomic `replace_snapshot()` in `AccountState`
- [x] `app/account_state_loader.py` concurrent multi-read orchestration
       (`load_account_state_snapshot` / `load_and_replace`)
- [x] Unit tests via `httpx.MockTransport` only (no schema/RPC changes, no
       network, no float)
- [x] Documentation updates (ARCHITECTURE, DECISIONS D-030, CHANGELOG, README)

Still planned in Phase 5:

- [ ] Account-state reconciliation with Supabase truth (the read-only loading
      foundation is done, Phase 5.5)
- [ ] Execution results handed to financial event processing
- [ ] Order event processing wired into the lifecycle
- [ ] Position model once the architecture establishes one (Q-008)

## Phase 6 — Financial event processing — **Planned**

- [ ] Fee, realised PnL and balance-adjustment calculations with `Decimal`
- [ ] Single explicit rounding/quantisation policy
- [ ] Financial RPC port owned by `financial/`, implemented by an adapter and
      wired in `app/`
- [ ] Commit rule from D-014: no optimistic RAM mutation, RPC success only
- [ ] Idempotent application keyed by durable event identity
- [ ] Reconciliation checks against Supabase truth

## Phase 7 — Liquidation processing — **Planned**

- [ ] Margin and maintenance requirement rules (recorded in `DECISIONS.md` first)
- [ ] Evaluation of all positions of one account on price updates and position
      changes
- [ ] One atomic, account-level `complete_liquidation_event_v2` call per
      liquidation (D-013); never a fan-out into close-order events
- [ ] RPC success as the only confirmation; failures stay retry-eligible
- [ ] Audit-grade logging for every liquidation decision

## Phase 8 — Operational hardening — **Planned**

- [ ] Metrics and diagnostics endpoints/lines for claims, retries, staleness
- [ ] Graceful shutdown draining in-flight leases
- [ ] Load and failure-injection tests for the event pipeline
- [ ] Operational runbook in `docs/`

## Not planned

- Rebuilding or redeploying the Cloudflare Price Feed Worker.
- New Supabase tables, RPCs or migrations.
- An HTTP API between Flutter and the engine.
- Docker/deployment configuration, until a concrete need exists.
