"""Liquidation processor.

Planned (see docs/ROADMAP.md, Phase 6) - not implemented yet. Liquidation is an
**account-level atomic operation**, not a sequence of ordinary close orders.

Responsibilities:

- evaluate every relevant position of one account against live prices with
  ``Decimal`` math, using the margin rules recorded in docs/DECISIONS.md;
- prepare the complete liquidation result for that account;
- submit that complete result through exactly one atomic
  ``complete_liquidation_event_v2`` call, via a port this package owns;
- treat RPC success as the only confirmation that the liquidation completed: a
  failed or ambiguous call means no liquidation happened and the event stays
  eligible for the established retry/failure handling;
- react to price updates and position changes without polling the database;
- report every decision with enough diagnostic context to audit it later,
  without secrets.

Liquidation is never fanned out into independent close-order events: that would
split one account-level operation into non-atomic pieces, allow partial
liquidation, and move fees/PnL outside the single commit point.

Concrete Supabase adapters are not imported here; they implement the port and
are wired in ``app/``.
"""

from __future__ import annotations
