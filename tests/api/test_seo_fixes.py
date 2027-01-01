"""Search visibility, release 1: rules of the fix round (site-base, `rovers`, outages, pool)."""

import asyncio
import gc
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.repositories import photos as photos_repo
from app.repositories import rovers as rovers_repo
from app.repositories import site_pages as site_repo
from tests._seo import (
    AC1_PATHS,
    BASE,
    NOINDEX,
    SEO,
    FakeClock,
    Site,
    open_site,
    read_html,
    read_sitemap,
    seed_all_rovers,
)
from tests._site_build import LogCapture

pytestmark = pytest.mark.api

Factory = async_sessionmaker[AsyncSession]
DEAD_DATABASE = "postgresql+asyncpg://u:p@127.0.0.1:1/nothing_test"


@pytest.fixture
async def photo_id(clean_db: Factory) -> int:
    return await seed_all_rovers(clean_db)


@pytest.fixture
async def site(settings: Settings, tmp_path: Path, photo_id: int) -> AsyncIterator[Site]:
    async with open_site(settings, tmp_path) as opened:
        yield opened


async def timed_get(site: Site, path: str) -> tuple[int, bytes, float]:
    loop = asyncio.get_running_loop()
    started = loop.time()
    response = await asyncio.wait_for(site.client.get(path), 3)
    return response.status_code, response.content, loop.time() - started


# --- site-base -----------------------------------------------------------------------------


async def test_site_base_meta_is_on_every_page(site: Site, photo_id: int) -> None:
    """Every page names the site address, noindex and not-found pages included."""
    paths = [template.format(photo=photo_id) for template in AC1_PATHS]
    paths += ["/status", "/keys", "/search?rovers=spirit", "/photos/999999999"]
    paths += ["/rovers/curiosity?sol=999999", "/nope", "/rovers/foo"]

    for path in paths:
        page = read_html((await site.client.get(path)).text)

        assert page.meta("site-base") == [BASE], path


async def test_site_base_meta_is_absent_without_site_base_url(
    settings: Settings, tmp_path: Path, photo_id: int
) -> None:
    async with open_site(settings, tmp_path, site_base_url=None) as site:
        for path in ("/", "/rovers/curiosity", "/status", "/nope"):
            page = read_html((await site.client.get(path)).text)

            assert page.meta("site-base") == [], path


# --- seo.json key `rovers` -----------------------------------------------------------------


def seo_with_map_rovers() -> str:
    seo = json.loads(json.dumps(SEO))
    seo["pages"]["/rovers/{rover}/map"].update(sitemap=True, rovers=["curiosity"])
    return json.dumps(seo)


async def test_rover_outside_the_list_is_noindex_without_lead(
    settings: Settings, tmp_path: Path, photo_id: int
) -> None:
    async with open_site(settings, tmp_path, seo=seo_with_map_rovers()) as site:
        inside = read_html((await site.client.get("/rovers/curiosity/map")).text)
        response = await site.client.get("/rovers/spirit/map")
        outside = read_html(response.text)
        pages = await site.client.get("/sitemaps/pages.xml")

    lead = "The path Spirit has driven"
    assert response.status_code == 200
    assert (outside.robots, outside.canonicals) == (NOINDEX, [])
    assert lead not in outside.app_text
    assert outside.title == "Spirit route map on Mars \u2014 Sol Index"
    assert outside.h1 == ["Spirit route map"]
    assert outside.one("description").startswith(lead)
    assert "/rovers/spirit/timeline" in outside.app_links
    assert inside.canonicals == [f"{BASE}/rovers/curiosity/map"]
    assert "The path Curiosity has driven" in inside.app_text
    locs = [loc for loc, _ in read_sitemap(pages.content, "urlset")]
    assert [loc for loc in locs if loc.endswith("/map")] == [f"{BASE}/rovers/curiosity/map"]


@pytest.mark.parametrize(
    ("sol", "indexed"), [(1000, True), (999999, False)], ids=["with-photos", "without-photos"]
)
async def test_conditions_page_of_a_sol_without_photos_is_noindex(
    site: Site, sol: int, indexed: bool
) -> None:
    path = f"/rovers/curiosity/sols/{sol}/conditions"
    response = await site.client.get(path)
    page = read_html(response.text)

    assert response.status_code == 200
    assert page.canonicals == ([BASE + path] if indexed else [])
    assert page.robots == (None if indexed else NOINDEX)


async def test_unknown_rover_is_the_not_found_result(site: Site) -> None:
    response = await site.client.get("/rovers/foo")
    page = read_html(response.text)

    assert response.status_code == 404
    assert page.title == "Page not found \u2014 Sol Index"
    assert page.h1 == ["Page not found"]
    assert (page.robots, page.canonicals) == (NOINDEX, [])


