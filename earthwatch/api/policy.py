"""Declarative route authorization policy.

Every route registered in the API must declare its required role via the
:func:`requires` decorator.  Routes without a declared policy are denied by
default (fail-closed) — they receive ``Role.DENY`` which no principal satisfies.

The role lookup uses Starlette's own path-matching engine (the same one
FastAPI uses to dispatch requests), so there is no hand-rolled string-prefix
logic to drift out of sync with the route table.
"""
from __future__ import annotations

from enum import IntEnum
from typing import Optional

from fastapi.requests import Request
from fastapi.routing import APIRoute
from starlette.routing import Match


class Role(IntEnum):
    """Authorization roles, ordered by privilege level.

    ``DENY`` is the implicit policy for any route that does not declare one.
    No principal — not even an unauthenticated caller — can satisfy it.
    """
    DENY = 0
    VIEWER = 1
    ANALYST = 2
    ADMIN = 3


# Convenience dict mirroring the enum for middleware comparisons.
RANK = {role.name.lower(): int(role) for role in Role}


def requires(role: Role):
    """Decorator: declare the authorization policy for a route handler.

    Apply *after* (i.e. below) the FastAPI route decorator so the attribute
    lands on the function object that FastAPI stores as ``endpoint``::

        @router.get("/sites")
        @requires(Role.VIEWER)
        def sites(store=Depends(get_store)): ...

    The guardrail test in ``tests/test_modularity.py`` fails the build when
    any registered route lacks this decorator.
    """
    def decorator(func):
        func._required_role = role
        return func
    return decorator


def _iter_api_routes(routes):
    """Yield every :class:`APIRoute` reachable from *routes*.

    Newer FastAPI versions keep included routers as lazy ``_IncludedRouter``
    wrappers instead of flattening them into ``app.routes``.  Recursing through
    ``original_router`` (and any object exposing ``.routes``) keeps the policy
    resolver working on both lazy and eagerly flattened route tables.
    """
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        nested = getattr(route, "original_router", None) or getattr(route, "router", None)
        nested_routes = getattr(nested, "routes", None) or getattr(route, "routes", None)
        if nested_routes:
            yield from _iter_api_routes(nested_routes)


def resolve_role(request: Request) -> Optional[Role]:
    """Return the declared :class:`Role` for the current request's route.

    Iterates over the application's route table and uses Starlette's ``Match``
    engine to find the route whose path template and method align with the
    incoming request.  Returns ``None`` when the request does not match any
    registered route (the caller treats ``None`` as ``Role.DENY``).
    """
    app = request.app
    scope = {
        "type": "http",
        "method": request.method,
        "path": request.url.path,
        "root_path": "",
        "headers": [],
        "query_string": b"",
    }
    for route in _iter_api_routes(app.routes):
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return getattr(route.endpoint, "_required_role", None)
    return None


def installed_policies(app) -> list[tuple[str, str, Role]]:
    """Return ``(method, path_template, role)`` for every registered route.

    Intended for architecture tests and runtime audit logs.
    """
    table: list[tuple[str, str, Role]] = []
    for route in _iter_api_routes(app.routes):
        role = getattr(route.endpoint, "_required_role", None)
        if role is None:
            continue
        path = route.path
        for method in sorted(route.methods or ()):
            table.append((method, path, role))
    return table
