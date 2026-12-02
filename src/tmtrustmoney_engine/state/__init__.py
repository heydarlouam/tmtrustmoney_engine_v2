"""In-memory market and account state.

State held here is derived and disposable: it can be rebuilt from Supabase and
from the live price feed after a restart. Supabase remains the source of truth,
so nothing in this package may be treated as durable.
"""
