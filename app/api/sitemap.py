"""``/robots.txt``, ``/sitemap.xml`` and ``/sitemaps/{name}.xml`` (docs/API.md).

The files are built together, kept in memory for an hour and shared by concurrent requests.
"""

import asyncio
import gzip
import hashlib
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response
from starlette.exceptions import HTTPException

from app.services.site_pages import SitemapSol, list_sitemap_sols
from app.services.v2 import ROVER_SLUGS

logger = logging.getLogger(__name__)

SITEMAP_MAX_URLS = 50_000
SITEMAP_TTL_SECONDS = 3600.0
RETRY_AFTER_SECONDS = 60
BUILD_TIMEOUT_SECONDS = 12.0
_LOG_SECONDS = 60.0
# Files shorter than this are not compressed, as by the GZip middleware.
_GZIP_MINIMUM_SIZE = 1000
CACHE_CONTROL = "public, max-age=3600"
XML_TYPE = "application/xml"

_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
_NAME = re.compile(rf"pages|sols-(?:{'|'.join(ROVER_SLUGS)})(?:-[1-9][0-9]{{0,4}})?")
_INDEX = ""
_METHODS = ["GET", "HEAD"]

router = APIRouter()

Files = dict[str, bytes]


def _document(tag: str, entry: str, items: Sequence[tuple[str, datetime | None]]) -> bytes:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f'<{tag} xmlns="{_NAMESPACE}">']
    for url, lastmod in items:
        modified = ""
        if lastmod is not None:
            modified = f"<lastmod>{lastmod.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}</lastmod>"
        lines.append(f"<{entry}><loc>{escape(url)}</loc>{modified}</{entry}>")
    lines.append(f"</{tag}>\n")
    return "\n".join(lines).encode()


def _page_paths(seo: dict[str, object] | None, rovers: Sequence[str]) -> list[str]:
    """Indexable interface pages of ``seo.json`` marked for the sitemap."""
    pages = seo.get("pages") if seo is not None else None
    if not isinstance(pages, dict):
        return []
    paths: dict[str, None] = {}
    for key, page in pages.items():
        wanted = page.get("sitemap", False)
        if "?" in key or wanted is False or page.get("index", True) is False:
            continue
        expanded = [key]
        if "{rover}" in key:
            allowed = rovers if wanted is True else [r for r in rovers if r in wanted]
            content = page.get("rovers")
            if content is not None:
                allowed = [r for r in allowed if r in content]
            expanded = [key.replace("{rover}", rover) for rover in allowed]
        paths.update((path, None) for path in expanded if "{" not in path)
    return list(paths)


def build_files(
    base: str, seo: dict[str, object] | None, sols: dict[str, list[SitemapSol]]
) -> Files:
    """Every sitemap file by name (without ``.xml``); the index is stored under ``""``."""
    files: Files = {}
    paths = _page_paths(seo, list(sols))
    if paths:
        files["pages"] = _document("urlset", "url", [(base + path, None) for path in paths])
    for rover, entries in sols.items():
        for start in range(0, len(entries), SITEMAP_MAX_URLS):
            number = start // SITEMAP_MAX_URLS + 1
            name = f"sols-{rover}" + (f"-{number}" if number > 1 else "")
            urls = [
                (f"{base}/rovers/{rover}?sol={entry.sol}", entry.lastmod)
                for entry in entries[start : start + SITEMAP_MAX_URLS]
            ]
            files[name] = _document("urlset", "url", urls)
    index = [(f"{base}/sitemaps/{name}.xml", None) for name in files]
    files[_INDEX] = _document("sitemapindex", "sitemap", index)
    return files


@dataclass(frozen=True)
class _File:
    body: bytes
    etag: str
    # Compressed once per build; None for a file too small to compress.
    gzipped: bytes | None


def _etag(body: bytes) -> str:
    return f'"{hashlib.sha256(body).hexdigest()[:32]}"'


def _pack(body: bytes) -> _File:
    gzipped = None
    if len(body) >= _GZIP_MINIMUM_SIZE:
        gzipped = gzip.compress(body, mtime=0)
    return _File(body, _etag(body), gzipped)


def _pack_files(
    base: str, seo: dict[str, object] | None, sols: dict[str, list[SitemapSol]]
) -> dict[str, _File]:
    return {name: _pack(body) for name, body in build_files(base, seo, sols).items()}


@dataclass(frozen=True)
class _Copy:
    files: dict[str, _File]
    key: object
    expires: float


