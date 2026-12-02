"""Logging configuration.

All logging is standard-library ``logging``; modules use
``logging.getLogger(__name__)`` and never configure handlers themselves. Only
the entry point calls :func:`tmtrustmoney_engine.logging.setup.configure_logging`.
"""
