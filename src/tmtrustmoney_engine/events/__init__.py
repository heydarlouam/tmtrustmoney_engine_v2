"""Event claiming, leases, retries and recovery.

The durable queues live in Supabase. This package owns the engine side of the
contract: claiming an event atomically, holding a lease while processing it,
extending the lease for long work, recording success or failure, retrying with
backoff, and recovering events whose lease expired.
"""
