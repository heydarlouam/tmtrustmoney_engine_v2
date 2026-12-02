"""Health monitoring and diagnostics.

In-memory lifecycle state plus named readiness checks that describe whether the
engine can currently do its job (price feed connected and fresh, Supabase
reachable, workers alive).
"""
