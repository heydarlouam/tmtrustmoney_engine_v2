"""Domain models and business rules.

This package is pure: it must not import infrastructure (Supabase, WebSocket
clients, logging configuration) and must not perform I/O. Every monetary or
quantity value is a ``decimal.Decimal``; ``float`` is forbidden for money,
prices, quantities, rates and PnL.
"""
