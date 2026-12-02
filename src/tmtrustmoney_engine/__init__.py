"""TrustMoney Engine V2.

Event-driven execution engine for the TrustMoney demo trading platform. The
engine owns trading execution, financial calculations, event processing and
in-memory market/account state; Supabase remains the financial source of truth
and the Cloudflare Price Feed Worker remains the only market data source.

This package intentionally contains no trading logic yet. See docs/ARCHITECTURE.md
for component boundaries and docs/ROADMAP.md for the implementation phases.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
