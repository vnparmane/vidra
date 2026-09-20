"""Synthetic analyst shell: fixture contracts, in-memory repository and renderer.

Everything here is explicitly synthetic and resets on restart. It never reads or
mutates the stored catalog. Real persistent catalog behaviour lives in
``earthwatch.services.catalog``.
"""
