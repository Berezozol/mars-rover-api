"""Page head and server text of the web interface (search visibility, AC-1 to AC-10)."""

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from tests._seo import (
    AC1_PATHS,
    BASE,
    INDEX_HTML,
    NOINDEX,
    SEO,
    Site,
    open_site,
    read_html,
    seed_all_rovers,
    seed_photos,
)
from tests._site_build import LogCapture

pytestmark = pytest.mark.api

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def photo_id(clean_db: Factory) -> int:
    return await seed_all_rovers(clean_db)


@pytest.fixture
async def site(settings: Settings, tmp_path: Path, photo_id: int) -> AsyncIterator[Site]:
    async with open_site(settings, tmp_path) as opened:
        yield opened


async def test_ac1_pages_have_own_title_description_h1_and_links(site: Site, photo_id: int) -> None:
    """AC-1: every listed page is 200 with one title, description, h1 and 3+ links in #app."""
    titles: dict[str, str] = {}
    for template in AC1_PATHS:
        path = template.format(photo=photo_id)

        response = await site.client.get(path)
        page = read_html(response.text)

        assert response.status_code == 200, path
        assert page.title.strip(), path
        assert page.one("description").strip(), path
        assert len(page.h1) == 1 and page.h1[0], (path, page.h1)
        assert page.h1[0] in page.app_text, path
        internal = [
            href
            for href in page.app_links
            if (href.startswith("/") and not href.startswith("//")) or href.startswith(BASE + "/")
        ]
        assert len(internal) >= 3, (path, page.app_links)
        titles[path] = page.title
    assert len(set(titles.values())) == len(titles), titles


async def test_ac1_server_text_carries_the_facts_of_the_database(site: Site, photo_id: int) -> None:
    """AC-1: sol and photo pages name the rover, the sol and the photo of the database."""
    sol = read_html((await site.client.get("/rovers/curiosity?sol=1000")).text)
    photo = read_html((await site.client.get(f"/photos/{photo_id}")).text)

    assert "Curiosity photos, sol" in sol.title
    assert "2020-01-01" in sol.title
    assert "Curiosity" in photo.title
    assert f"photo {photo_id}" in photo.title
    assert "NASA/JPL-Caltech" in photo.one("description")


async def test_ac2_pages_have_canonical_open_graph_and_twitter_tags(
    site: Site, photo_id: int
) -> None:
    """AC-2: one absolute canonical from SITE_BASE_URL and all social tags filled."""
    for template in AC1_PATHS:
        path = template.format(photo=photo_id)

        page = read_html((await site.client.get(path)).text)

        assert page.canonicals == [BASE + path], path
        assert page.one("og:url") == BASE + path, path
        for key in ("og:title", "og:description", "og:image:alt", "og:site_name", "twitter:card"):
            assert page.one(key).strip(), (path, key)
        assert page.one("og:image").startswith("https://"), path
        assert page.robots is None or "noindex" not in page.robots, path


