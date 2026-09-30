"""Route modules, one per externally visible capability.

Every route must declare its authorization in ``earthwatch.api.policy``; the
architecture test fails if a registered route has no declared policy.
"""