class SitemapCache:
    """The built files (``ttl``, ``clock``, ``clear()`` for tests)."""

    def __init__(
        self, ttl: float = SITEMAP_TTL_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.ttl = ttl
        self.clock = clock
        self._copy: _Copy | None = None
        self._task: asyncio.Task[dict[str, _File] | None] | None = None
        self._retry_at = float("-inf")
        self._logged = float("-inf")
        # Timed out builds still unwinding.
        self._abandoned: set[asyncio.Task[dict[str, _File]]] = set()

    def clear(self) -> None:
        self._copy = None
        self._retry_at = float("-inf")

    async def get(self, request: Request, base: str) -> dict[str, _File] | None:
        """The current files; an expired copy while a new one is built; None if there are
        none."""
        frontend = request.app.state.frontend
        key, seo, readable = await frontend.seo() if frontend is not None else (None, None, True)
        copy, now = self._copy, self.clock()
        if copy is not None and copy.key == key and now < copy.expires:
            return copy.files
        if self._task is None or self._task.done():
            if now < self._retry_at:
                return None if copy is None else copy.files
            self._task = asyncio.create_task(self._refresh(request, base, seo, key, readable))
        if copy is not None and now >= copy.expires:
            return copy.files
        # A client that goes away must not cancel the build others are waiting for.
        return await asyncio.shield(self._task)

    async def _refresh(
        self,
        request: Request,
        base: str,
        seo: dict[str, object] | None,
        key: object,
        readable: bool,
    ) -> dict[str, _File] | None:
        """A new copy within the time limit; the old files (or None) if that fails."""
        if not readable:
            # Not cached: it would say that the interface has no pages.
            return self._failed("seo.json is unreadable")
        build = asyncio.create_task(self._build(request, base, seo))
        done, _ = await asyncio.wait({build}, timeout=BUILD_TIMEOUT_SECONDS)
        if not done:
            build.cancel()
            self._abandoned.add(build)
            build.add_done_callback(self._forget)
            return self._failed("timeout")
        error = build.exception()
        if error is not None:
            # The type only: a database error message carries the statement and parameters.
            return self._failed(type(error).__name__)
        self._copy = _Copy(build.result(), key, self.clock() + self.ttl)
        return self._copy.files

    async def _build(
        self, request: Request, base: str, seo: dict[str, object] | None
    ) -> dict[str, _File]:
        async with request.app.state.session_factory() as session:
            sols = await list_sitemap_sols(session)
        return await asyncio.to_thread(_pack_files, base, seo, sols)

    def _forget(self, build: asyncio.Task[dict[str, _File]]) -> None:
        self._abandoned.discard(build)
        if not build.cancelled():
            build.exception()

    def _failed(self, reason: str) -> dict[str, _File] | None:
        now = self.clock()
        self._retry_at = now + RETRY_AFTER_SECONDS
        if now - self._logged >= _LOG_SECONDS:
            self._logged = now
            logger.warning("Sitemap build failed: %s", reason)
        return None if self._copy is None else self._copy.files


def _respond(request: Request, file: _File, media_type: str, *, etag: bool = False) -> Response:
    headers = {"Cache-Control": CACHE_CONTROL}
    if etag:
        headers["ETag"] = file.etag
        sent = request.headers.getlist("if-none-match")
        if any(c.strip() in ("*", file.etag) for value in sent for c in value.split(",")):
            return Response(status_code=304, headers=headers)
    body = file.body
    # The same test as the GZip middleware, which leaves an encoded response alone.
    if file.gzipped is not None and "gzip" in request.headers.get("accept-encoding", ""):
        body = file.gzipped
        headers |= {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
    response = Response(body, media_type=media_type, headers=headers)
    if request.method == "HEAD":
        # Same headers as GET (Content-Length included), no body.
        response.body = b""
    return response


async def _sitemap(request: Request, name: str) -> Response:
    base: str | None = request.app.state.site_base_url
    if base is None:
        raise HTTPException(status_code=404)
    files = await request.app.state.sitemap_cache.get(request, base)
    if files is None:
        return Response(
            "Service unavailable\n",
            status_code=503,
            media_type="text/plain",
            headers={"Retry-After": str(RETRY_AFTER_SECONDS), "Cache-Control": "no-store"},
        )
    file = files.get(name)
    if file is None:
        raise HTTPException(status_code=404)
    return _respond(request, file, XML_TYPE, etag=True)


async def robots(request: Request) -> Response:
    base: str | None = request.app.state.site_base_url
    text = "User-agent: *\nAllow: /\n"
    if base is not None:
        text += f"\nSitemap: {base}/sitemap.xml\n"
    file = _File(text.encode(), "", None)
    return _respond(request, file, "text/plain; charset=utf-8")


async def sitemap_index(request: Request) -> Response:
    return await _sitemap(request, _INDEX)


async def sitemap_file(request: Request, name: str) -> Response:
    if _NAME.fullmatch(name) is None:
        raise HTTPException(status_code=404)
    return await _sitemap(request, name)


router.add_api_route("/robots.txt", robots, methods=_METHODS, include_in_schema=False)
router.add_api_route("/sitemap.xml", sitemap_index, methods=_METHODS, include_in_schema=False)
router.add_api_route(
    "/sitemaps/{name}.xml", sitemap_file, methods=_METHODS, include_in_schema=False
)
