"""In-memory account and order state.

Holds multiple trading accounts, each with its current :class:`Account`
record (identity plus the confirmed financial snapshot) and its open and
pending orders, so that order, financial-event and liquidation processing can
work without a round trip to Supabase per decision (Phase 5.2).

Conventions (following ``MarketState``):

- state is derived and disposable: it is a cache of Supabase truth, is never
  authoritative, and must be reconcilable with it;
- every value is ``Decimal``, never ``float`` (enforced by the domain models);
- no demo balances, seeded positions or fabricated PnL.

Ownership and consistency rules:

- an order can only be added when its ``account_id`` references an account
  already stored here (``ValueError`` otherwise);
- an order id may exist under at most one account: adding an order whose id is
  already owned by a different account is rejected with a ``ValueError``;
- no ``user_id`` equality rule between account and order is invented: that
  constraint is not confirmed by the existing contracts (D-027);
- multiple accounts and multiple orders per account are supported;
- ``upsert_order`` is last-call-wins for the same order id and account: the
  incoming immutable :class:`Order` replaces the stored one wholesale. The
  ``version`` field is preserved as supplied; version monotonicity is *not*
  assumed, because it has not been confirmed, so no stale-update rejection is
  applied (stronger protection is deferred until the data-source update
  contract is confirmed);
- the supplied :class:`OrderStatus` is stored verbatim: no transition rules are
  invented, and rejected/cancelled/closed orders are never pruned
  automatically — removal is always explicit through ``remove_order``;
- ``replace_account_state`` atomically replaces an account's record and its
  complete order collection. The whole incoming collection is validated before
  any internal state changes, so a failure leaves the previous state untouched.
  No version comparison is applied during replacement;
- internal collections are never exposed: read APIs return tuples or immutable
  domain objects;
- Phase 5.5 adds a whole-engine load path: ``replace_snapshot`` validates one
  :class:`StateSnapshot` (a disposable bundle of Supabase truth, never
  authoritative) up front, then replaces the instrument registry, all accounts
  and all orders. Replacement is synchronous and single-threaded: the three
  stores are assigned sequentially (not swapped atomically), but a validation
  failure leaves the previous state completely untouched;
- public methods that take identifiers (``account``, ``snapshot``, ``orders``,
  ``order``, ``remove_order``) require actual :class:`uuid.UUID` instances; any
  other value raises ``TypeError`` naming the offending parameter (for example
  ``account_id must be a UUID``).
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from tmtrustmoney_engine.domain.models import Account, AccountSnapshot, Instrument, Order
from tmtrustmoney_engine.state.snapshot import StateSnapshot


def _require_uuid_type(value: object, parameter: str) -> None:
    """Ensure ``value`` is a ``UUID``, else raise ``TypeError``."""
    if not isinstance(value, UUID):
        raise TypeError(f"{parameter} must be a UUID")


class AccountState:
    """In-memory store of trading accounts and their orders.

    ``AccountState`` is a synchronous, deterministic container. It performs no
    I/O, no financial calculation and no order-execution logic. Supabase
    remains the source of truth; this state is a disposable cache that can be
    rebuilt from an authoritative snapshot via :meth:`replace_account_state`.
    """

    def __init__(self) -> None:
        self._accounts: dict[UUID, Account] = {}
        # account_id -> order_id -> Order. Insertion order is preserved so that
        # returned tuples are deterministic for a given sequence of calls.
        self._orders: dict[UUID, dict[UUID, Order]] = {}
        # symbol -> Instrument. Insertion order is preserved.
        self._instruments: dict[str, Instrument] = {}

    def account_ids(self) -> tuple[UUID, ...]:
        """The stored account ids, in insertion order."""
        return tuple(self._accounts)

    def accounts(self) -> tuple[Account, ...]:
        """The stored account records, in insertion order."""
        return tuple(self._accounts.values())

    def account(self, account_id: UUID) -> Account | None:
        """The stored account record for ``account_id``, or ``None``.

        Raises ``TypeError`` if ``account_id`` is not a ``UUID``.
        """
        _require_uuid_type(account_id, "account_id")
        return self._accounts.get(account_id)

    def snapshot(self, account_id: UUID) -> AccountSnapshot | None:
        """The stored financial snapshot for ``account_id``, or ``None``.

        Raises ``TypeError`` if ``account_id`` is not a ``UUID``.
        """
        _require_uuid_type(account_id, "account_id")
        account = self._accounts.get(account_id)
        return None if account is None else account.snapshot

    def orders(self, account_id: UUID) -> tuple[Order, ...]:
        """The orders belonging to ``account_id``, in insertion order.

        An unknown account id yields an empty tuple. Raises ``TypeError`` if
        ``account_id`` is not a ``UUID``.
        """
        _require_uuid_type(account_id, "account_id")
        return tuple(self._orders.get(account_id, {}).values())

    def order(self, account_id: UUID, order_id: UUID) -> Order | None:
        """The order ``order_id`` under ``account_id``, or ``None``.

        Raises ``TypeError`` if ``account_id`` or ``order_id`` is not a
        ``UUID``.
        """
        _require_uuid_type(account_id, "account_id")
        _require_uuid_type(order_id, "order_id")
        return self._orders.get(account_id, {}).get(order_id)

    def upsert_account(self, account: Account) -> None:
        """Replace the stored record for ``account.account_id``.

        The order collection for an existing account is left untouched. If the
        account is new, it is added and will then accept orders.
        """
        if not isinstance(account, Account):
            raise TypeError("account must be an Account")
        self._accounts[account.account_id] = account

    def upsert_order(self, order: Order) -> None:
        """Add or replace ``order`` under its ``account_id``.

        Last-call-wins for the same order id and account: the incoming order
        replaces the stored one wholesale, preserving the supplied ``version``
        (no monotonicity is assumed). Raises ``ValueError`` when the account is
        not stored or when the order id is already owned by a different
        account. Never mutates the immutable ``order``.
        """
        if not isinstance(order, Order):
            raise TypeError("order must be an Order")
        if order.account_id not in self._accounts:
            raise ValueError(f"unknown account: {order.account_id}")
        for account_id, account_orders in self._orders.items():
            if account_id == order.account_id:
                continue
            if order.id in account_orders:
                raise ValueError(f"order {order.id} already belongs to account {account_id}")
        self._orders.setdefault(order.account_id, {})[order.id] = order

    def remove_order(self, account_id: UUID, order_id: UUID) -> None:
        """Remove ``order_id`` from ``account_id``, if present.

        Idempotent: removing an unknown order (or an order belonging to a
        different account) is a no-op, so an account's orders are never
        affected by a removal addressed to another account. Raises
        ``TypeError`` if ``account_id`` or ``order_id`` is not a ``UUID``.
        """
        _require_uuid_type(account_id, "account_id")
        _require_uuid_type(order_id, "order_id")
        account_orders = self._orders.get(account_id)
        if account_orders is None:
            return
        account_orders.pop(order_id, None)

    def replace_account_state(self, account: Account, orders: Iterable[Order]) -> None:
        """Atomically replace ``account`` and its complete order collection.

        Validates the entire incoming collection before changing anything:

        - ``account`` must be an :class:`Account` and every item an
          :class:`Order`;
        - every order must have ``order.account_id == account.account_id``;
        - duplicate order ids within the incoming collection are rejected (note:
          the orders ``id`` field is the order id);
        - an order id already owned by a different stored account is rejected.

        On success the stored account record is replaced and the stored order
        collection for that account is replaced wholesale: orders missing from
        the incoming collection disappear from that account's state. Orders of
        other accounts are untouched. No version comparison is applied.

        On any validation failure the method raises ``TypeError`` or
        ``ValueError`` and leaves the previous account and order state
        completely unchanged.
        """
        if not isinstance(account, Account):
            raise TypeError("account must be an Account")

        incoming = list(orders)
        seen: set[UUID] = set()
        for idx, order in enumerate(incoming):
            if not isinstance(order, Order):
                raise TypeError(f"orders[{idx}] must be an Order")
            if order.account_id != account.account_id:
                raise ValueError(
                    f"orders[{idx}] belongs to account {order.account_id}, "
                    f"expected {account.account_id}"
                )
            if order.id in seen:
                raise ValueError(f"duplicate order id in replacement: {order.id}")
            seen.add(order.id)
        for stored_account_id, account_orders in self._orders.items():
            if stored_account_id == account.account_id:
                continue
            conflicting = seen & account_orders.keys()
            if conflicting:
                owner = next(iter(conflicting))
                raise ValueError(f"order {owner} already belongs to account {stored_account_id}")

        self._accounts[account.account_id] = account
        self._orders[account.account_id] = {order.id: order for order in incoming}

    def instruments(self) -> tuple[Instrument, ...]:
        """The stored instrument records, in insertion order."""
        return tuple(self._instruments.values())

    def instrument(self, symbol: str) -> Instrument | None:
        """The stored instrument for ``symbol``, or ``None``.

        Raises ``TypeError`` if ``symbol`` is not a string.
        """
        if not isinstance(symbol, str):
            raise TypeError("symbol must be a string")
        return self._instruments.get(symbol)

    def replace_snapshot(self, snapshot: StateSnapshot) -> None:
        """Replace the entire stored state with ``snapshot``, validation-first.

        Replaces the instrument registry, all account records and all orders
        wholesale from one validated :class:`StateSnapshot` (Phase 5.5). The
        snapshot has already validated its own internal consistency — member
        types, no duplicate account ids / order ids / instrument symbols, and
        every order referencing an account present in the snapshot — so on
        success accounts and orders missing from the snapshot disappear, and
        previous state is never mutated on any validation failure.

        Replacement is synchronous and single-threaded: the instrument registry,
        accounts and orders are assigned as three sequential store assignments —
        not swapped under a lock — so this is a validation-first replacement,
        not a thread-safe atomic reference swap.

        This is the whole-engine counterpart of
        :meth:`replace_account_state`, which replaces a single account's record
        and order collection. Incremental single-account
        :meth:`upsert_account` / :meth:`upsert_order` remain available for
        post-load updates of a slice.
        """
        if not isinstance(snapshot, StateSnapshot):
            raise TypeError("snapshot must be a StateSnapshot")
        self._instruments = {instrument.symbol: instrument for instrument in snapshot.instruments}
        self._accounts = {account.account_id: account for account in snapshot.accounts}
        orders_by_account: dict[UUID, dict[UUID, Order]] = {}
        for order in snapshot.orders:
            orders_by_account.setdefault(order.account_id, {})[order.id] = order
        self._orders = orders_by_account
