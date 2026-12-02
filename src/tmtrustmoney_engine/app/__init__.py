"""Application startup, wiring and lifecycle.

The application layer is the only place allowed to know about every component
at once: it constructs configuration, infrastructure clients, processors and
state holders and decides in which order they start and stop.
"""
