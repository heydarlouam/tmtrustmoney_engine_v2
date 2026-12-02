"""Financial event processor.

Planned (see docs/ROADMAP.md, Phase 5) - not implemented yet. Responsibilities:

- consume claimed financial events and compute their monetary effect with
  ``Decimal`` arithmetic and an explicit rounding/quantisation policy;
- apply effects through the financial RPC port this package owns, so the
  database stays the source of truth;
- follow the commit rule (docs/DECISIONS.md, D-014): an operation is successful
  only after the atomic RPC succeeds. In-memory state is not mutated before
  that point, and a failed call means the operation did not commit;
- leave failed operations eligible for the established retry/failure handling;
- be idempotent: the durable event identity keyed into the RPC means replaying
  the same event cannot apply its effect twice;
- never compute with ``float`` and never round implicitly.

No fee, PnL or balance calculation is implemented yet.

The concrete Supabase adapter is not imported here; it implements the port and
is wired in ``app/``.
"""

from __future__ import annotations
