"""The API routes a router or an app serves, whichever way the installed FastAPI holds included routers."""

from collections.abc import Sequence

from fastapi import routing
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute


def served_api_routes(routes: Sequence[BaseRoute]) -> dict[str, list[APIRoute]]:
    """Every API route under `routes`, by the path it is served at.

    Up to FastAPI 0.136, `include_router` copies each route into the including router's `routes`. From 0.137.0 it adds one
    entry per included router, and `iter_route_contexts` (0.137.2) walks them with the path each route is served at.
    """
    served: dict[str, list[APIRoute]] = {}
    iter_route_contexts = getattr(routing, "iter_route_contexts", None)
    if iter_route_contexts is None:
        for route in routes:
            if isinstance(route, APIRoute):
                served.setdefault(route.path, []).append(route)
        return served
    for context in iter_route_contexts(routes):
        if isinstance(context.original_route, APIRoute):
            served.setdefault(context.path, []).append(context.original_route)
    return served
