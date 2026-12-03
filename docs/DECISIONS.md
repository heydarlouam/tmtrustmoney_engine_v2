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
in its module docstring. Phase 2 added `httpx` for the Supabase boundary; see
D-016. The price feed client adds its own dependency in Phase 4.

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
A failed or ambiguous RPC call means the liquidation has **not been confirmed**,
not that it definitely did not happen: commit is confirmed only by RPC success,
and an ambiguous outcome is reconciled by the durable request id (D-014, D-021).
Margin thresholds, partial-vs-full policy and ordering stay open (Q-004); the
execution mechanism does not.
## D-014 — An RPC success is the only financial commit point

**Decision:** Supabase is the authoritative financial state. A financial
operation is successful only after the relevant atomic RPC succeeds:

- engine RAM is never mutated optimistically before that point;
- an RPC failure means **commit has not been confirmed**, not that the operation
  definitely did not happen. A timeout, a 5xx or an undecodable 2xx may occur
  after the database committed; such an outcome is reconciled by the durable
  request id rather than assumed failed;
- a failed or ambiguous operation is not treated as applied and is not replayed
  with a freshly generated id;
- durable event identity is passed into the RPC so replaying the same event
  cannot apply its effect twice.

**Why:** the engine is restartable and disposable by design (D-005). Any
in-memory mutation ahead of the database creates a second, conflicting authority
and makes "did this commit?" unanswerable after a crash or timeout.

**Constraint:** processors apply effects through their port in one atomic call,
read back authoritative values when they need them, and never treat a failed or
timed-out call as success. Idempotency is keyed by the durable event identity,
not by in-memory bookkeeping. Every boundary error reports `attempts` and
`possibly_committed`; when `requires_reconciliation` is true, the processor
resolves the outcome by that id instead of inventing a new one.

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

## D-016 — One async HTTP boundary (`httpx`), not a Supabase SDK

**Decision:** the Supabase integration is built directly on `httpx`
(`httpx>=0.27,<1.0`), the single runtime dependency added in Phase 2, behind
`integrations/supabase/`. The Supabase Python SDK is not used.

**Why:** the engine needs exactly one thing from Supabase — an authenticated
`POST /rest/v1/rpc/{name}` with deterministic JSON and a bounded timeout. The SDK
adds its own sync clients, auth/session management and transitive dependencies
for behaviour this process must control itself (retry classification, timeout,
shutdown, credential handling). Direct `httpx` also keeps `Decimal` serialisation
and error translation in one place instead of wrapping someone else's
abstraction. `httpx` is async-native, so the client fits the existing asyncio
lifecycle and closes cleanly on shutdown.

**Constraint:** no business module imports `httpx`. Only
`integrations/supabase/rpc.py` knows a concrete client, and every RPC name, URL
and argument mapping lives in `integrations/supabase/contracts.py`. If a later
phase needs a second transport (the price feed WebSocket), it declares its own
dependency and its own adapter; the Supabase boundary is not generalised into a
"provider" abstraction.

## D-017 — The engine never invokes user-context RPCs

**Decision:** the RPC contracts are split by authentication context.
`RpcAuthContext.USER` covers the request RPCs Supabase authorises from an
authenticated user's JWT (`create_order_request_v2`,
`create_cancel_order_request_v2`, `create_close_order_request_v2`,
`create_withdrawal_request_v2`, `create_admin_transaction_decision_v2`,
`create_admin_balance_adjustment_v2`, `create_deposit_request_v2`). The engine
holds no user token and `SupabaseClient` rejects these requests with
`SupabaseBoundaryError` before any HTTP call is made. `RpcAuthContext.ENGINE`
covers the service-role operations the engine does perform: automatic TP/SL event
creation, liquidation enqueue, and event claiming/leases/completion/failure.

**Why:** `service_role` bypasses row-level security. Using it to stand in for a
user would let the engine act as any account and would silently turn a user
operation into an unaudited one. The user-facing RPCs are called by Flutter
directly; the engine's job starts at the durable event those calls enqueue.

**Constraint:** do not add a "deputy user" mode, do not accept a client-supplied
user id to impersonate, and do not assume admin rights: admin authorisation is
enforced inside `create_admin_transaction_decision_v2` by an active profile with
role `admin`. The service key is server-side only and never appears in Flutter
code, logs, exceptions or request payloads.

## D-018 — Errors are classified once; only proven-nothing-applied failures retry

**Decision:** every failure crossing the Supabase boundary becomes a
`SupabaseError` subclass with a fixed `retryable` classification (see
`ARCHITECTURE.md`): authentication (401), authorization (403), validation or
business rejection (400/409/422), not found (404) and the user-context boundary
are non-retryable; timeout, network, 5xx and 429 are retryable. A malformed
successful response is a non-retryable `SupabaseProtocolError`.

Retries are bounded (three attempts, exponential backoff) and additionally
require **all** of: a transient classification, `retry_safe` on the request, and
a durable identifier that is proven to be on the wire — the request's declared
`request_id` must be a non-nil UUID and exactly the value serialised as
`p_request_id`. The condition is structural and bound to the serialised
arguments, so a request that forgets to carry an id, declares a different one,
or sends a missing or malformed one is never retried, even if it claims to be
retry-safe (D-021). The request body is serialised once and reused, so the
request id and every other argument are byte-identical on every attempt.
A 429 may carry a validated `Retry-After` (integer seconds, capped at 30); it
replaces the backoff for that attempt, and normal backoff applies when the
header is absent, invalid or in HTTP-date form. A response that arrived but
could not be interpreted is never retried: that includes a body that cannot be
decompressed or decoded, which is an ambiguous `SupabaseProtocolError` and is
reported to health and the failure log like any other classified failure.

