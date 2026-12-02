"""Order processing.

Turns claimed order events into validated executions against current market
state and account state. This is the only package allowed to drive the order
state machine.
"""