async def test_ac2_photo_image_on_a_foreign_host_is_not_published(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-2 / AC-8: og:image passes the media URL filter (ADR-1)."""
    await seed_photos(clean_db, "curiosity", [100], img_full="https://evil.example/x.jpg")
    async with open_site(settings, tmp_path) as site:
        response = await site.client.get("/photos/1")
        page = read_html(response.text)

    assert "evil.example" not in response.text
    assert page.one("og:image").startswith("https://")


@pytest.mark.parametrize("path", ["/", "/rovers/curiosity?sol=1000", "/photos/1", "/nope"], ids=str)
async def test_ac3_host_header_does_not_change_the_body(site: Site, path: str) -> None:
    """AC-3: the bodies are byte-equal for any Host."""
    bodies = {
        (await site.client.get(path, headers={"Host": host})).content
        for host in ("solindex.net", "api.solindex.net", "127.0.0.1:8000", "evil.example")
    }

    assert len(bodies) == 1
    assert b"evil.example" not in next(iter(bodies))


@pytest.mark.parametrize(
    ("path", "canonical"),
    [
        pytest.param("/photos/1?from=%2Frovers%2Fcuriosity", "/photos/1", id="from"),
        pytest.param("/rovers/Curiosity", "/rovers/curiosity", id="case"),
        pytest.param("/rovers/curiosity/", "/rovers/curiosity", id="trailing-slash"),
        pytest.param("/rovers/curiosity?utm_source=x", "/rovers/curiosity", id="utm"),
        pytest.param("/rovers/curiosity?sol=01000", "/rovers/curiosity?sol=1000", id="zero"),
    ],
)
async def test_ac4_canonical_is_clean(site: Site, path: str, canonical: str) -> None:
    """AC-4: the canonical address is normalised."""
    response = await site.client.get(path)

    assert response.status_code == 200
    assert read_html(response.text).canonicals == [BASE + canonical]


@pytest.mark.parametrize(
    "path",
    [
        "/rovers/curiosity?sol=1000&camera=MAST",
        "/rovers/curiosity?page=2",
        "/search?rovers=spirit",
        "/mars?lat=1&lon=2",
    ],
    ids=["sol-camera", "page", "search", "mars"],
)
async def test_ac5_filtered_page_is_noindex_without_canonical(site: Site, path: str) -> None:
    """AC-5: a known filter in the address -> noindex, follow and no canonical."""
    response = await site.client.get(path)
    page = read_html(response.text)

    assert response.status_code == 200
    assert page.robots == NOINDEX
    assert page.canonicals == []


@pytest.mark.parametrize(
    "path",
    [
        "/photos/999999999",
        "/rovers/curiosity?sol=999999",
        "/rovers/curiosity?sol=abc",
        "/status",
        "/keys",
        "/keys/confirm",
        "/keys/manage",
        "/keys/delete",
    ],
    ids=str,
)
async def test_ac6_missing_object_and_service_page_are_200_noindex(site: Site, path: str) -> None:
    """AC-6: status stays 200, the page is noindex, follow."""
    response = await site.client.get(path)

    assert response.status_code == 200
    assert read_html(response.text).robots == NOINDEX


@pytest.mark.parametrize("path", ["/nope", "/rovers/foo"], ids=["path", "rover"])
async def test_ac7_unknown_page_is_404_noindex_and_never_304(site: Site, path: str) -> None:
    """AC-7: 404 with its own title; If-None-Match does not turn it into 304."""
    first = await site.client.get(path)
    page = read_html(first.text)
    again = [
        await site.client.get(path, headers={"If-None-Match": value})
        for value in (first.headers.get("etag", '"x"'), "*")
    ]

    assert first.status_code == 404
    assert page.title == "Page not found \u2014 Sol Index"
    assert page.robots is not None and "noindex" in page.robots
    assert page.canonicals == []
    assert [r.status_code for r in again] == [404, 404]


HOSTILE = "</script><script>alert(1)</script>\"'& {rover}"


async def test_ac8_hostile_source_values_are_escaped_once(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-8: title, credit and caption are escaped; no script is added; JSON-LD parses."""
    await seed_photos(clean_db, "curiosity", [100])
    await seed_photos(
        clean_db,
        "curiosity",
        [101],
        title=HOSTILE,
        credit=HOSTILE,
        caption=HOSTILE,
    )
    async with open_site(settings, tmp_path) as site:
        benign = read_html((await site.client.get("/photos/1")).text)
        response = await site.client.get("/photos/2")
        page = read_html(response.text)

    assert response.status_code == 200
    assert "<script>alert(1)" not in response.text
    assert len(page.scripts) == len(benign.scripts)
    assert page.h1 == [HOSTILE]
    assert HOSTILE in page.one("description")  # {rover} stays literal
    assert page.json_ld(), "no JSON-LD block"


@pytest.mark.parametrize(
    ("path", "kind"),
    [("/", "WebSite"), ("/rovers/curiosity", "BreadcrumbList"), ("/photos/1", "BreadcrumbList")],
    ids=["home", "rover", "photo"],
)
async def test_ac8_json_ld_of_the_page_parses(site: Site, path: str, kind: str) -> None:
    """AC-8 (section 6, JSON-LD of release 1): WebSite on home, BreadcrumbList inside."""
    page = read_html((await site.client.get(path)).text)

    blocks = page.json_ld()
    assert kind in json.dumps(blocks), blocks


async def test_ac9_etag_revalidation_and_head(site: Site) -> None:
    """AC-9: 304 on a matching ETag, another page another ETag, no-cache, HEAD like GET."""
    identity = {"Accept-Encoding": "identity"}
    first = await site.client.get("/rovers/curiosity", headers=identity)
    etag = first.headers["etag"]

    again = await site.client.get("/rovers/curiosity", headers={**identity, "If-None-Match": etag})
    other = await site.client.get("/rovers/spirit", headers=identity)
    head = await site.client.head("/rovers/curiosity", headers=identity)

    assert first.headers["cache-control"] == "no-cache"
    assert (again.status_code, again.content) == (304, b"")
    assert other.headers["etag"] != etag
    assert (head.status_code, head.content) == (200, b"")
    for name in ("etag", "cache-control", "content-type", "content-length"):
        assert head.headers[name] == first.headers[name], name


def _without(marker: str) -> str:
    assert marker in INDEX_HTML
    return INDEX_HTML.replace(marker, "")


@pytest.mark.parametrize(
    "build",
    [
        pytest.param({"seo": None}, id="no-seo-json"),
        pytest.param({"seo": "{broken"}, id="broken-json"),
        pytest.param({"seo": "[]"}, id="not-an-object"),
        pytest.param({"seo": json.dumps({**SEO, "version": 2})}, id="unknown-version"),
        pytest.param({"seo": json.dumps(SEO) + " " * (256 * 1024)}, id="over-256kb"),
        pytest.param({"index_html": _without("<!--seo:head-->")}, id="no-head-marker"),
        pytest.param({"index_html": _without("<!--seo:body-->")}, id="no-body-marker"),
    ],
)
async def test_ac10_unusable_build_serves_index_unchanged_with_one_warning(
    settings: Settings, tmp_path: Path, clean_db: Factory, build: dict[str, Any]
) -> None:
    """AC-10: index.html byte for byte, the same statuses, one warning."""
    with LogCapture("app") as log:
        async with open_site(settings, tmp_path, **build) as site:
            paths = ["/", "/rovers/curiosity", "/nope", "/", "/rovers/curiosity?sol=1"]
            responses = [await site.client.get(path) for path in paths]
            index = (site.dist / "index.html").read_bytes()

    assert [r.status_code for r in responses] == [200, 200, 404, 200, 200]
    for path, response in zip(paths, responses, strict=True):
        assert response.content == index, urlsplit(path).path
    warnings = [
        r
        for r in log.warnings()
        if r.levelno == logging.WARNING and "seo" in r.getMessage().lower()
    ]
    assert len(warnings) == 1, [r.getMessage() for r in log.warnings()]