**Why:** a retry is only safe when it cannot apply an effect twice. Timeouts and
5xx before commit are ambiguous in the same way, but they are the only failures
where a retry with the same request id is the established recovery path; a
parsed-but-invalid success is not, so it must be reconciled instead. Classifying
once keeps processors free of HTTP knowledge and stops each of them from
inventing its own retry rules.

**Constraint:** processors decide *what* an error means for the event; the client
decides *whether* it may be attempted again. No processor may bypass the client
to retry on its own, and no code may generate a fresh request id for a retry of
the same logical operation. A failed call has no confirmed effect (D-014); an
ambiguous one must be reconciled by request id, and only diagnostics (HTTP
status, PostgREST code, truncated message) are reported — never the request
arguments or credentials.

## D-019 — JSON numbers decode as `Decimal`, never `float`

**Decision:** RPC responses are decoded with `json.loads(...,
parse_float=Decimal)` and the result is validated against the engine's JSON
value types (`None`, `bool`, `int`, `Decimal`, `str`, list, string-keyed object).
Integers stay `int`, strings stay `str`, booleans and null are unchanged, nested
values are validated recursively, and the non-standard constants `NaN`,
`Infinity` and `-Infinity` are rejected. A `cast()` is never the only defence.

**Why:** PostgREST returns PostgreSQL `numeric` columns as JSON numbers; the
stdlib default would turn every price, size and amount into a Python `float`,
breaking D-004 before any calculation and losing precision irrecoverably.

**Constraint:** `integrations/supabase/json_codec.py` is the only decoder; no
module calls `httpx.Response.json()`. A decoded `float` is a defect, not a value
to coerce. Non-streaming result decoding is accepted for now; streaming is
deferred until a caller needs it. Every codec failure is a `JsonCodecError`:
a document or outbound payload too deeply nested for the interpreter (where
Python raises `RecursionError`) and a cyclic outbound payload are normalised
into it, so the RPC boundary never receives a raw interpreter exception. No
arbitrary depth limit is imposed; the interpreter's limit is the bound.

## D-020 — Numeric arguments are decimal strings; JSONB decimals are JSON numbers

**Decision:** two numeric serialisations, one encoder:

- a PostgreSQL `numeric` RPC argument (`p_amount`, `p_size`, `p_delta`, prices)
  is a canonical decimal **string** (`decimal_text`: no exponent, trailing zeros
  kept);
- a `Decimal` inside a `jsonb` payload (`p_payload`) stays a `Decimal` and is
  encoded as a JSON **number**, never as a quoted string.

**Why:** PostgREST casts a JSON string to the declared parameter type, so text
is correct and precision-safe for `numeric`. `jsonb` has no such cast: a quoted
number would be stored as a string and change the stored type for every
consumer. Both forms avoid `float`, so neither passes through binary floating
point.

**Constraint:** payloads are normalised (Decimal kept, `float` rejected at every
depth, object keys must be strings, unsupported types rejected) and the encoder
is hand-written and deterministic — `json.dumps` alone cannot emit a `Decimal`
as a number without going through `float`. Adding a JSONB field never relaxes
this: the value's JSON type is part of its meaning.

## D-021 — Confirmed idempotency of the engine mutations, and its limit

**Decision:** both implemented engine mutations look up an existing event by
`request_id`: `create_engine_close_order_event_v2` checks for an existing event
and validates the order id and close reason; `enqueue_liquidation_v2` checks for
an existing event and validates the account id before returning it. A retry with
the same `p_request_id` therefore returns the existing event instead of creating
a second one, which is what makes the bounded retry in D-018 safe.

**Limit:** `enqueue_liquidation_v2` does **not** compare the stored event's
payload with the incoming payload. Reusing a request id with a *different*
payload returns the stored event and silently ignores the difference. The
database therefore provides identity idempotency, **not** payload-equivalence
validation. The client prevents this by serialising the request once and reusing
the same bytes, but that is a client guarantee, not a database one.

**Constraint:** a retry must reuse the same request object and id; never build a
second `EnqueueLiquidation` for the same operation with a new payload. Only the
`enqueue_liquidation_v2` signature is confirmed — the structure of `p_payload`
itself is not (Q-006), so no schema may be assumed from it.

## D-022 — Event-processing RPC contracts are client-validated and never wire-retried

**Decision:** the 12 event-processing RPC contracts
(claim/complete/renew/fail for order, financial and liquidation events) are
modelled as typed request objects whose `arguments()` methods are the exact
`p_*` mappings. The client validates the documented SQL bounds before sending:
worker id (the same rule as `TM_ENGINE_ID`), batch size 1–50, lease duration
10–300 s, and a retry delay of 1–3600 s (integer, default 30) for each of the
financial, order and liquidation fail requests, verified against the live
Supabase functions. `p_account_snapshot` is an
`AccountSnapshot` whose monetary fields must be `Decimal` (JSON numbers, never
quoted strings — complementing D-020), `margin_level` may be `None` (JSON null),
and `float`/`bool` are rejected; unknown JSONB fields are preserved.

