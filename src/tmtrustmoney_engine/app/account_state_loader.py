"""Read-only Supabase state loader (Phase 5.5).

Composition-root glue that turns the typed table reads into a fully validated
``StateSnapshot`` and, optionally, atomically applies it to an ``AccountState``.
It performs no business logic: row parsing is delegated to the Supabase adapter
(``integrations/supabase/reads.py``) and bundle consistency to
``StateSnapshot``.

Consistency limits (D-030):

- each table is read independently and concurrently, so a bundle reflects three
  separate read timestamps; it is **not** one atomic database snapshot;
- the loaded state is derived and disposable, never authoritative: Supabase
  remains the source of truth, and the state must be reconciled with Supabase
  before any decision is made on top of it (D-027).
"""

from __future__ import annotations

import asyncio

from tmtrustmoney_engine.integrations.supabase.reads import (
    load_instruments,
    load_orders,
    load_trading_accounts,
)
from tmtrustmoney_engine.integrations.supabase.rpc import SupabaseClient
from tmtrustmoney_engine.state.account_state import AccountState
from tmtrustmoney_engine.state.snapshot import StateSnapshot


async def load_account_state_snapshot(
    client: SupabaseClient,
    *,
    page_size: int | None = None,
    max_rows: int | None = None,
) -> StateSnapshot:
    """Read instruments, trading accounts and orders into one ``StateSnapshot``.

    The three tables are read independently and concurrently; a failure in any
    one of them aborts the whole load. The returned snapshot is internally
    consistent (its constructor validates it) but reflects separate read
    timestamps per table.
    """
    instruments, accounts, orders = await asyncio.gather(
        load_instruments(client, page_size=page_size, max_rows=max_rows),
        load_trading_accounts(client, page_size=page_size, max_rows=max_rows),
        load_orders(client, page_size=page_size, max_rows=max_rows),
    )
    return StateSnapshot(instruments=instruments, accounts=accounts, orders=orders)


async def load_and_replace(
    client: SupabaseClient,
    state: AccountState,
    *,
    page_size: int | None = None,
    max_rows: int | None = None,
) -> StateSnapshot:
    """Load a snapshot and atomically replace ``state`` with it.

    On any read or validation failure nothing is applied: ``state`` is left
    exactly as it was.
    """
    snapshot = await load_account_state_snapshot(client, page_size=page_size, max_rows=max_rows)
    state.replace_snapshot(snapshot)
    return snapshot
