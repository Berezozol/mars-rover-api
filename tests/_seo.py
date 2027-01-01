"""Helpers of the search-visibility tests (docs/proposals/search-visibility.md, release 1).

A stub interface build with `seo.json` (taken from the shared `tests/fixtures/seo/cases.json`),
`routes.json` and the `<!--seo:...-->` markers; an HTML reader built on `html.parser`; seeding.
"""

import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.repositories.photos import recompute_sol_summaries, upsert_photos
from app.repositories.rovers import refresh_rover_stats
from tests._site_build import ROUTES_JSON, client_for, dispose, make_app
from tests.conftest import build_record

CASES_PATH = Path(__file__).parent / "fixtures" / "seo" / "cases.json"
CASES: dict[str, Any] = json.loads(CASES_PATH.read_text(encoding="utf-8"))
SEO: dict[str, Any] = CASES["seo"]
BASE: str = CASES["base"]
NOINDEX = "noindex, follow"
ROVERS = ("curiosity", "perseverance", "opportunity", "spirit", "ingenuity")
SEO_ROUTES = {**ROUTES_JSON, "routes": [*ROUTES_JSON["routes"], "/mars"]}  # type: ignore[misc]

INDEX_HTML = (
    '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    "<!--seo:head-->\n<title>Sol Index</title>\n"
    '<meta name="description" content="Fallback description">\n<!--/seo:head-->\n'
    '<script>var theme = "light";</script>\n</head>\n<body>\n'
    '<div id="app"><!--seo:body--></div>\n'
    '<script type="module" src="/assets/x.js"></script>\n</body>\n</html>\n'
)

# The pages of AC-1; "{photo}" is the id of the seeded Curiosity photo.
AC1_PATHS = [
    "/",
    *(f"/rovers/{rover}" for rover in ROVERS),
    "/rovers/curiosity?sol=1000",
    "/photos/{photo}",
    "/rovers/curiosity/map",
    "/rovers/perseverance/samples",
    "/mars",
    "/data/weather",
]