These requests carry **no** `p_request_id`, so the D-018 retry guard never
retries them: their safety is SQL-side (claim ownership, atomic completion
idempotency, lease renewals), never client replay. A malformed success is still
a non-retryable `SupabaseProtocolError` with `possibly_committed=True`, decoded
by the typed parsers in `integrations/supabase/responses.py`.

**Why:** the SQL functions are the atomic persistence boundary and the source of
truth for the queue semantics; the engine must not duplicate their calculations.
Because no durable wire id exists for these calls, the client's structural retry
guard correctly and automatically disables replay, which is exactly the D-014
behaviour for mutations whose outcome could otherwise be applied twice.

**Constraint:** do not add `p_request_id` or `retry_safe` to these contracts
without a confirmed SQL idempotency key. Do not invent event payload schemas
beyond the confirmed fields; the returned record columns and completion-result
schemas stay open (Q-007).

## D-023 — MarketState ordering and freshness semantics

**Decision:** the in-memory `MarketState` (Phase 4.3) keeps at most one latest
accepted `MarketQuote` per supported symbol. `received_at` is the acceptance
ordering key: a quote is stored only when it is the first for its symbol, or
when its `received_at` is strictly newer than the stored quote. Older and
equal-timestamp quotes are rejected without changing state, so an already
accepted quote is never overwritten by an ambiguous ordering. A quote for one
symbol never affects another symbol.

Freshness is evaluated against a caller-supplied UTC `now`: a quote is fresh
when `now - local_received_at <= TM_PRICE_STALENESS_SECONDS` (default 5 s),
with the boundary inclusive. `local_received_at` is the mandatory Engine-local
receive time captured the moment the message arrives (Phase 4.4), stored in a
private immutable quote envelope inside `MarketState`; no new timestamp fields
were added to `MarketQuote`. The worker's `received_at` is never the freshness
clock: it remains the acceptance ordering key and source metadata, so
cross-machine clock skew and future-dated worker timestamps cannot make a quote
appear fresh. Every caller must supply `local_received_at` (timezone-aware,
normalised to UTC); there is no fallback to the worker's `received_at`. The exchange `timestamp` stays opaque and
informational, with the client's documented fallback to `receivedAt` when
absent. Stored quotes are not deleted when they become stale: the latest quote
stays available for inspection, but only `fresh_quote`, `fresh_snapshot`,
`is_fresh` and `ready` promise usable data, and none of them returns a stale
quote. Overall market-data readiness requires a fresh quote for all seven
symbols, and it can only be earned by live `tick` messages — the initial
`connected` snapshot is never inserted into usable state because its age cannot
be proven.

**Why:** later trading and financial processing must never execute on a stale
or ambiguously ordered quote; an explicit `now` argument keeps the behaviour
deterministic and unit-testable without real time. Keeping the stale quote lets
operations inspect why a symbol is not ready while the executable view never
serves stale data. Measuring freshness from Engine-local receive time removes
the dominant cross-machine clock-skew hazard of using the worker's clock.

**Constraint:** do not equate "connected to the worker" with readiness; do not
drop stored quotes merely because they are stale; do not add a second staleness
configuration; do not use the worker `timestamp` or `received_at` as the
freshness clock — `MarketState.accept()` requires an explicit Engine-local
receive time and has no fallback; do not insert snapshot prices into usable
state until a freshness source independent of the worker's clock exists; do not
derive trading decisions from a connected socket alone — live ticks are the only
authoritative price source. The price-feed client resets its reconnect backoff
only after a valid `connected` handshake — `service` must equal
`trustmoney-price-hub` and `provider` must equal `BiQuote` — never merely on
socket open.

## D-024 — Price feed lifecycle and health architecture

**Decision:** the price feed (Phase 4.5) is wired as one app-layer component,
`PriceFeedComponent`, built in the composition root together with exactly one
`MarketState` shared with exactly one `PriceFeedClient`. It implements the
existing `LifecycleComponent` protocol and reports a single required health check,
`price_feed`, through the existing `HealthMonitor`; no parallel health system is
introduced.

Startup performs a bounded initial readiness wait using
`TM_PRICE_STARTUP_TIMEOUT_SECONDS` (default 15 s). If all seven symbols are not
fresh by the timeout, startup continues in a degraded/not-ready state and never
raises solely because prices are unavailable; a lightweight periodic evaluator
keeps the check fresh and automatically reports recovery (back to `running`)
once all seven symbols become fresh. Entering `running` immediately reconciles
already-recorded required checks, so an unhealthy check recorded during the
startup wait degrades the engine right away instead of leaving a transient
`running` window.

The `price_feed` check is classified in this fixed order, and an open WebSocket
alone is never readiness:

1. `disconnected` — no open WebSocket;
2. `awaiting handshake` — connected but no valid worker `connected` handshake;
3. `missing symbols` — supported symbols without any stored quote, named;
4. `stale symbols` — stored quotes older than
   `TM_PRICE_STALENESS_SECONDS`, named;
5. `ready` — all seven supported symbols have a fresh quote.

`PriceFeedClient.is_handshaken` reflects successful worker handshake state: it
becomes true only after a valid `connected` handshake (`service` =
`trustmoney-price-hub`, `provider` = `BiQuote`) and false when the connection is
closed, lost, or replaced.

**Why:** the engine must never treat an open socket as usable data, and a single
aggregate required check keeps health simple while the reason string distinguishes
the failure mode. Continuing degraded (rather than failing startup) lets the
engine boot and recover once prices arrive, matching the monitor's existing
DEGRADED→RUNNING contract.

