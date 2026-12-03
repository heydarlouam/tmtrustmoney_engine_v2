"""An immutable bundle of loaded Supabase state (Phase 5.5).

``StateSnapshot`` is the value produced by the read-only loader
(``app/account_state_loader.py``) and consumed by
:meth:`AccountState.replace_snapshot`. It is a frozen, validated whole:

- every member is typed, the collection fields are normalised to tuples at
  construction (so a mutable input cannot mutate the bundle afterwards), and
  the domain objects inside are already immutable;
- the bundle validates its own internal consistency: no duplicate account ids,
  no duplicate order ids, no duplicate instrument symbols, and every order must
  reference an account present in the bundle;
- it is never authoritative: Supabase remains the source of truth and the
  bundle reflects separate read timestamps per table (not one atomic database
  snapshot), so it must be reconciled with Supabase before being relied on.

The domain types are imported, never defined, here; this module adds no
behaviour beyond validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from tmtrustmoney_engine.domain.models import Account, Instrument, Order


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    """An immutable, internally consistent bundle of loaded Supabase tables."""

    instruments: tuple[Instrument, ...] = ()
    accounts: tuple[Account, ...] = ()
    orders: tuple[Order, ...] = ()

    def __post_init__(self) -> None:
        # Normalise caller-supplied sequences to tuples so a mutable input (for
        # example a list still owned by the caller) cannot mutate this frozen
        # bundle after construction.
        object.__setattr__(self, "instruments", tuple(self.instruments))
        object.__setattr__(self, "accounts", tuple(self.accounts))
        object.__setattr__(self, "orders", tuple(self.orders))

        for index, instrument in enumerate(self.instruments):
            if not isinstance(instrument, Instrument):
                raise TypeError(f"instruments[{index}] must be an Instrument")
        for index, account in enumerate(self.accounts):
            if not isinstance(account, Account):
                raise TypeError(f"accounts[{index}] must be an Account")
        for index, order in enumerate(self.orders):
            if not isinstance(order, Order):
                raise TypeError(f"orders[{index}] must be an Order")

        instrument_symbols: set[str] = set()
        for instrument in self.instruments:
            if instrument.symbol in instrument_symbols:
                raise ValueError(f"duplicate instrument symbol in snapshot: {instrument.symbol}")
            instrument_symbols.add(instrument.symbol)

        account_ids: set[UUID] = set()
        for account in self.accounts:
            if account.account_id in account_ids:
                raise ValueError(f"duplicate account id in snapshot: {account.account_id}")
            account_ids.add(account.account_id)

        order_ids: set[UUID] = set()
        for order in self.orders:
            if order.id in order_ids:
                raise ValueError(f"duplicate order id in snapshot: {order.id}")
            order_ids.add(order.id)
            if order.account_id not in account_ids:
                raise ValueError(f"order {order.id} references unknown account {order.account_id}")
