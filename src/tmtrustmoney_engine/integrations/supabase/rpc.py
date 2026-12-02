"""Typed client for the existing Supabase RPC functions.

Planned (see docs/ROADMAP.md, Phase 2) - not implemented yet. Responsibilities:

- authenticate server-side requests with the service key from ``Settings``
  (never with a Flutter/client key);
- call the documented RPC names with the exact existing argument shapes;
- translate transport and RPC errors into typed exceptions the processors can
  handle;
- serialize ``Decimal`` values explicitly (as strings, matching the database
  types) instead of letting them degrade into floats;
- expose no generic "run arbitrary SQL" surface.

Adding tables or RPCs is explicitly out of scope for this repository.
"""