**Constraint:** `price_feed` is a required check, so the engine is not ready
until all seven symbols are fresh; fresh individual symbols remain usable even
when another symbol is missing or stale. Diagnostic reasons name symbols and must
never include feed tokens, secrets, authorization headers or sensitive
connection details. Do not spin up a second health/readiness system, and do not
report readiness from connection status alone.

## D-025 — Phase 5.1 domain entities: confirmed surface, no speculation

**Decision:** Phase 5.1 introduces exactly the pure domain entities whose field
sets, vocabularies and CHECK constraints are established by the actual Supabase
table definitions (`public.orders`, `public.instruments`, `trading_accounts`),
and no more:

- `AccountSnapshot` / `Account` — `AccountSnapshot` mirrors the confirmed
  `p_account_snapshot` JSONB shape (`balance`, `equity`, `floating_pnl`,
  `used_margin`, `free_margin`, `pending_margin` as `Decimal`, `margin_level`
  nullable) and enforces the confirmed CHECK constraints: `used_margin >= 0`
  and `pending_margin >= 0`. `balance`, `equity`, `floating_pnl`,
  `free_margin` and `margin_level` remain sign-unrestricted because the
  liquidation contract permits negative balance/equity/free_margin. `Account`
  adds the confirmed `trading_accounts` state fields (UUID `user_id`, integer
  `leverage` (CHECK `leverage > 0`, booleans rejected), `liquidation_status`
  active/liquidating/liquidated, `is_active`, nullable `liquidated_at` /
  `liquidation_id`). No other cross-field financial constraints are added: the
  SQL contracts do not confirm them.
- `Order` mirrors the confirmed `public.orders` table and enforces its CHECK
  constraints: `size > 0`, `leverage > 0` (integer, booleans rejected),
  `version > 0` (integer, booleans rejected), `margin >= 0`,
  `commission >= 0`, positive finite optional prices, and an unrestricted-sign
  `pnl`. `client_request_id` is nullable (persisted); the
  stricter new-order `place_order_v2` requirement lives in the integration-layer
  request contract. Additional persisted/identity fields (`account_id`,
  `user_id`, `execution_request_id`, `version`, `close_reason`,
  `cancel_reason`, `reject_reason`, `liquidation_id`, `filled_at`, `closed_at`,
  `exit_price`) are carried so persisted rows can be restored and managed.
- `Instrument` mirrors the confirmed `public.instruments` table: `symbol`,
  `display_name`, `kind` (crypto/metal/oil/index), `min_size`/`max_size`/
  `step_size`/`contract_size` (positive finite Decimals), `price_precision`
  (integer 0..10) and `enabled` (strict boolean). The symbol is validated as a
  non-empty string only; the seven-symbol catalog is not hardcoded.
- Enums `OrderSide`, `OrderType`, `OrderStatus`, `CloseReason`, `InstrumentKind`,
  `LiquidationStatus` are restricted to the SQL-evidenced values. No
  state-transition machine is implemented because no transitions are confirmed.
- No `Position` entity: an independent position concept is not established by
  the current architecture, so none is invented (Q-008).
- No new error/rejection taxonomy: `DomainValidationError` remains the single
  domain error; a rejection-reason taxonomy belongs to order validation.

**Why:** the repository's source of truth for Phase 5.1 is now the confirmed SQL
schema, not inferred shapes. Anything not confirmable is recorded as an open
question (Q-009) instead of a guess.

**Constraint:** later phases must extend these models only from confirmed SQL
contracts. In particular, account state (Phase 5.2+) must not assume sign
constraints on the snapshot fields beyond the confirmed non-negative
`used_margin` / `pending_margin`, and order validation must not assume
transitions that are not confirmed.

## D-026 — Confirmed SQL constraints vs Engine-level business rules

**Decision:** the domain models enforce exactly the constraints confirmed by the
actual Supabase table definitions (CHECK constraints, typings, nullability,
vocabularies). Engine-level business rules that are not confirmed are NOT
enforced in the domain models:

- order lifecycle transitions and cross-field ordering rules (for example
  `pending_price` required for limit/stop orders);
- quantisation/step-alignment of order sizes and prices (only the confirmed
  `min_size <= max_size` and the positive bounds are enforced);
- additional sign/cross-field rules on account snapshot fields beyond the
  confirmed non-negative `used_margin` / `pending_margin` (for example any
  relationship between `equity`, `balance`, `free_margin` and margin usage) —
  no such constraint is confirmed.

**Why:** conflating unconfirmed business rules with confirmed DB contracts would
make the domain layer silently enforce guesses. Keeping the two separate keeps
the models faithful to the source of truth and leaves Phase 5.2 free to define
engine rules.

**Constraint:** any future engine-level rule must be documented as such and
implemented where it belongs (order validation, financial processing), not
smuggled into the validated models.

## D-027 — In-memory account state (Phase 5.2)

**Decision:** `AccountState` (in `state/account_state.py`) is a synchronous,
in-memory cache of trading accounts and their orders. Supabase remains the
eventual source of truth; this state is derived and disposable, is never
authoritative, and must be reconcilable with Supabase.

- Multiple accounts and multiple orders per account are supported. Order
  ownership is checked by `account_id`: an order can only be added when its
  `account_id` references a stored account, and an order id may exist under at
  most one account (adding the same order id under another account is
  rejected). No `user_id` equality rule between account and order is invented:
  that constraint is not confirmed.
