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

## Phase 2 — Supabase integration and event pipeline — **Planned**

- [ ] Typed Supabase RPC client (service-key auth, `Decimal`-safe serialisation)
- [ ] Event claiming with `TM_ENGINE_ID` ownership and batch size limits
- [ ] Lease acquisition, extension and expiry handling
- [ ] Acknowledgement, typed failure recording, bounded retry with backoff
- [ ] Expired-lease recovery on start-up and periodically
- [ ] Queue health checks registered with the health monitor
- [ ] Document the exact existing RPC names and argument shapes used

Blocked by: confirmation of the existing RPC names, argument shapes and event
table/queue contract (see `DECISIONS.md` open questions).

## Phase 3 — Price feed and market state — **Planned**

- [ ] WebSocket client for the existing Cloudflare Price Feed Worker
- [ ] Reconnect with bounded backoff and heartbeat detection
- [ ] Quote decoding into `Decimal` prices with exchange timestamps
- [ ] Staleness detection; stale quotes reported as unavailable
- [ ] In-memory market state with read access for processors
- [ ] Price feed readiness check registered with the health monitor

## Phase 4 — Account state and order processing — **Planned**

- [ ] Domain entities for accounts, balances, positions, orders, instruments
- [ ] Account state loaded from Supabase and reconciled
- [ ] Order validation rules and rejection reasons
- [ ] Execution results handed to financial event processing
- [ ] Order event processing wired into the lifecycle

## Phase 5 — Financial event processing — **Planned**

- [ ] Fee, realised PnL and balance-adjustment calculations with `Decimal`
- [ ] Single explicit rounding/quantisation policy
- [ ] Financial RPC port owned by `financial/`, implemented by an adapter and
      wired in `app/`
- [ ] Commit rule from D-014: no optimistic RAM mutation, RPC success only
- [ ] Idempotent application keyed by durable event identity
- [ ] Reconciliation checks against Supabase truth

## Phase 6 — Liquidation processing — **Planned**

- [ ] Margin and maintenance requirement rules (recorded in `DECISIONS.md` first)
- [ ] Evaluation of all positions of one account on price updates and position
      changes
- [ ] One atomic, account-level `complete_liquidation_event_v2` call per
      liquidation (D-013); never a fan-out into close-order events
- [ ] RPC success as the only confirmation; failures stay retry-eligible
- [ ] Audit-grade logging for every liquidation decision

## Phase 7 — Operational hardening — **Planned**

- [ ] Metrics and diagnostics endpoints/lines for claims, retries, staleness
- [ ] Graceful shutdown draining in-flight leases
- [ ] Load and failure-injection tests for the event pipeline
- [ ] Operational runbook in `docs/`

## Not planned

- Rebuilding or redeploying the Cloudflare Price Feed Worker.
- New Supabase tables, RPCs or migrations.
- An HTTP API between Flutter and the engine.
- Docker/deployment configuration, until a concrete need exists.