# --- database outages ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/status", "/keys", "/keys/confirm", "/keys/manage", "/keys/delete"], ids=str
)
async def test_service_page_stays_noindex_with_the_database_down(
    settings: Settings, tmp_path: Path, path: str
) -> None:
    async with open_site(settings, tmp_path, database_url=DEAD_DATABASE) as site:
        status, body, elapsed = await timed_get(site, path)

    assert status == 200
    assert read_html(body.decode()).robots == NOINDEX
    assert elapsed <= 1.0


async def test_expired_rover_list_is_used_when_its_refresh_fails(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    site.app.state.site_rover_cache.clock = clock
    before = await site.client.get("/rovers/curiosity")
    calls: list[int] = []

    async def fail(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        raise OSError("database is down")

    monkeypatch.setattr(rovers_repo, "list_rovers", fail)
    clock.advance(3600)

    after = await site.client.get("/rovers/curiosity")

    assert calls, "the expired list was not refreshed"
    assert read_html(before.text).canonicals == [f"{BASE}/rovers/curiosity"]
    assert after.content == before.content


async def failing(*args: Any, **kwargs: Any) -> Any:
    raise OSError("database is down")


async def hanging(*args: Any, **kwargs: Any) -> Any:
    await asyncio.Event().wait()


@pytest.mark.parametrize("fault", [failing, hanging], ids=["fails", "hangs"])
@pytest.mark.parametrize("path", ["/rovers/curiosity", "/rovers/curiosity?sol=100", "/photos/1"])
async def test_page_is_filled_again_after_an_outage(
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    fault: Callable[..., Awaitable[Any]],
) -> None:
    index = (site.dist / "index.html").read_bytes()
    with monkeypatch.context() as outage:
        outage.setattr(rovers_repo, "list_rovers", fault)
        status, body, elapsed = await timed_get(site, path)
    assert (status, body) == (200, index)
    assert elapsed <= 1.0

    status, body, _ = await timed_get(site, path)

    assert status == 200
    assert read_html(body.decode()).canonicals == [BASE + path]


@pytest.mark.parametrize(
    ("path", "module", "name"),
    [
        pytest.param("/rovers/curiosity?sol=100", site_repo, "get_sol_summary", id="sol"),
        pytest.param("/photos/1", photos_repo, "get_photo", id="photo"),
    ],
)
async def test_slow_object_query_with_a_warm_rover_cache_serves_plain_index(
    site: Site, monkeypatch: pytest.MonkeyPatch, path: str, module: Any, name: str
) -> None:
    index = (site.dist / "index.html").read_bytes()
    await site.client.get("/")
    with monkeypatch.context() as slow:
        slow.setattr(module, name, hanging)
        status, body, elapsed = await timed_get(site, path)
        rover = await timed_get(site, "/rovers/curiosity")

    assert (status, body) == (200, index)
    assert elapsed <= 1.0
    assert rover[1] != index, "a page that needs no object query must stay filled"
    assert (await site.client.get(path)).content != index


async def test_page_lookups_hold_at_most_four_connections(
    settings: Settings, tmp_path: Path, photo_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lookups that ignore their cancellation still count against the limit."""
    gate = asyncio.Event()
    real = site_repo.get_sol_summary

    async def stubborn(session: AsyncSession, rover_id: str, sol: int) -> Any:
        await session.execute(text("SELECT 1"))  # takes a pool connection
        while not gate.is_set():
            try:
                await gate.wait()
            except asyncio.CancelledError:
                continue
        return await real(session, rover_id, sol)

    async with open_site(
        settings,
        tmp_path,
        db_pool_size=6,
        db_max_overflow=0,
        db_pool_timeout_seconds=0.5,
        heavy_query_concurrency=2,
    ) as site:
        index = (site.dist / "index.html").read_bytes()
        await site.client.get("/")
        monkeypatch.setattr(site_repo, "get_sol_summary", stubborn)
        try:
            results = await asyncio.gather(
                *(timed_get(site, "/rovers/curiosity?sol=100") for _ in range(12))
            )
            held = site.app.state.engine.pool.checkedout()
            api = await asyncio.wait_for(site.client.get("/api/v2/rovers"), 2)
            later = await timed_get(site, "/rovers/curiosity?sol=1000")
        finally:
            gate.set()
        await asyncio.sleep(0.1)

    assert held <= 4
    assert api.status_code == 200
    for status, body, elapsed in [*results, later]:
        assert (status, body) == (200, index)
        assert elapsed <= 1.0


async def test_abandoned_lookups_leave_no_unretrieved_exceptions(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lookup that fails after its page was already sent is still collected."""

    async def fails_late(*args: Any, **kwargs: Any) -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            raise OSError("late failure") from None

    await site.client.get("/")
    with LogCapture("asyncio") as log:
        monkeypatch.setattr(site_repo, "get_sol_summary", fails_late)
        await asyncio.gather(*(timed_get(site, "/rovers/curiosity?sol=100") for _ in range(8)))
        await asyncio.sleep(0.2)
        gc.collect()
        await asyncio.sleep(0)

    assert not [r.getMessage() for r in log.records if "never retrieved" in r.getMessage()]
