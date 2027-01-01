"""Serving the Sol Index web interface build (docs/API.md, "Веб-интерфейс Sol Index").

``mount_frontend(app, dist_dir)`` hooks into the router's *not found* handler, so every real
route (API, health, docs, ``/developers``) keeps priority and keeps its own 405s. A request
that matches no route gets, in this order:

- ``/assets/<file>`` -> the build file (immutable cache) or the usual 404;
- a top-level file of ``dist`` (``favicon.svg``, ``og.jpg``) -> the file (1 hour);
- GET/HEAD of any other path outside the reserved prefixes -> ``index.html`` (no-cache), 200 if
  the path matches a route of the build's ``routes.json`` (or the build has none), else 404;
- anything else (reserved prefixes such as unknown ``/api/...``, other methods, websockets)
  -> the router's original not-found handler: the JSON 404 of the path's API version.

Other methods on interface paths therefore get that JSON 404 (not 405). The middleware stack
is unchanged: caching/rate limiting only touch API prefixes, GZip compresses text types.

With a ``seo.json`` in the build, ``index.html`` gets the page's head and lead text
(``app.api.page_head``); any failure leaves the plain file.
"""

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import anyio
from fastapi import FastAPI
from starlette.datastructures import Headers, State
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.page_head import (
    NOT_FOUND_HEAD,
    SEO_NAME,
    PageHead,
    load_seo,
    match_page,
    needs_facts,
    parse_sol,
    query_sol,
    render_page,
    resolve_head,
    warn_no_markers,
    warn_no_seo,
)
from app.services.site_pages import PageFacts, cached_page_facts, get_page_facts
from app.services.v2 import ROVER_SLUGS

logger = logging.getLogger(__name__)

INDEX_NAME = "index.html"
ROUTES_NAME = "routes.json"
ASSETS_PREFIX = "/assets/"
INDEX_CACHE_CONTROL = "no-cache"
ASSETS_CACHE_CONTROL = "public, max-age=31536000, immutable"
STATIC_CACHE_CONTROL = "public, max-age=3600"

# Paths owned by the API, health and docs: never answered with the interface.
RESERVED_PREFIXES: tuple[str, ...] = (
    "/api",
    "/mars-photos",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/developers",
    "/llms.txt",
    "/robots.txt",
    "/sitemap.xml",
    "/sitemaps",
)

# Do not depend on the OS registry (Windows may map .js to text/plain).
_CONTENT_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".map": "application/json",
    ".txt": "text/plain",
    ".woff2": "font/woff2",
}

_METHODS = frozenset({"GET", "HEAD"})
_MAX_PARAM_LENGTH = 64
# Data of a page, waiting for a connection included; then the plain index.html is sent.
PAGE_DATA_BUDGET_SECONDS = 0.3
# Page lookups alive at once (each holds at most one pool connection), abandoned ones included.
PAGE_DATA_LOOKUPS = 4
_DATA_LOG_SECONDS = 60.0

# routes.json is a build artifact: a huge file must not eat memory or CPU at load time, so
# anything over these limits counts as a broken file. The limits bound loading only, not regex
# backtracking: "pattern" is a trusted artifact of our build (nested quantifiers are banned by
# the frontend tests).
ROUTES_MAX_BYTES = 64 * 1024
ROUTES_MAX_COUNT = 256
ROUTES_MAX_ROUTE_LENGTH = 256
ROUTES_MAX_SEGMENTS = 16
ROUTES_MAX_PARAMS = 64
ROUTES_MAX_PATTERN_LENGTH = 256
ROUTES_MAX_ENUM = 256
ROUTES_MAX_INT = 2**63 - 1


def is_reserved(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in RESERVED_PREFIXES)


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _CONTENT_TYPES:
        kind = _CONTENT_TYPES[suffix]
    else:
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith("text/") else kind


def _read_file(root: Path, relative: str, subdir: str = "") -> tuple[Path, bytes] | None:
    """Blocking: the file ``root/subdir/relative`` and its bytes if it is a regular file inside
    the *resolved* ``root/subdir``, which itself must stay inside the resolved ``root``; None if
    it is missing, outside, or unreadable (e.g. a rebuild is running).

    Both bases are resolved here, on every call, so a symlinked ``root`` never makes the
    containment check compare a resolved candidate with an unresolved base.
    """
    try:
        real_root = root.resolve()
        base = (real_root / subdir).resolve() if subdir else real_root
        candidate = (base / relative).resolve()
        if (
            base.is_relative_to(real_root)
            and candidate.is_relative_to(base)
            and candidate.is_file()
        ):
            return candidate, candidate.read_bytes()
    except (OSError, ValueError):
        pass
    return None