def write_seo_build(
    root: Path, *, seo: str | None = json.dumps(SEO), index_html: str = INDEX_HTML
) -> Path:
    """``seo``: the text of seo.json, or None for a build without the file."""
    (root / "assets").mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_bytes(index_html.encode("utf-8"))
    (root / "assets" / "x.js").write_bytes(b"console.log('x');\n")
    (root / "routes.json").write_text(json.dumps(SEO_ROUTES), encoding="utf-8")
    (root / "og.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    if seo is not None:
        (root / "seo.json").write_text(seo, encoding="utf-8")
    return root


class FakeClock:
    """Replaces the ``clock`` of a cache: time moves only by ``advance``."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Site:
    app: FastAPI
    client: httpx.AsyncClient
    dist: Path


@asynccontextmanager
async def open_site(
    settings: Settings,
    tmp_path: Path,
    *,
    name: str = "dist",
    seo: str | None = json.dumps(SEO),
    index_html: str = INDEX_HTML,
    **overrides: Any,
) -> AsyncIterator[Site]:
    dist = write_seo_build(tmp_path / name, seo=seo, index_html=index_html)
    values = {"site_base_url": BASE, **overrides}
    application = make_app(settings.model_copy(update=values), dist, tmp_path / f"{name}-mer")
    try:
        async with client_for(application) as client:
            yield Site(application, client, dist)
    finally:
        await dispose(application)


# --- HTML ---------------------------------------------------------------------------------

_VOID = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"]
)


@dataclass
class Html:
    lang: str | None = None
    titles: list[str] = field(default_factory=list)
    metas: list[tuple[str, str]] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)
    scripts: list[tuple[dict[str, str], str]] = field(default_factory=list)
    h1: list[str] = field(default_factory=list)
    app_links: list[str] = field(default_factory=list)
    app_text: str = ""

    def meta(self, key: str) -> list[str]:
        return [content for name, content in self.metas if name == key]

    def one(self, key: str) -> str:
        values = self.meta(key)
        assert len(values) == 1, f"expected one meta {key!r}, got {values}"
        return values[0]

    @property
    def title(self) -> str:
        assert len(self.titles) == 1, f"expected one <title>, got {self.titles}"
        return self.titles[0]

    @property
    def canonicals(self) -> list[str]:
        return [a["href"] for a in self.links if a.get("rel") == "canonical"]

    @property
    def robots(self) -> str | None:
        values = self.meta("robots")
        assert len(values) <= 1, values
        return values[0] if values else None

    def json_ld(self) -> list[Any]:
        return [
            json.loads(body)
            for attrs, body in self.scripts
            if attrs.get("type") == "application/ld+json"
        ]


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.page = Html()
        self._stack: list[tuple[str, dict[str, str]]] = []
        self._buffer: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "html":
            self.page.lang = values.get("lang")
        elif tag == "meta":
            key = values.get("name") or values.get("property")
            if key:
                self.page.metas.append((key, values.get("content", "")))
        elif tag == "link":
            self.page.links.append(values)
        elif tag == "a" and "href" in values and self._in_app():
            self.page.app_links.append(values["href"])
        if tag in ("title", "h1", "script"):
            self._buffer[tag] = []
        if tag not in _VOID:
            self._stack.append((tag, values))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                attrs = self._stack[index][1]
                del self._stack[index:]
                break
        else:
            return
        if tag not in self._buffer:
            return
        content = "".join(self._buffer.pop(tag))
        if tag == "title":
            self.page.titles.append(content)
        elif tag == "h1":
            self.page.h1.append(content.strip())
        else:
            self.page.scripts.append((attrs, content))

    def handle_data(self, data: str) -> None:
        for parts in self._buffer.values():
            parts.append(data)
        if self._in_app() and "script" not in self._buffer:
            self.page.app_text += data

    def _in_app(self) -> bool:
        return any(attrs.get("id") == "app" for _, attrs in self._stack)


def read_html(markup: str) -> Html:
    reader = _Reader()
    reader.feed(markup)
    reader.close()
    return reader.page


# --- XML ----------------------------------------------------------------------------------

SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def read_sitemap(content: bytes, root_tag: str) -> list[tuple[str, str | None]]:
    """``(loc, lastmod)`` of a ``urlset`` or ``sitemapindex``; fails on invalid XML."""
    root = ElementTree.fromstring(content)
    assert root.tag == SITEMAP_NS + root_tag, root.tag
    entries = []
    for item in root:
        loc = item.findtext(SITEMAP_NS + "loc")
        assert loc, "entry without <loc>"
        entries.append((loc, item.findtext(SITEMAP_NS + "lastmod")))
    return entries


def local(url: str) -> str:
    assert url.startswith(BASE + "/"), url
    return url[len(BASE) :]


# --- data ---------------------------------------------------------------------------------


async def seed_photos(
    factory: async_sessionmaker[AsyncSession],
    rover: str,
    sols: Iterable[int],
    *,
    mark_new: bool = False,
    prefix: str = "seo",
    **fields: Any,
) -> None:
    records = []
    for sol in sols:
        values: dict[str, Any] = {
            "source_id": f"{prefix}-{rover}-{sol}",
            "sol": sol,
            "taken_at": datetime(2020, 1, 1, 12, 0, tzinfo=UTC),
            "earth_date": date(2020, 1, 1),
        }
        values.update(fields)
        records.append(build_record(**values))
    async with factory() as session:
        await upsert_photos(session, rover, records, mark_new=mark_new)
        await recompute_sol_summaries(session, rover, {record.sol for record in records})
        await refresh_rover_stats(session, rover)
        await session.commit()


async def seed_all_rovers(factory: async_sessionmaker[AsyncSession]) -> int:
    """Curiosity sols 100 and 1000, one photo of every other rover; the first photo's id."""
    await seed_photos(factory, "curiosity", [100, 1000])
    for rover in ROVERS[1:]:
        await seed_photos(factory, rover, [10])
    async with factory() as session:
        value = await session.scalar(
            text("SELECT id FROM photos WHERE source_id = 'seo-curiosity-100'")
        )
    assert value is not None
    return int(value)
