"""Order processor.

Planned (see docs/ROADMAP.md, Phase 4) - not implemented yet. Responsibilities:

- consume claimed order events and validate them against instrument rules,
  account state and current market state;
- reject orders that cannot be filled for a defined reason instead of guessing;
- produce execution results and hand financial consequences to the financial
  event processor;
- never trust quantities, prices or account IDs supplied by the client without
  re-deriving them from authoritative data.

No order matching, fill simulation or demo execution exists yet.
"""