def _etag(body: bytes) -> str:
    return f'"{hashlib.sha256(body).hexdigest()[:32]}"'


def _not_modified(scope: Scope, etag: str) -> bool:
    values = Headers(scope=scope).getlist("if-none-match")
    return any(c.strip() in ("*", etag) for v in values for c in v.split(","))


def _build_response(
    scope: Scope,
    file: Path,
    body: bytes,
    cache_control: str,
    status_code: int = 200,
    etag: str | None = None,
) -> Response:
    # Plain bytes (not FileResponse) so that GZipMiddleware compresses it like any body.
    headers = {"Cache-Control": cache_control}
    if file.name.lower() == INDEX_NAME:
        # no-cache without a validator would refetch the page every time.
        headers["ETag"] = etag = etag or _etag(body)
        # 304 only for a 200: a "not found" page must never be revalidated into a success.
        if status_code == 200 and _not_modified(scope, etag):
            return Response(status_code=304, headers=headers)
    response = Response(
        body, status_code=status_code, media_type=_content_type(file), headers=headers
    )
    if scope["method"] == "HEAD":
        # Same headers as GET (Content-Length included), no body.
        response.body = b""
    return response


async def _serve(
    scope: Scope,
    root: Path,
    relative: str,
    cache_control: str,
    subdir: str = "",
) -> Response | None:
    found = await anyio.to_thread.run_sync(_read_file, root, relative, subdir)
    if found is None:
        return None
    return _build_response(scope, found[0], found[1], cache_control)


_PERCENT_ANY = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _safe_decode(part: str) -> str:
    """``decodeURIComponent`` semantics: any invalid escape or UTF-8 -> the part as is."""
    if "%" not in part:
        return part
    if _PERCENT_ANY.search(part):
        return part
    try:
        return unquote(part, errors="strict")
    except UnicodeDecodeError:
        return part


def _split_path(path: str) -> list[str]:
    return [_safe_decode(p) for p in path.split("/") if p]


@dataclass(frozen=True)
class _Param:
    kind: str | None = None
    pattern: re.Pattern[str] | None = None
    maximum: int | None = None
    enum: frozenset[str] | None = None

    def accepts(self, value: str) -> bool:
        if len(value) > _MAX_PARAM_LENGTH:
            return False
        if self.kind == "rover":
            return value.lower() in ROVER_SLUGS
        if self.enum is not None:
            return value in self.enum
        if self.pattern is None:
            return False
        if self.pattern.fullmatch(value) is None:
            return False
        if self.maximum is None:
            return True
        try:
            return value.isascii() and int(value) <= self.maximum
        except ValueError:
            return False


def _parse_param(raw: object) -> _Param:
    if not isinstance(raw, dict):
        raise ValueError("param must be an object")
    if raw.get("kind") == "rover":
        return _Param(kind="rover")
    if "enum" in raw:
        values = raw["enum"]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("enum must be a list of strings")
        if len(values) > ROUTES_MAX_ENUM:
            raise ValueError(f"enum has more than ROUTES_MAX_ENUM={ROUTES_MAX_ENUM} values")
        if any(len(v) > _MAX_PARAM_LENGTH for v in values):
            raise ValueError(f"enum value is longer than _MAX_PARAM_LENGTH={_MAX_PARAM_LENGTH}")
        return _Param(enum=frozenset(values))
    pattern, maximum = raw.get("pattern"), raw.get("max")
    if not isinstance(pattern, str):
        raise ValueError("param needs kind, enum or pattern")
    if maximum is not None and not _is_plain_int(maximum):
        raise ValueError("max must be an integer")
    if len(pattern) > ROUTES_MAX_PATTERN_LENGTH:
        raise ValueError(
            f"pattern is longer than ROUTES_MAX_PATTERN_LENGTH={ROUTES_MAX_PATTERN_LENGTH}"
        )
    if maximum is not None and not 0 <= maximum <= ROUTES_MAX_INT:
        raise ValueError(f"max is outside 0..ROUTES_MAX_INT={ROUTES_MAX_INT}")
    return _Param(pattern=re.compile(pattern, re.ASCII), maximum=maximum)


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class RouteTable:
    """Interface routes from the build's ``routes.json`` (see docs/proposals/site-404.md)."""

    def __init__(self, routes: list[list[str]], params: dict[str, _Param]) -> None:
        self._routes = routes
        self._params = params

    def matches(self, path: str) -> bool:
        parts = _split_path(path)
        return any(self._match(template, parts) for template in self._routes)

    def _match(self, template: list[str], parts: list[str]) -> bool:
        if len(template) != len(parts):
            return False
        for expected, actual in zip(template, parts, strict=True):
            if expected.startswith("{"):
                if not self._params[expected[1:-1]].accepts(actual):
                    return False
            elif expected != actual:
                return False
        return True