- `upsert_order` uses explicit last-call-wins replacement for the same order id
  and account: the incoming immutable `Order` replaces the stored one wholesale.
  Version monotonicity is NOT assumed (`Order.version > 0` is confirmed, but no
  increasing-version contract is), so no stale-update rejection is applied and
  the supplied `version` is preserved. Stronger stale-update protection is
  deferred until the actual data-source update contract is confirmed.
- The supplied `OrderStatus` is stored verbatim; no transition rules are
  invented and rejected/cancelled/closed orders are never pruned automatically —
  removal is always explicit through `remove_order` (which is idempotent and
  never removes an order belonging to a different account).
- `replace_account_state` is atomic: it validates the entire incoming collection
  (`account` type, every item an `Order`, every `order.account_id == account.account_id`,
  no duplicate order ids, no order id owned by a different account) before
  changing anything, and replaces the account record and its complete order
  collection wholesale. No version comparison is applied during replacement.
- Internal collections are never exposed: read APIs return tuples or immutable
  domain objects; unknown account ids yield empty tuples or `None`.
- No account-read RPC or Supabase reader is implemented in Phase 5.2: there is
  no confirmed engine account-read RPC, so `AccountState` depends only on the
  domain layer and is not wired into the lifecycle (it is built by
  `build_account_state()` in `app/composition.py` for future consumers).

**Why:** order and financial processing need in-memory account context to avoid
a round trip to Supabase per decision, but no account-read contract is
confirmed yet. Keeping the state minimal, deterministic and truthful to the
confirmed domain models avoids inventing source contracts, status machines or
version-resolution algorithms.

**Constraint:** the state remains a cache; authoritative account data must come
from a confirmed Supabase contract before any processor treats this state as
truth for decisions that must not replay.

## D-028 — Structural order validation (Phase 5.3)

**Decision:** Phase 5.3 implements a dedicated, synchronous, stateless order
validator in `orders/validation.py` with the public API
`validate_order(order, *, instrument, quote_state, now=None)`. It raises
`OrderValidationError` (a `ValueError` carrying a stable `OrderValidationReason`
code) on the first violation.

The caller supplies the resolved `Instrument`, or `None` as the explicit
missing-instrument result. Market orders also receive the current `MarketState`
and a UTC `now` for freshness. The validator performs no I/O and mutates
nothing. Only confirmed rules are enforced:

- instrument existence (unknown vs. disabled are distinct reasons);
- order/instrument symbol consistency;
- size: positive, within `min_size`/`max_size`, and an exact multiple of
  `step_size` using `Decimal` arithmetic only (`size % step_size == 0`);
- SL/TP directional relationships when a reliable entry price is present:
  buy → SL below entry, TP above entry; sell → TP below entry, SL above entry.
  No minimum-distance rule is applied (none is confirmed);
- market-order quote prerequisites through the existing `MarketState` semantics
  (never duplicated or weakened): unsupported symbol, missing quote and stale
  quote are distinct reasons, and the fresh quote's symbol is checked;
- the confirmed Bid/Ask execution-side mapping (open buy → ask, open sell →
  bid, close buy → bid, close sell → ask) is recorded and tested as the pure
  helper `execution_quote_side(position_side, *, closing)`, which requires the
  caller to explicitly supply the `closing` boolean. `validate_order` never
  invokes it: the validator does not infer open/close intent from persisted
  order fields.

The following are explicitly **not** enforced: per-type required/forbidden
price fields (for example `pending_price` for limit/stop orders — Q-009),
authoritative open/close discrimination of persisted close orders (deferred
until the order-event contract explicitly provides it; the validator does not
infer intent from `close_reason`/`exit_price`/`closed_at`), and all
margin/risk/financial rules (future phases).

**Why:** order validation must reject invalid orders with a stable, machine-readable
reason instead of guessing, but must not invent unconfirmed business rules
(D-026). Keeping the validator pure and delegating quote freshness to
`MarketState` preserves deterministic, testable behaviour.

**Constraint:** the validator must stay pure, deterministic and non-mutating;
freshness logic must remain owned by `MarketState`; quote-side availability is
guaranteed by the `MarketQuote` domain model and must not be duplicated; new
rules are added only from confirmed decisions.

## D-029 — Typed V2 order-event parsing and execution calculations (Phase 5.4A)

**Decision:** Phase 5.4A implements two pure modules:

- `orders/events.py` — the typed parser that turns one claimed order-event row
  (from `claim_order_events_v2`) into an immutable, validated order event model.
  The live `claim_order_events_v2` returns `SETOF order_events`; the table's
  primary key is `id`, pinned here and mapped to the internal `event_id`. The
  remaining assumed claim-row key names are pinned here: `request_id`,
  `user_id`, `event_type`, `order_id` and `payload`. The per-row column set of
  the claim RPC is still an open question (Q-007); unknown top-level columns are
  preserved by the claim parser and ignored. The operation is decided by
  `event_type` and the order id only — nothing is ever inferred from
  `exit_price` / `close_reason` / any other traded field.
- `financial/execution.py` — pure, stateless order-execution calculations:
  execution-price selection, pending trigger conditions, commission/margin,
  the single rounding policy and account-snapshot transfers. Every money, price
  and quantity is `Decimal` (D-004); no I/O, no global state, no randomness.

Confirmed contract points:

