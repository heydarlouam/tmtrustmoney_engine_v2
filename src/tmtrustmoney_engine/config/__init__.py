"""Configuration and environment variables.

Configuration is read once at start-up from the process environment and exposed
as an immutable ``Settings`` object. No other module may read ``os.environ``.
"""
