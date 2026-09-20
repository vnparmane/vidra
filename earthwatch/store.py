"""Deprecated import path.

The composition root moved to :mod:`earthwatch.composition`. This module only
re-exports it so existing ``from earthwatch.store import Store`` imports keep
working; import from ``earthwatch.composition`` in new code. It can be deleted
once no external consumer references it.
"""
from .common import MAX_UPLOAD_BYTES  # noqa: F401  (re-exported for compatibility)
from .composition import ApplicationServices, Store

__all__ = ["ApplicationServices", "MAX_UPLOAD_BYTES", "Store"]
