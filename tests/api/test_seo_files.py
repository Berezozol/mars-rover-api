"""robots.txt, the sitemap and SITE_BASE_URL (search visibility, AC-18 to AC-20, 23, 24)."""

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.main import create_app
from tests._seo import (
    BASE,
    ROVERS,
    Site,
    local,
    open_site,
    read_html,
    read_sitemap,
    seed_all_rovers,
    seed_photos,
)
from tests._site_build import LogCapture

pytestmark = pytest.mark.api

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def site(settings: Settings, tmp_path: Path, clean_db: Factory) -> AsyncIterator[Site]:
    await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as opened:
        yield opened


# --- AC-18: robots.txt ---------------------------------------------------------------------


async def test_ac18_robots_allows_crawling_and_names_the_sitemap(site: Site) -> None:
    """AC-18: text/plain, everything (also /api/) allowed, Sitemap line, 1 hour cache."""
    response = await site.client.get("/robots.txt")
    head = await site.client.head("/robots.txt")
    robots = RobotFileParser()
    robots.parse(response.text.splitlines())

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert robots.site_maps() == [f"{BASE}/sitemap.xml"]
    for path in ("/", "/rovers/curiosity", "/api/v2/rovers", "/photos/1"):
        assert robots.can_fetch("Googlebot", BASE + path), path
    assert (head.status_code, head.content) == (200, b"")
    assert head.headers["content-type"] == response.headers["content-type"]


@pytest.mark.parametrize("path", ["/robots.txt", "/sitemap.xml", "/sitemaps/pages.xml"], ids=str)
async def test_ac18_search_engine_files_are_not_rate_limited(
    settings: Settings, tmp_path: Path, clean_db: Factory, path: str
) -> None:
    """AC-18 / AC-19: the rate limit does not apply (docs/API.md)."""
    async with open_site(
        settings, tmp_path, rate_limit_enabled=True, rate_limit_per_minute=1
    ) as site:
        statuses = [(await site.client.get(path)).status_code for _ in range(4)]

    assert statuses == [200] * 4


# --- AC-19, AC-20: sitemap -----------------------------------------------------------------


