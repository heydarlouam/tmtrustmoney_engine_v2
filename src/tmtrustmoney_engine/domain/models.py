"""Domain entities and value objects.

Planned (see docs/ROADMAP.md, Phase 2) - not implemented yet:

- account, balance and position entities;
- order and execution records with their lifecycle states;
- instrument metadata and contract specifications;
- financial event types (funding, fees, realised PnL, liquidation).

Conventions that already apply to everything added here:

- monetary values and quantities are ``Decimal``, never ``float``;
- entities are immutable value objects where possible;
- no persistence, network or logging side effects;
- business rules live next to the data they guard, not in processors.

No entities are defined in this initialization phase: defining them without the
Supabase schema and the confirmed V2 calculation rules would encode guesses.
"""