- **Per-type payload validation.** `place_order` payloads mirror the confirmed
  `create_order_request_v2` arguments (`symbol`, `side`, `order_type`, `size`,
  nullable `pending_price` / `take_profit` / `stop_loss`, `client_request_id`):
  unknown fields are rejected, an `order_id` is rejected
  (`UNEXPECTED_ORDER_ID`), monetary JSON numbers coerce to `Decimal` (int or
  Decimal only), sizes/prices must be positive and finite, strings must be
  non-empty, and side/order_type must be enum members. `cancel_order` payloads
  must be empty `{}` — validation is emptiness-first, so any non-empty payload is
  `INVALID_PAYLOAD_FIELD`. `close_order` payloads are either empty `{}` (manual
  close, `CloseReason.MANUAL`) or contain exactly `close_reason` with the value
  `take_profit` / `stop_loss` (automatic close). The allow-list is explicit, not
  enum membership, because `CloseReason` also contains `LIQUIDATION` — a payload
  of `manual`, `liquidation`, null or a non-string is rejected. Malformed events
  raise `OrderEventError` with a stable `OrderEventReason` code.
- **Deterministic execution request ids.** `execution_request_id(order_id)` is a
  UUIDv5 over the canonical string form of the order id under the fixed documented
  namespace `EXECUTION_REQUEST_NAMESPACE`. The same order id always yields the
  same execution request id, across retries and across process restarts — never a
  freshly generated random UUID, because a retry of the same logical execution
  must reuse the same durable id.
- **The single rounding policy.** 8 decimal places, half-up
  (`ROUNDING_PRECISION` = `0.00000001`, `ROUNDING_MODE` = `ROUND_HALF_UP`),
  matching PostgreSQL `numeric` round semantics. `quantize` is the shared
  rounding function, applied uniformly to every account-snapshot cell — balance,
  equity, floating PnL, free/used/pending margin, and margin level. An earlier
  draft quantised currency cells to cents (`MONEY_PRECISION` = `0.01`,
  `quantize_money`); that split policy was superseded so all snapshot cells share
  the same 8-dp precision. The live database confirms the account financial
  snapshot columns are `numeric(24,8)`.
- **Commission and margin formulas.** `commission_for` = `(size / step_size) ×
  0.40`; `margin_for` = `(size × contract_size × price) / leverage`, with
  `leverage` taken from the account (never hardcoded). Both results are quantised
  to 8 dp.
- **Pending triggers and fills.** The four trigger combinations (`PendingTriggerKind`
  buy/sell × limit/stop) are evaluated against the relevant Bid/Ask side with
  **inclusive** boundaries — buy limit when `ask <= pending_price`, sell limit
  when `bid >= pending_price`, buy stop when `ask >= pending_price`, sell stop
  when `bid <= pending_price`. The mid is never used to evaluate a trigger; a
  mid crossing alone cannot trigger an order when the relevant Bid/Ask condition
  is not satisfied. A triggered pending order fills at the mid (the cross
  price); an untriggered one raises `PendingOrderNotTriggeredError`. Market
  orders use the confirmed Bid/Ask
  mapping mirrored from D-028 (open buy → ask, open sell → bid, close buy → bid,
  close sell → ask) — mirrored intentionally because `financial/` cannot import
  `orders/` (D-008).
- **Account-snapshot relations.** `compute_equity` = balance + floating PnL;
  `compute_margin_level` = `(equity / used_margin) × 100`, `None` when
  `used_margin == 0` (matching the nullable `p_account_snapshot.margin_level`).
  The canonical invariant is `free_margin = equity - used_margin -
  pending_margin`. `apply_pending_fill` moves the reserved margin from
  `pending_margin` to `used_margin` and deducts commission from balance;
  `apply_pending_reject` releases the reserved margin back into free margin.
  Impossible transfers (negative margin/commission, or margin exceeding the
  pending margin) raise `SnapshotCalculationError`.

**Why:** the claimed event rows are opaque mappings, so execution cannot proceed
until the payload contract is pinned; the close-reason source is now the event
payload itself, not an inference from order fields. Deterministic execution
request ids are required by the commit/idempotency rules (D-014, D-018, D-021).
The calculation rules are the smallest confirmed set (formulas and rounding have
been confirmed; margin thresholds and liquidation policy remain open, Q-004).

**Constraint:** execution decisions must reuse `execution_request_id` (never
generate a fresh id for a retry of the same logical operation). The parser stays
strict — a malformed event is rejected with a stable reason, never repaired by
guessing. Calculations stay pure, `Decimal`-only and deterministic; the Bid/Ask
mapping is mirrored from D-028 and both sides are covered by tests. New
execution rules are added only from confirmed decisions.

## D-030 — Read-only Supabase state-loading foundation (Phase 5.5)

**Decision:** Phase 5.5 adds a read-only state-loading foundation. The engine
reads the three confirmed tables (`instruments`, `trading_accounts`, `orders`)
through PostgREST with the registered column projections and deterministic,
stable ordering (`TABLE_PROJECTIONS`), pages with bounded `Range` requests and
stops by `Content-Range` total or short page, and caps a single read at an
absolute row bound. Rows pass through strict type-to-domain parsers
(`integrations/supabase/reads.py`) so the rest of the engine never sees untyped
JSON, and the result is bundled into an immutable `StateSnapshot` that validates
its own internal consistency before `AccountState.replace_snapshot` swaps the
whole stored state atomically.

Confirmed rules:

- **No generic SQL interface.** Reads go through the same service-role
  `httpx` client and the same error taxonomy as RPCs, restricted to the
  registry's table/projection/order triple. There is no ad-hoc `select`/`order`
  construction and no way to read an unconfirmed table.
