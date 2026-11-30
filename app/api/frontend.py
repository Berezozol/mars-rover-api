"""Serving the Sol Index web interface build (docs/API.md, "Веб-интерфейс Sol Index").

``mount_frontend(app, dist_dir)`` hooks into the router's *not found* handler, so every real
route (API, health, docs, ``/developers``) keeps priority and keeps its own 405s. A request
that matches no route gets, in this order:

- ``/assets/<file>`` -> the build file (immutable cache) or the usual 404;
- a top-level file of ``dist`` (``favicon.svg``, ``robots.txt``) -> the file (1 hour);
- GET/HEAD of any other path outside the reserved prefixes -> ``index.html`` (no-cache), 200 if
  the path matches a route of the build's ``routes.json`` (or the build has none), else 404;
- anything else (reserved prefixes such as unknown ``/api/...``, other methods, websockets)
  -> the router's original not-found handler: the JSON 404 of the path's API version.

Other methods on interface paths therefore get that JSON 404 (not 405). The middleware stack
is unchanged: caching/rate limiting only touch API prefixes, GZip compresses text types.
"""

import hashlib
import json
import logging
import mimetypes
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import anyio
from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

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
        return _Param(enum=frozenset(values))
    pattern, maximum = raw.get("pattern"), raw.get("max")
    if not isinstance(pattern, str) or not (maximum is None or isinstance(maximum, int)):
        raise ValueError("param needs kind, enum or pattern")
    return _Param(pattern=re.compile(pattern, re.ASCII), maximum=maximum)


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
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("unsupported routes.json version")
    routes, raw_params = data.get("routes"), data.get("params", {})
    if not isinstance(routes, list) or not isinstance(raw_params, dict):
        raise ValueError("routes and params have the wrong shape")
    params = {str(name): _parse_param(raw) for name, raw in raw_params.items()}
    templates: list[list[str]] = []
    for route in routes:
        if not isinstance(route, str) or not route.startswith("/"):
            raise ValueError("route must be a string starting with /")
        template = [p for p in route.split("/") if p]
        for part in template:
            if part.startswith("{") and (not part.endswith("}") or part[1:-1] not in params):
                raise ValueError(f"unknown parameter in route {route}")
        templates.append(template)
    return RouteTable(templates, params)


_RoutesKey = tuple[str, int | None]


def _routes_key(real: str) -> _RoutesKey:
    """Cache key of a build: its real path and the mtime of ``routes.json`` (None if absent)."""
    try:
        return real, os.stat(os.path.join(real, ROUTES_NAME)).st_mtime_ns
    except OSError:
        return real, None


def load_route_table(dist_dir: Path) -> tuple[RouteTable | None, bool, Exception | None]:
    """Blocking: the table from ``dist_dir/routes.json``, whether the result may be cached and
    the error (if any).

    None means the file is missing, broken or of an unknown version: the build then answers
    200 on any path. A read error other than "missing" is reported as not cacheable.
    """
    cacheable = True
    try:
        data = json.loads((dist_dir / ROUTES_NAME).read_text(encoding="utf-8"))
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


class FrontendFallback:
    """ASGI app used as the router's ``default`` (see the module docstring).

    The build directory may be a symlink that is switched to a new build: its real path is
    looked up per request (one cheap syscall), and the route table is reloaded when it changes.
    ``index.html`` and files are read per request as before.
    """

    def __init__(self, dist_dir: Path, fallback: ASGIApp) -> None:
        self._dist_link = dist_dir
        self._fallback = fallback
        self._loaded: tuple[_RoutesKey, RouteTable | None] | None = None
        self._index_cache: tuple[tuple[str, int, int], bytes, str] | None = None
        self._gone_warned: set[str] = set()
        self._warned_keys: set[_RoutesKey] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = await self._respond(scope) if scope["type"] == "http" else None
        if response is None:
            await self._fallback(scope, receive, send)
            return
        await response(scope, receive, send)

    def _locate(self) -> tuple[str, _RoutesKey]:
        real = os.path.realpath(self._dist_link)
        return real, _routes_key(real)

    async def _build(self) -> tuple[Path, RouteTable | None]:
        # One realpath and one stat per request: cheap, follow a switched symlink and an
        # in-place rebuild; routes.json is read only when the key changes.
        real, key = self._locate()
        loaded = self._loaded
        if loaded is None or loaded[0] != key:
            table, cacheable, error = await anyio.to_thread.run_sync(load_route_table, Path(real))
            if error is not None and key not in self._warned_keys:
                self._warned_keys.add(key)
                logger.warning(
                    "No usable %s in %s (%s): every interface path gets 200",
                    ROUTES_NAME,
                    real,
                    error,
                )
            loaded = (key, table)
            # A transient read error is not cached: retried on the next request.
            self._loaded = loaded if cacheable else None
        return Path(real), loaded[1]

    async def _respond(self, scope: Scope) -> Response | None:
        path: str = scope["path"]
        if scope["method"] not in _METHODS or is_reserved(path):
            return None
        dist, table = await self._build()
        if path.startswith(ASSETS_PREFIX):
            relative = path[len(ASSETS_PREFIX) :]
            return await _serve(scope, dist, relative, ASSETS_CACHE_CONTROL, "assets")
        top_level = path.lstrip("/")
        # Case-insensitive: on Windows /INDEX.HTML is the same file as index.html.
        if top_level and "/" not in top_level and top_level.lower() != INDEX_NAME:
            response = await _serve(scope, dist, top_level, STATIC_CACHE_CONTROL)
            if response is not None:
                return response
        known = table is None or table.matches(_request_path(scope))
        index = await self._index(dist)
        if index is None:
            if str(dist) not in self._gone_warned:
                self._gone_warned.add(str(dist))
                logger.warning("Web interface index.html is gone from %s", dist)
            return None
        body, etag = index
        return _build_response(
            scope, dist / INDEX_NAME, body, INDEX_CACHE_CONTROL, 200 if known else 404, etag
        )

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
    app.router.default = FrontendFallback(dist_dir, app.router.default)
    logger.info("Serving the web interface from %s", dist_dir)
    return True
