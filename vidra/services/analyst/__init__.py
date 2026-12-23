"""Provenance-pinned processor modules.

This package is deliberately minimal. ``processing.py`` is listed in
``PROCESSOR_FILES`` and is hashed by filesystem path into the ``code_digest`` of
every analysis-run manifest, so moving or editing it would invalidate the
reproducibility of already-stored runs. It therefore stays at this exact path
even though the surrounding code lives in ``services.catalog`` and
``services.shell``.

See docs/ARCHITECTURE.md and tests/test_architecture.py, which fail loudly if the
pinned path moves or its bytes change.
"""