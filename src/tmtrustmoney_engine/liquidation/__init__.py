"""Liquidation processing.

Liquidation is an atomic, account-level operation: all relevant positions of an
account are evaluated together, the complete result is prepared, and it is
committed through one ``complete_liquidation_event_v2`` RPC call. Success of
that call is the only confirmation that the liquidation happened.

A liquidation is never decomposed into independent normal close-order events:
that would produce partial liquidation, per-leg fees/PnL outside the single
commit point, and no atomic outcome.

This package owns its port; the concrete Supabase adapter lives in
``integrations/supabase/`` and is wired in ``app/``.
"""
