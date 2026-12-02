"""Client for the existing Cloudflare Price Feed Worker.

Planned (see docs/ROADMAP.md, Phase 3) - not implemented yet. Responsibilities:

- hold one WebSocket connection to the price feed worker and reconnect with
  bounded exponential backoff;
- decode incoming quotes into domain price objects with ``Decimal`` values and
  an explicit exchange timestamp;
- detect staleness: a quote older than the configured tolerance is reported as
  unavailable rather than used;
- publish accepted quotes to in-memory market state only. Prices are never
  written to PostgreSQL by the engine.

The worker itself is out of scope for this repository: it exists already and
must not be rebuilt, redeployed or replaced.
"""
