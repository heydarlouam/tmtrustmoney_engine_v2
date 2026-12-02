"""Event claiming, leases and retries.

Planned (see docs/ROADMAP.md, Phase 2) - not implemented yet. Responsibilities:

- claim a batch of events for one queue using ``TM_ENGINE_ID`` as the owner and
  the existing Supabase RPC, so two engine instances never process the same
  event;
- hold and extend a lease while an event is being processed;
- mark the event completed, or record a typed failure and schedule a retry with
  bounded backoff and a maximum attempt count;
- expose attempt and lease metadata so diagnostics can explain a stuck event;
- guarantee that a retried event either completes or fails with a reason,
  never silently disappears.

Durable state belongs in Supabase; anything cached here is disposable.
"""