def _parse_table(data: object) -> RouteTable:
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not _is_plain_int(version) or version != 1:
        raise ValueError("unsupported routes.json version")
    routes, raw_params = data.get("routes"), data.get("params", {})
    if not isinstance(routes, list) or not isinstance(raw_params, dict):
        raise ValueError("routes and params have the wrong shape")
    if len(routes) > ROUTES_MAX_COUNT:
        raise ValueError(f"more than ROUTES_MAX_COUNT={ROUTES_MAX_COUNT} routes")
    if len(raw_params) > ROUTES_MAX_PARAMS:
        raise ValueError(f"more than ROUTES_MAX_PARAMS={ROUTES_MAX_PARAMS} params")
    if any(len(name) > _MAX_PARAM_LENGTH for name in raw_params):
        raise ValueError(f"param name is longer than _MAX_PARAM_LENGTH={_MAX_PARAM_LENGTH}")
    params = {name: _parse_param(raw) for name, raw in raw_params.items()}
    templates: list[list[str]] = []
    for route in routes:
        if not isinstance(route, str) or not route.startswith("/"):
            raise ValueError("route must be a string starting with /")
        if len(route) > ROUTES_MAX_ROUTE_LENGTH:
            raise ValueError(
                f"route is longer than ROUTES_MAX_ROUTE_LENGTH={ROUTES_MAX_ROUTE_LENGTH}"
            )
        template = [p for p in route.split("/") if p]
        if len(template) > ROUTES_MAX_SEGMENTS:
            raise ValueError(f"route has more than ROUTES_MAX_SEGMENTS={ROUTES_MAX_SEGMENTS} parts")
        for part in template:
            if part.startswith("{") and (not part.endswith("}") or part[1:-1] not in params):
                raise ValueError(f"unknown parameter in route {route}")
        templates.append(template)
    return RouteTable(templates, params)


_RoutesKey = tuple[str, int | None, int | None]


def _mtime(real: str, name: str) -> int | None:
    try:
        return os.stat(os.path.join(real, name)).st_mtime_ns
    except OSError:
        return None


def _routes_key(real: str) -> _RoutesKey:
    """Cache key of a build: its real path and the mtimes of ``routes.json`` and ``seo.json``."""
    return real, _mtime(real, ROUTES_NAME), _mtime(real, SEO_NAME)


def load_route_table(dist_dir: Path) -> tuple[RouteTable | None, bool, Exception | None]:
    """Blocking: the table from ``dist_dir/routes.json``, whether the result may be cached and
    the error (if any).

    None means the file is missing, broken or of an unknown version: the build then answers
    200 on any path. A read error other than "missing" is reported as not cacheable.
    """
    cacheable = True
    try:
        with open(dist_dir / ROUTES_NAME, "rb") as handle:
            raw = handle.read(ROUTES_MAX_BYTES + 1)
        if len(raw) > ROUTES_MAX_BYTES:
            raise ValueError(f"routes.json is larger than ROUTES_MAX_BYTES={ROUTES_MAX_BYTES}")
        data = json.loads(raw.decode("utf-8"))
        return _parse_table(data), True, None
    except FileNotFoundError as exc:
        error: Exception = exc
    except OSError as exc:
        error, cacheable = exc, False
    except (ValueError, re.error, RecursionError) as exc:
        error = exc
    return None, cacheable, error


def _request_path(scope: Scope) -> str:
    """The path as the browser sent it (still percent-encoded), as ``matchRoute`` sees it."""
    raw = scope.get("raw_path")
    if isinstance(raw, bytes):
        return raw.split(b"?", 1)[0].decode("latin-1")
    return str(scope["path"])


@dataclass(frozen=True)
class _Build:
    key: _RoutesKey
    table: RouteTable | None
    seo: dict[str, object] | None
    # False: seo.json could not be read this time; ``seo`` says nothing about the build.
    seo_readable: bool = True


