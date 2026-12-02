"""In-memory market state.

Planned (see docs/ROADMAP.md, Phase 4) - not implemented yet. Will hold the
latest accepted price per instrument together with its exchange timestamp and
staleness state, and expose read access for order, financial-event and
liquidation processing.

Constraints:

- updated only by the market data client;
- never persisted, never treated as authoritative after a restart;
- no simulated or hard-coded prices, including in tests of this module.
"""
