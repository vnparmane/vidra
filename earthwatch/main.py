"""Application entry point.

Importing this module must stay free of filesystem side effects: the catalog
directory and SQLite schema are created only when create_app() is called, so
``python -m uvicorn earthwatch.main:create_app --factory`` is the supported way
to build the ASGI application.
"""
from .api.app import create_app

__all__ = ["create_app"]