class FrontendFallback:
    """ASGI app used as the router's ``default`` (see the module docstring).

    The build directory may be a symlink that is switched to a new build: its real path is
    looked up per request (one cheap syscall), and the route table and page texts are reloaded
    when it changes. ``index.html`` and files are read per request as before.

    ``state`` is the application state: ``session_factory``, ``site_base_url`` and
    ``site_rover_cache``.
    """

    def __init__(self, dist_dir: Path, fallback: ASGIApp, state: State) -> None:
        self._dist_link = dist_dir
        self._fallback = fallback
        self._state = state
        self._loaded: _Build | None = None
        self._index_cache: tuple[tuple[str, int, int], bytes, str] | None = None
        self._gone_warned: set[str] = set()
        self._warned_keys: set[_RoutesKey] = set()
        self._plain_warned: set[_RoutesKey] = set()
        self._data_logged = float("-inf")
        # Lookups not finished yet, the ones no page waits for included.
        self._lookups: set[asyncio.Task[PageFacts]] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = await self._respond(scope) if scope["type"] == "http" else None
        if response is None:
            await self._fallback(scope, receive, send)
            return
        await response(scope, receive, send)

    def _locate(self) -> tuple[str, _RoutesKey]:
        real = os.path.realpath(self._dist_link)
        return real, _routes_key(real)

    async def _build(self) -> tuple[Path, _Build]:
        # One realpath and two stats per request: cheap, follow a switched symlink and an
        # in-place rebuild; the files are read only when the key changes.
        real, key = self._locate()
        loaded = self._loaded
        if loaded is not None and loaded.key == key:
            return Path(real), loaded
        table, table_ok, table_error = await anyio.to_thread.run_sync(load_route_table, Path(real))
        seo, seo_ok, seo_error = await anyio.to_thread.run_sync(load_seo, Path(real))
        if key not in self._warned_keys:
            self._warned_keys.add(key)
            if table_error is not None:
                logger.warning(
                    "No usable %s in %s (%s): every interface path gets 200",
                    ROUTES_NAME,
                    real,
                    table_error,
                )
            if seo_error is not None:
                warn_no_seo(real, seo_error)
        loaded = _Build(key, table, seo, seo_ok)
        # A transient read error is not cached: retried on the next request.
        self._loaded = loaded if table_ok and seo_ok else None
        return Path(real), loaded

    async def seo(self) -> tuple[object, dict[str, object] | None, bool]:
        """The current build's key, page texts and whether they could be read (sitemap)."""
        _, build = await self._build()
        return build.key, build.seo, build.seo_readable

    async def _respond(self, scope: Scope) -> Response | None:
        path: str = scope["path"]
        if scope["method"] not in _METHODS or is_reserved(path):
            return None
        dist, build = await self._build()
        if path.startswith(ASSETS_PREFIX):
            relative = path[len(ASSETS_PREFIX) :]
            return await _serve(scope, dist, relative, ASSETS_CACHE_CONTROL, "assets")
        top_level = path.lstrip("/")
        # Case-insensitive: on Windows /INDEX.HTML is the same file as index.html.
        if top_level and "/" not in top_level and top_level.lower() != INDEX_NAME:
            response = await _serve(scope, dist, top_level, STATIC_CACHE_CONTROL)
            if response is not None:
                return response
        request_path = _request_path(scope)
        known = build.table is None or build.table.matches(request_path)
        index = await self._index(dist)
        if index is None:
            if str(dist) not in self._gone_warned:
                self._gone_warned.add(str(dist))
                logger.warning("Web interface index.html is gone from %s", dist)
            return None
        body, etag = index
        page = await self._page(scope, build, request_path, known, body)
        return _build_response(
            scope,
            dist / INDEX_NAME,
            body if page is None else page,
            INDEX_CACHE_CONTROL,
            200 if known else 404,
            etag if page is None else None,
        )

    async def _page(
        self, scope: Scope, build: _Build, path: str, known: bool, template: bytes
    ) -> bytes | None:
        """``index.html`` filled in for the request, or None to send it as it is."""
        if build.seo is None:
            return None
        base: str | None = self._state.site_base_url
        head, rover = NOT_FOUND_HEAD, None
        if known:
            found = await self._head(scope, build.seo, path, base)
            if found is None:
                return None
            head, rover = found
        page = render_page(template, head, base, rover)
        if page is None and build.key not in self._plain_warned:
            self._plain_warned.add(build.key)
            warn_no_markers()
        return page

    async def _head(
        self, scope: Scope, seo: dict[str, object], path: str, base: str | None
    ) -> tuple[PageHead, tuple[str, str] | None] | None:
        matched = match_page(seo, path)
        if matched is None:
            return None
        key, params = matched
        query = scope.get("query_string", b"").decode("latin-1")
        facts: dict[str, object] = {}
        if needs_facts(seo, path):
            # A sol is in the query of the rover's page or in the path (conditions).
            raw_sol = query_sol(query) if key == "/rovers/{rover}" else params.get("sol")
            photo = params.get("photo_id")
            found = await self._facts(
                params.get("rover"),
                parse_sol(raw_sol) if raw_sol is not None else None,
                int(photo) if photo else None,
            )
            if found is None:
                return None
            facts = found.as_mapping()
        head = resolve_head(seo, path, query, facts, base)
        slug, name = facts.get("rover"), facts.get("rover_name")
        return head, (str(slug), str(name)) if slug and name else None

    async def _facts(
        self, rover: str | None, sol: int | None, photo_id: int | None
    ) -> PageFacts | None:
        """Page data within the time budget; if the database cannot give it in time, what the
        last rover list tells (pages without a sol or a photo) or None."""
        found = await self._lookup(rover, sol, photo_id)
        if found is None and sol is None and photo_id is None:
            return cached_page_facts(self._state.site_rover_cache, rover)
        return found

    async def _lookup(
        self, rover: str | None, sol: int | None, photo_id: int | None
    ) -> PageFacts | None:
        if len(self._lookups) >= PAGE_DATA_LOOKUPS:
            self._log_data_failure("busy")
            return None
        task = asyncio.create_task(self._load(rover, sol, photo_id))
        self._lookups.add(task)
        task.add_done_callback(self._finished)
        # Not awaited after a timeout: closing a hung connection must not delay the page.
        done, _ = await asyncio.wait({task}, timeout=PAGE_DATA_BUDGET_SECONDS)
        if not done:
            task.cancel()
            self._log_data_failure("timeout")
            return None
        error = task.exception()
        if error is not None:
            self._log_data_failure(type(error).__name__)
            return None
        return task.result()

    async def _load(self, rover: str | None, sol: int | None, photo_id: int | None) -> PageFacts:
        session = self._state.session_factory()
        try:
            return await get_page_facts(
                session,
                self._state.site_rover_cache,
                rover=rover,
                sol=sol,
                photo_id=photo_id,
            )
        finally:
            # The task ends (and frees its place) only when the connection is given back.
            closing = asyncio.ensure_future(session.close())
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                await closing
                raise

    def _finished(self, task: asyncio.Task[PageFacts]) -> None:
        self._lookups.discard(task)
        if not task.cancelled():
            # Retrieved: nobody else reads the error of an abandoned lookup.
            task.exception()

    def _log_data_failure(self, reason: str) -> None:
        now = time.monotonic()
        if now - self._data_logged >= _DATA_LOG_SECONDS:
            self._data_logged = now
            logger.warning("No page data (%s): pages are served as they are", reason)

    async def _index(self, dist: Path) -> tuple[bytes, str] | None:
        """``index.html`` bytes and ETag; re-read only when (real dir, mtime, size) changes."""
        try:
            stat = os.stat(dist / INDEX_NAME)
        except OSError:
            return None
        key = (str(dist), stat.st_mtime_ns, stat.st_size)
        cached = self._index_cache
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        found = await anyio.to_thread.run_sync(_read_file, dist, INDEX_NAME)
        if found is None:
            return None
        etag = _etag(found[1])
        self._index_cache = (key, found[1], etag)
        return found[1], etag


def has_frontend(dist_dir: Path) -> bool:
    return (dist_dir / INDEX_NAME).is_file()


def mount_frontend(app: FastAPI, dist_dir: Path) -> bool:
    """Serve the build in ``dist_dir`` at ``/``; False (and one log line) if there is none."""
    if not has_frontend(dist_dir):
        logger.info("Web interface build not found in %s: / serves the developer page", dist_dir)
        return False
    app.state.frontend = FrontendFallback(dist_dir, app.router.default, app.state)
    app.router.default = app.state.frontend
    logger.info("Serving the web interface from %s", dist_dir)
    return True
