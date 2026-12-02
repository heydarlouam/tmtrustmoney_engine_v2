"""In-memory account and position state.

Planned (see docs/ROADMAP.md, Phase 4) - not implemented yet. Will hold the
accounts, balances and open positions the engine is actively working with, so
that order, financial-event and liquidation processing avoid a round trip to
Supabase per decision.

Constraints:

- every value is ``Decimal``, never ``float``;
- state is a cache of Supabase truth and must be reconcilable with it;
- only the owning processor may mutate the slice it owns;
- no demo balances, seeded positions or fabricated PnL.
"""