async def test_ac19_index_lists_pages_and_sols_of_rovers_with_photos(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-19: application/xml index; only rovers with photos get a sols file."""
    await seed_photos(clean_db, "curiosity", [1])
    await seed_photos(clean_db, "spirit", [2])
    async with open_site(settings, tmp_path) as site:
        response = await site.client.get("/sitemap.xml")
        head = await site.client.head("/sitemap.xml")

    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "application/xml"
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert response.headers.get("etag")
    assert sorted(loc for loc, _ in read_sitemap(response.content, "sitemapindex")) == [
        f"{BASE}/sitemaps/pages.xml",
        f"{BASE}/sitemaps/sols-curiosity.xml",
        f"{BASE}/sitemaps/sols-spirit.xml",
    ]
    assert (head.status_code, head.content) == (200, b"")
    assert head.headers["etag"] == response.headers["etag"]


@pytest.mark.parametrize(
    "path",
    ["/sitemaps/nope.xml", "/sitemaps/sols-foo.xml", "/sitemaps/sols-curiosity-9.xml"],
    ids=["name", "rover", "part"],
)
async def test_ac19_unknown_sitemap_name_is_404(site: Site, path: str) -> None:
    """AC-19: unknown file names are 404."""
    assert (await site.client.get(path)).status_code == 404


async def test_ac19_database_down_is_503_with_retry_after(
    settings: Settings, tmp_path: Path
) -> None:
    """AC-19 (docs/API.md): no database and no cached copy -> 503, robots.txt still 200."""
    url = "postgresql+asyncpg://u:p@127.0.0.1:1/nothing_test"
    async with open_site(settings, tmp_path, database_url=url) as site:
        sitemap = await site.client.get("/sitemap.xml")
        robots = await site.client.get("/robots.txt")

    assert sitemap.status_code == 503
    assert int(sitemap.headers["retry-after"]) > 0
    assert robots.status_code == 200


async def test_ac20_every_sitemap_file_is_valid_and_lists_indexable_pages(site: Site) -> None:
    """AC-20: valid XML within limits, SITE_BASE_URL only, no repeats, every URL indexable."""
    index = await site.client.get("/sitemap.xml")
    files = [loc for loc, _ in read_sitemap(index.content, "sitemapindex")]
    everything: list[str] = []
    for file in files:
        response = await site.client.get(local(file))
        assert response.status_code == 200, file
        assert response.headers["content-type"].split(";")[0] == "application/xml"
        assert len(response.content) <= 50 * 1024 * 1024
        locs = [loc for loc, _ in read_sitemap(response.content, "urlset")]
        assert 0 < len(locs) <= 50_000, file
        everything += locs

    assert len(everything) == len(set(everything))
    assert {
        f"{BASE}/",
        *(f"{BASE}/rovers/{rover}" for rover in ROVERS),
        f"{BASE}/rovers/perseverance/samples",
        f"{BASE}/mars",
        f"{BASE}/rovers/curiosity?sol=100",
        f"{BASE}/rovers/curiosity?sol=1000",
        f"{BASE}/rovers/spirit?sol=10",
    } <= set(everything)
    for absent in ("/status", "/keys", "/photos/1", "/rovers/curiosity/samples"):
        assert BASE + absent not in everything, absent
    for loc in everything:
        response = await site.client.get(local(loc))
        page = read_html(response.text)
        assert response.status_code == 200, loc
        assert page.robots is None or "noindex" not in page.robots, loc
        assert page.canonicals == [loc], loc


# --- AC-23: SITE_BASE_URL ------------------------------------------------------------------


async def test_ac23_without_site_base_url_no_addresses_and_a_startup_warning(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-23: no canonical, og:url or Sitemap line, sitemap 404, warning at startup."""
    with LogCapture("app") as log:
        async with open_site(settings, tmp_path, site_base_url=None) as site:
            startup = [r.getMessage() for r in log.records if r.levelno == logging.WARNING]
            page = read_html((await site.client.get("/rovers/curiosity")).text)
            robots = await site.client.get("/robots.txt")
            sitemaps = [
                (await site.client.get(path)).status_code
                for path in ("/sitemap.xml", "/sitemaps/pages.xml", "/sitemaps/sols-spirit.xml")
            ]

    assert any("SITE_BASE_URL" in message for message in startup), startup
    assert page.canonicals == []
    assert page.meta("og:url") == []
    assert robots.status_code == 200
    assert "sitemap" not in robots.text.lower()
    assert sitemaps == [404, 404, 404]


def test_ac23_site_base_url_env_sets_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-23: the setting is read from SITE_BASE_URL."""
    monkeypatch.setenv("SITE_BASE_URL", BASE)

    assert str(Settings().site_base_url).rstrip("/") == BASE


@pytest.mark.parametrize(
    "value",
    [
        "ftp://x",
        "https://solindex.net/app",
        "solindex.net",
        "https://solindex.net?x=1",
    ],
    ids=["scheme", "path", "no-scheme", "query"],
)
def test_ac23_invalid_site_base_url_stops_the_application(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """AC-23: a wrong value -> the application does not start."""
    monkeypatch.setenv("SITE_BASE_URL", value)

    with pytest.raises(ValueError, match="(?i)site_base_url"):
        create_app(Settings())


# --- AC-24: nothing else changes -----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/rovers",
        "/api/v2/rovers",
        "/api/v2/rovers/curiosity",
        "/health",
        "/docs",
        "/llms.txt",
    ],
    ids=str,
)
async def test_ac24_other_answers_are_unchanged(
    settings: Settings, tmp_path: Path, clean_db: Factory, path: str
) -> None:
    """AC-24: the same answer with and without the search visibility build."""
    await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as new:
        after = await new.client.get(path)
    async with open_site(settings, tmp_path, name="old", seo=None, site_base_url=None) as old:
        before = await old.client.get(path)

    assert (after.status_code, after.content) == (before.status_code, before.content)
    assert after.headers["content-type"] == before.headers["content-type"]


async def test_ac24_openapi_has_no_new_paths(site: Site) -> None:
    """AC-24: robots.txt and the sitemap are not in openapi.json."""
    paths = (await site.client.get("/openapi.json")).json()["paths"]

    assert not [p for p in paths if "robots" in p or "sitemap" in p]


async def test_ac24_developers_differs_only_by_the_canonical_line(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-24: /developers gains exactly one canonical link."""
    async with open_site(settings, tmp_path) as new:
        after = (await new.client.get("/developers")).text
    async with open_site(settings, tmp_path, name="old", site_base_url=None) as old:
        before = (await old.client.get("/developers")).text

    assert read_html(after).canonicals == [f"{BASE}/developers"]
    assert read_html(before).canonicals == []
    assert [line for line in after.splitlines() if 'rel="canonical"' not in line] == (
        before.splitlines()
    )