- **Reads never commit, so failures carry `possibly_committed=False`.**
  `GET` against `rest/v1/{table}` cannot mutate; therefore every read failure —
  HTTP status, transport, malformed success body, overfull page, exceeded row
  bound — is a classified error with `possibly_committed=False`. Reads are also
  single-attempt: there is no durable request id to replay, and a transient
  failure aborts the whole read (idempotent to re-issue).
- **Strict parsing.** Fractional JSON numbers decode as `Decimal` (never
  `float`, D-004/D-020); `UUID` columns are canonical text converted to `UUID`;
  `timestamptz` columns must be ISO-8601 and timezone-aware, normalised to
  UTC. A row the domain model rejects (wrong type, missing key, unknown enum
  member, constraint violation) becomes a `SupabaseProtocolError` naming the
  row index and the cause — never silently repaired.
- **The bundle is internally consistent but not one atomic database snapshot.**
  Each table is read independently and concurrently, so a `StateSnapshot`
  reflects three separate read timestamps. The loader documents this limit;
  readers and consumers treat loaded state as derived and disposable and must
  reconcile it with Supabase before relying on it (D-027).
- **Full-state replacement is validated and all-or-nothing.** `replace_snapshot`
  validates the whole bundle up front and then applies the instrument registry,
  all accounts and all orders sequentially to the store — not a thread-safe
  atomic reference swap; any validation failure leaves previous state unchanged.

**Why:** the engine needs its own view of the confirmed tables to validate and
execute against (account margin, instruments, order history), but Supabase
remains the source of truth and the engine does not own tables or write SQL.
Typed, strictly validated reads keep the rest of the engine on domain objects
and give the later reconciliation step (ROADMAP) a defined, testable base.
Read-only throughout keeps the phase free of write-path risk and of new
schema/RPC surface.

**Constraint:** the loader is a read path only — it never mutates Supabase, is
not wired into the application lifecycle yet (no consumers), performs no
business logic past parsing/validation, and must not bypass the projection
registry or the established error taxonomy. New tables may be added to the read
path only via the registry, and the per-table row-bound cap stays enforced.

## Open questions

### Q-001 — Dependency pinning strategy

Should runtime dependencies be pinned exactly (lockfile) once the Supabase and
WebSocket clients are added? Current state: version ranges only, no lockfile.

### Q-002 — Engine event-processing RPC signatures and queue contract

Resolved. The names, argument lists, auth contexts and return kinds of the 12
engine event-processing RPCs (`claim_*_events_v2`, `complete_*_event_v2`,
`renew_*_event_lease_v2`, `fail_*_event_v2` for order, financial and liquidation
events) are confirmed and modelled in `integrations/supabase/contracts.py`
(Phase 3). `complete_pending_order_v2` is also confirmed (Phase 5.4B) and
modelled as `CompletePendingOrderRequest`: its exact four arguments are
`p_order_id uuid`, `p_execution_request_id uuid`, `p_order_result jsonb` and
`p_account_snapshot jsonb`, it runs in the ENGINE context, and it returns a
single `jsonb` object. The SQL idempotency key for a pending execution is the
deterministic `execution_request_id`; there is no generic `p_request_id`
argument, so the client never structurally retries this RPC.

The response has two variants, both parsed by `parse_complete_pending_order`:
a normal (non-idempotent) variant with `idempotent: false` carrying
`outcome`/`status`/`reason`/`account_snapshot`, and an idempotent replay
variant with `idempotent: true` carrying `status`/`entry_price`/`margin`/
`commission`/`reject_reason` only.

What remains open is the *shape of the returned data*, not the signatures:
event table columns and the internal schema of the completion result objects.
The event pipeline stays
unimplemented until those are confirmed.

### Q-005 — Optional numeric arguments of `create_order_request_v2`

`p_pending_price`, `p_take_profit` and `p_stop_loss` are modelled as nullable:
`None` is sent as JSON `null` when a value does not apply (for example a market
order). Confirm whether the function expects explicit nulls or omitted keys
before the engine ever needs to construct this request; the engine does not call
it today, so nothing depends on the answer yet.

### Q-006 — Liquidation payload structure

`enqueue_liquidation_v2` is confirmed only at its signature (`p_request_id`,
`p_account_id`, `p_payload jsonb`). The keys, numeric representation and nesting
of the payload are unconfirmed: the engine serialises a `Decimal` there as a
JSON number (D-020) without asserting any schema, and the database does not
compare the payload on an idempotent replay (D-021). Confirm the structure and
the expected JSON types before Phase 6 constructs a payload.

### Q-003 — Price feed wire format

Resolved. The tick contract of the existing Cloudflare worker is documented and
matches the implemented `MarketQuote` model (Phase 4.2):

- messages are either `{"type":"connected", ...}` (with an optional `prices`
  snapshot) or `{"type":"tick", symbol, bid, ask, mid, timestamp, receivedAt,
  source}`; bid/ask/mid arrive as JSON numbers;
- `receivedAt` is `new Date().toISOString()` (millisecond UTC `Z` precision);
  `timestamp` echoes an opaque upstream string or falls back to `receivedAt`;
- the worker validates `bid > 0`, `ask >= bid`, finite numbers and membership in
  its seven supported symbols, otherwise it drops the tick;
- the worker sends no heartbeat to downstream clients: its heartbeat loop is
  upstream-only (towards BiQuote), so after an upstream disconnect the socket
  stays open silently. The engine must therefore enforce freshness itself via a
  per-symbol staleness tolerance (default 5 s,
  `TM_PRICE_STALENESS_SECONDS`);
