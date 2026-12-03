"""Client for the existing Cloudflare Price Feed Worker.

Implemented in ``price_feed_client.py`` (Phase 4.4); this module is retained as
the documented home of the client concept. Responsibilities delivered there:

- hold one WebSocket connection to the price feed worker and reconnect with
  bounded exponential backoff;
- decode incoming quotes into immutable ``MarketQuote`` objects with ``Decimal``
  values, capturing the Engine-local receive time before parsing and using it
  as the freshness basis;
- keep the worker's ``received_at`` as the ordering key and source metadata, and
  never treat the initial ``connected`` snapshot as usable (its age cannot be
  proven) — live ``tick`` messages are the only authoritative source;
- publish accepted quotes to in-memory market state only. Prices are never
  written to PostgreSQL by the engine.

The worker itself is out of scope for this repository: it exists already and
must not be rebuilt, redeployed or replaced.
"""
