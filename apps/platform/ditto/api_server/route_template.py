"""Resolve the full path template of a matched FastAPI route."""

from __future__ import annotations

from fastapi import Request
from fastapi.routing import iter_route_contexts
from starlette.routing import get_route_path


def matched_route_template(request: Request) -> str:
    """Return the full path template of the matched route, including router prefixes.

    FastAPI keeps included routers nested in ``app.routes``, so
    ``request.scope["route"].path`` omits prefixes added via ``include_router``
    (such as ``/api/v1``). Resolve the full template via ``iter_route_contexts``.
    """
    route = request.scope["route"]
    route_path = get_route_path(request.scope)
    for context in iter_route_contexts(request.app.routes):
        if context.original_route is route and context.path_regex.match(route_path):
            assert context.path is not None
            return context.path
    raise RuntimeError("the matched route is not registered on this app")
