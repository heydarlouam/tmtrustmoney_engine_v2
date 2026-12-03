"""Financial event processing.

Applies monetary effects - fees, realised PnL, balance adjustments, funding -
through the Supabase financial RPCs. Calculations use ``Decimal`` exclusively.

Phase 5.4A added the pure execution-calculation module (``execution.py``):
execution-price selection (cross/close), the four pending trigger conditions,
margin/commission, the 8-dp rounding policy, and account-snapshot formulas with
pending-margin transfers on fill/reject.
"""

from tmtrustmoney_engine.financial.execution import (
    COMMISSION_PER_STEP,
    MARGIN_LEVEL_FACTOR,
    MONEY_PRECISION,
    ROUNDING_MODE,
    ROUNDING_PRECISION,
    PendingOrderNotTriggeredError,
    PendingTrigger,
    PendingTriggerKind,
    SnapshotCalculationError,
    apply_pending_fill,
    apply_pending_reject,
    commission_for,
    compute_equity,
    compute_margin_level,
    execution_price,
    margin_for,
    pending_trigger_kind,
    quantize,
    quantize_money,
)

__all__ = [
    "COMMISSION_PER_STEP",
    "MARGIN_LEVEL_FACTOR",
    "MONEY_PRECISION",
    "ROUNDING_MODE",
    "ROUNDING_PRECISION",
    "PendingOrderNotTriggeredError",
    "PendingTrigger",
    "PendingTriggerKind",
    "SnapshotCalculationError",
    "apply_pending_fill",
    "apply_pending_reject",
    "commission_for",
    "compute_equity",
    "compute_margin_level",
    "execution_price",
    "margin_for",
    "pending_trigger_kind",
    "quantize",
    "quantize_money",
]
