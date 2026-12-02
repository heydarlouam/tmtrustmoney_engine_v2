# TrustMoney Engine V2

Event-driven execution engine for the TrustMoney demo trading platform.

TrustMoney is a **demo** trading platform, but every financial and trading
calculation must behave exactly like a real one: no simulated prices, no
fabricated fills, no "close enough" float math. This repository holds the Python
engine only.

> **Status: initialization (Phase 1).** The project structure, configuration,
> logging, health model, lifecycle and entry point exist and are tested,
> including partial-startup failure, reverse cleanup, shutdown escalation and
> configuration validation. No trading, order, financial or liquidation logic is
> implemented yet. See [docs/ROADMAP.md](docs/ROADMAP.md) for the current state.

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
│   ├── config/settings.py      # immutable validated settings
│   ├── config/secrets.py       # redacting secret value type
│   ├── domain/models.py        # pure domain entities (planned)
│   ├── marketdata/client.py    # price feed client (planned)
│   ├── state/                  # in-memory market and account state (planned)
│   ├── orders/processor.py     # order processing (planned)
│   ├── financial/processor.py  # financial event processing (planned)
│   ├── liquidation/processor.py# liquidation processing (planned)
│   ├── integrations/supabase/  # RPC client (planned)
│   ├── events/                 # claiming, leases, retries, recovery (planned)
│   ├── health/monitor.py       # lifecycle state and readiness checks
│   └── logging/setup.py        # root logger configuration
└── tests/
    └── unit/                   # unit tests for the implemented foundation
```

Each module's docstring states its responsibility, its constraints, and whether
it is implemented or planned.

## Requirements

- Python **3.11** (3.11.x; the package declares `>=3.11,<3.12`)
- `pip` (any recent version) and a virtual environment

No runtime third-party dependency is declared at initialization time.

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
| `TM_SUPABASE_SERVICE_KEY` | yes | — | Non-blank; used exactly as provided | Server-side service role key (never exposed to clients) |
| `TM_PRICE_FEED_URL` | yes | — | `ws` or `wss` only, host required, no credentials, no fragment | WebSocket endpoint of the existing price feed worker |
| `TM_PRICE_FEED_TOKEN` | no | — | Blank means absent; otherwise used exactly as provided | Optional bearer token for the price feed worker |

Validation failures name the variable and the rule, never the value. Secrets are
never committed: `.env.example` contains placeholders only, and credentials are
wrapped in `config/secrets.py:Secret`, which redacts them from `repr`, `str`,
formatting and `dataclasses.asdict`. The real value is available only through an
explicit `reveal()` call.

## Health and readiness

The health model distinguishes lifecycle state (`starting`, `running`,
`degraded`, `stopping`, `stopped`, `failed`) from readiness:

- `healthy` — running and no recorded check is failing;
- `ready` — running and every **declared** required check has reported a pass.

An engine that declares no required checks is never ready, so a process whose
readiness probes are not wired cannot look ready by accident. A failing required
check moves the state to `degraded`; it returns to `running` when the check
passes again. `failed` is terminal for the run.

## Non-negotiable engineering rules

- Python 3.11 and type hints everywhere; `mypy --strict` on `src/` and
  `tests/`.
- `Decimal` for money, prices, quantities, rates and PnL. **`float` is never used
  for a financial or trading calculation.**
- Business rules live in `domain/` and the processors; they never import
  Supabase or WebSocket clients.
- Supabase is the financial source of truth; in-memory state is derived and
  disposable. A financial mutation counts only after its atomic Supabase RPC
  succeeds; RAM is never updated optimistically before that point.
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
