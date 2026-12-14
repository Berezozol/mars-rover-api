"""Counts the API requests for the usage statistics (stage 23, part B).

Only paths under the API prefixes are counted (pages, files, health and scanners are not).

Pure ASGI middleware, the outermost one but the back-pressure splitter: it sees the answers
of the rate limiter (429) and of the application. The route is the template of the matched
route (``scope["route"]`` is set by the router while the request is served); a request that
matched none (scanners, unknown paths) is counted under ``(unmatched)``, so the number of
buckets stays bounded. The client is the address from ``client_key`` (an IPv6 address is
reduced to its /64 network). Counting never breaks a request: errors are logged and ignored.
"""

import logging
import re
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.apikeys import client_key
from app.api.caching import API_PREFIXES
from app.core.errors import is_legacy_path
from app.services.usage import UNMATCHED_ROUTE, UsageCounter, status_class

logger = logging.getLogger(__name__)


def api_version(path: str) -> str | None:
    """``v1`` (both v1 prefixes), ``v2``; ``None`` outside the API (pages, files, health)."""
    if is_legacy_path(path):
        return "v1"
    v2 = API_PREFIXES[-1]
    return "v2" if path == v2 or path.startswith(v2 + "/") else None


class UsageMiddleware:
    """Adds the answer to ``app.state.usage_counter`` once, when the response starts."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        counter: UsageCounter | None = (
            getattr(scope["app"].state, "usage_counter", None)
            if scope["type"] == "http" and "app" in scope
            else None
        )
        if counter is None:
            await self.app(scope, receive, send)
            return
        counted = False

        async def wrapped(message: Message) -> None:
            nonlocal counted
            if message["type"] == "http.response.start" and not counted:
                counted = True
                _count(counter, scope, message["status"])
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        except Exception:
            # Answered 500 by the server error handler outside this middleware.
            if not counted:
                _count(counter, scope, 500)
            raise


def route_template(scope: Scope) -> str:
    """The full template of the matched route, ``(unmatched)`` when the request matched none.

    The router writes the route into ``scope["route"]`` while it serves the request. An answer
    given before routing (the 429 of the rate limiter) has none: the template is then looked
    up in the route table of the application.
    """
    path = getattr(scope.get("route"), "path", None)
    if not isinstance(path, str):
        return _find_template(scope) or UNMATCHED_ROUTE
    # ``route.path`` is relative to the router that was included, so the API prefix of the
    # request path is put back (every route under an API prefix was included with that prefix).
    prefix = next(
        (p for p in API_PREFIXES if scope["path"] == p or scope["path"].startswith(p + "/")), ""
    )
    # A route added straight to the app (not through an included router) is already full.
    return path if path.startswith(prefix + "/") else prefix + path


type RouteEntry = tuple[re.Pattern[str], frozenset[str], str]


def _route_table(app: Any) -> list[RouteEntry]:
    """(path regex, methods, full template) of every API route, built once per application.

    FastAPI keeps included routers as groups; their ``effective_route_contexts`` list the
    routes with the full path. Anything that does not look like that is skipped, so the worst
    case is ``(unmatched)``.
    """
    table: list[RouteEntry] | None = getattr(app.state, "usage_route_table", None)
    if table is not None:
        return table
    table = []
    for group in app.router.routes:
        contexts = getattr(group, "effective_route_contexts", None)
        for item in contexts() if callable(contexts) else [group]:
            regex = getattr(item, "path_regex", None)
            template = getattr(item, "path_format", None)
            methods = getattr(item, "methods", None)
            if regex is None or not isinstance(template, str) or not methods:
                continue
            if any(template == p or template.startswith(p + "/") for p in API_PREFIXES):
                table.append((regex, frozenset(methods), template))
    app.state.usage_route_table = table
    return table


def _find_template(scope: Scope) -> str | None:
    """Template of the route that would serve the scope (HEAD counts as GET), if any."""
    method = "GET" if scope.get("method") == "HEAD" else scope.get("method")
    try:
        for regex, methods, template in _route_table(scope["app"]):
            if method in methods and regex.match(scope["path"]):
                return template
    except Exception:
        logger.exception("Looking up the route of an API request failed")
    return None


def _count(counter: UsageCounter, scope: Scope, status: int) -> None:
    version = api_version(scope["path"])
    if version is None:
        return
    try:
        counter.add(version, route_template(scope), status_class(status), client_key(scope))
    except Exception:
        logger.exception("Counting API usage failed")