- the initial `connected` snapshot is read from durable storage and can be
  stale (it survives worker restarts); because its age cannot be proven with a
  clock independent of the worker, Phase 4.4 never inserts snapshot prices into
  usable market state (D-023) — live `tick` messages are the only authoritative
  source;
- startup waits for initial fresh prices under a bounded timeout (default 15 s,
  `TM_PRICE_STARTUP_TIMEOUT_SECONDS`); that wait is wired in Phase 4.5;
- the upstream `timestamp` field is opaque and informational. Phase 4.4
  resolves its handling: when `timestamp` is absent or not a string, the client
  falls back to `receivedAt` (mirroring the worker); freshness is always
  measured from Engine-local receive time, never from either worker timestamp.

### Q-004 — Margin and liquidation rules

The execution mechanism is decided (D-013): one atomic, account-level
`complete_liquidation_event_v2` call. Still open: maintenance margin thresholds,
partial vs. full liquidation policy, and the ordering of positions inside the
single prepared result. These must be recorded as decisions before Phase 7, not
invented in code.

### Q-007 — Event record columns and completion-result schemas

The 12 event-processing RPC signatures and validation bounds are confirmed
(D-022), but the shape of the data they return is not fully pinned:

- `claim_*_events_v2` returns a set of event records; `claim_order_events_v2`
  returns `SETOF order_events`, whose primary key is `id`. The remaining per-row
  columns (payload, attempt count, lease owner, lease expiry, status) are not
  documented. The engine parses batches as opaque rows and preserves every
  field, but a worker will need the real columns to act on a row. Phase 5.4A
  (D-029) pins `id` (mapped to the internal `event_id`) and the assumed row key
  names (`request_id`, `user_id`, `event_type`, `order_id`, `payload`) as
  documented assumptions only; the real column set is still unconfirmed.
- `complete_*_event_v2` returns a JSON object; only the documented invariants are
  known (order outcomes `opened`/`pending`/`rejected`, close-result fields, and
  liquidation outcome `liquidated` with an orders array). The internal keys of
  the returned object are not pinned.
- `fail_*_event_v2` returns a status string; the known values are `not_owned`,
  `pending`, `failed`, `retry_scheduled` (preserved verbatim). All three
  `p_retry_delay_seconds` parameters are integers in [1, 3600] with an engine
  default of 30 seconds — verified against the live Supabase functions (this
  part of Q-007 is closed). Retry scheduling differs per queue: order retries use a
  fixed delay, financial retries use exponential backoff capped at 3600 seconds,
  and liquidation retries use a fixed delay. The Python contracts reject blank
  or non-string errors and send the supplied error text verbatim. SQL error
  persistence differs per function: order trims the message, falls back for
  blank, and truncates to 2000 characters; financial falls back for NULL and
  truncates to 4000; liquidation falls back for NULL and truncates to 2000.
  These RPC bindings are client-side contracts only — the engine event
  processors are not yet implemented, so they are not active runtime retry
  orchestration.

Confirm these shapes before any worker consumes a batch or result.

### Q-008 — Independent position concept

The confirmed architecture operates on order events (`order_events`) with the
documented completion outcomes `opened`/`pending`/`rejected`, and liquidation is
one atomic account-level call (D-013). No position table, position RPC or
documented position lifecycle exists in this repository, so Phase 5.1 does not
implement a `Position` entity — an open order and a separate position are not
treated as interchangeable. Confirm whether the platform stores positions as a
distinct concept (and their fields) before any position model is added.

### Q-009 — Remaining engine-level domain value rules

The confirmed SQL constraints are now enforced in the domain models (D-025 /
D-026): order signs (`size > 0`, `leverage > 0`, `version > 0`, `margin >= 0`,
`commission >= 0`, positive optional prices, unrestricted PnL), instrument
bounds (`contract_size`, kind vocabulary, `price_precision` 0..10, enabled), and
account state (`leverage > 0`, non-negative `used_margin` / `pending_margin`;
`balance`/`equity`/`floating_pnl`/`free_margin`/`margin_level` unrestricted).
Phase 5.3 (D-028) confirmed and implemented step-size quantisation
(`size % step_size == 0`, `Decimal`-exact) and the SL/TP directional
relationships (buy: SL below entry, TP above entry; sell: TP below entry, SL
above entry; no minimum distances). Still open and intentionally not enforced:

- order lifecycle transitions and per-type cross-field price rules (for example
  whether `pending_price` is required/forbidden per order type);
- the authoritative open/close discrimination of persisted close orders. Phase
  5.4A (D-029) now pins the close-reason **source** for order events: the
  `close_order` payload is empty `{}` (manual close) or carries `close_reason`
  = `take_profit` / `stop_loss` (automatic close), so event-driven close intent
  is explicit and never inferred. What remains open is how persisted `Order`
  rows map back to intent without an event payload — the validator still never
  infers intent from `close_reason` / `exit_price` / `closed_at`;
- additional sign/cross-field rules on account snapshot fields beyond the
  confirmed non-negative `used_margin` / `pending_margin` (negative
  balance/equity/free_margin are permitted by the liquidation contract);
- the exact `complete_order_event_v2`/new-order result key shapes and how order
  rows map to the persisted `public.orders` columns (Q-007).

Record these as decisions before the validation phase consumes them; they are
not invented in code.
