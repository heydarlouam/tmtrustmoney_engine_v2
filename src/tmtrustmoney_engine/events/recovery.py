"""Recovery of events whose lease expired.

Planned (see docs/ROADMAP.md, Phase 2) - not implemented yet. Responsibilities:

- on start-up and periodically, find events owned by this engine instance -
  including a previous process with the same ``TM_ENGINE_ID`` - whose lease has
  expired;
- decide, per event, whether it is safe to re-process, already applied, or must
  be failed with a reason;
- rely on idempotent processors rather than assuming an interrupted event had
  no effect;
- log every recovery decision with the event identifier and attempt count.

Recovery must never fabricate an outcome, and must never re-run an event whose
effect is already recorded as applied.
"""
