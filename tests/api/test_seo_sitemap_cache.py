"""Sitemap caching: 304, one build at a time, stale copies, failures (search visibility)."""

import asyncio
import gc
import json
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import page_head
from app.core.config import Settings
from app.repositories import site_pages as site_repo
from tests._seo import (
    BASE,
    SEO,
    FakeClock,
    Site,
    open_site,
    read_sitemap,
    seed_all_rovers,
    seed_photos,
)
from tests._site_build import LogCapture

pytestmark = pytest.mark.api

Factory = async_sessionmaker[AsyncSession]
SOLS = "/sitemaps/sols-curiosity.xml"
PAGES = "/sitemaps/pages.xml"
NEW_SOL = f"{BASE}/rovers/curiosity?sol=2000"


class Builds:
    """Counts sitemap builds (one read of Curiosity's sols each); can block or break them."""

    def __init__(self, real: Callable[..., Any]) -> None:
        self._real = real
        self.count = 0
        self.error: Exception | None = None
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self, session: AsyncSession, rover_id: str) -> Any:
        if rover_id == "curiosity":
            self.count += 1
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        return await self._real(session, rover_id)


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> Builds:
    spy = Builds(site_repo.list_sols_with_photos)
    monkeypatch.setattr(site_repo, "list_sols_with_photos", spy)
    return spy


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def site(
    settings: Settings, tmp_path: Path, clean_db: Factory, clock: FakeClock, builds: Builds
) -> AsyncIterator[Site]:
    await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as opened:
        opened.app.state.sitemap_cache.clock = clock
        yield opened
        builds.gate.set()


async def get(site: Site, path: str) -> httpx.Response:
    return await asyncio.wait_for(site.client.get(path), 1)


def locs(response: httpx.Response) -> list[str]:
    return [loc for loc, _ in read_sitemap(response.content, "urlset")]


async def eventually(condition: Callable[[], Any]) -> None:
    """Waits (at most a second) for something a background task does."""
    async with asyncio.timeout(1):
        while not await condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def settle() -> None:
    await asyncio.sleep(0.1)


def switch_build(dist: Path, seo: dict[str, Any]) -> None:
    path = dist / "seo.json"
    stamp = path.stat().st_mtime_ns + 10_000_000_000
    path.write_text(json.dumps(seo), encoding="utf-8")
    os.utime(path, ns=(stamp, stamp))


@pytest.mark.parametrize("path", ["/sitemap.xml", PAGES, SOLS], ids=str)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_sitemap_matching_etag_is_304(site: Site, path: str, method: str) -> None:
    etag = (await get(site, path)).headers["etag"]

    again = await site.client.request(method, path, headers={"If-None-Match": etag})
    other = await site.client.request(method, path, headers={"If-None-Match": '"other"'})

    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["etag"] == etag
    assert other.status_code == 200


async def test_concurrent_requests_share_one_build(site: Site, builds: Builds) -> None:
    builds.gate.clear()
    requests = [asyncio.create_task(site.client.get(SOLS)) for _ in range(10)]
    await settle()
    builds.gate.set()

    responses = await asyncio.wait_for(asyncio.gather(*requests), 1)

    assert {r.status_code for r in responses} == {200}
    assert len({r.content for r in responses}) == 1
    assert builds.count == 1


async def test_new_photos_appear_after_the_copy_expires(
    site: Site, clean_db: Factory, builds: Builds, clock: FakeClock
) -> None:
    first = await get(site, SOLS)
    await seed_photos(clean_db, "curiosity", [2000])
    clock.advance(3000)
    cached = await get(site, SOLS)
    assert (cached.content, builds.count) == (first.content, 1)

    clock.advance(700)

    await eventually(lambda: _has(site, NEW_SOL))
    assert builds.count == 2


async def _has(site: Site, loc: str, path: str = SOLS) -> bool:
    response = await get(site, path)
    return response.status_code == 200 and loc in locs(response)


async def test_expired_copy_is_served_while_one_build_runs(
    site: Site, clean_db: Factory, builds: Builds, clock: FakeClock
) -> None:
    first = await get(site, SOLS)
    await seed_photos(clean_db, "curiosity", [2000])
    builds.gate.clear()
    clock.advance(3700)

    responses = await asyncio.wait_for(
        asyncio.gather(*(site.client.get(SOLS) for _ in range(10))), 1
    )
    await settle()

    assert {(r.status_code, r.content) for r in responses} == {(200, first.content)}
    assert builds.count == 2
    builds.gate.set()
    await eventually(lambda: _has(site, NEW_SOL))
    assert builds.count == 2


async def test_failed_build_without_a_copy_is_not_retried_for_a_minute(
    site: Site, builds: Builds, clock: FakeClock
) -> None:
    builds.error = OSError("database is down")
    with LogCapture("app") as log:
        responses = [await get(site, SOLS) for _ in range(20)]
        switch_build(site.dist, SEO)
        responses += [await get(site, SOLS) for _ in range(5)]
        clock.advance(59)
        responses.append(await get(site, SOLS))

    assert {r.status_code for r in responses} == {503}
    assert all(int(r.headers["retry-after"]) > 0 for r in responses)
    assert builds.count == 1
    assert len(log.warnings()) <= 1, [r.getMessage() for r in log.warnings()]

    builds.error = None
    clock.advance(2)
    await eventually(lambda: _has(site, f"{BASE}/rovers/curiosity?sol=100"))
    assert builds.count == 2


async def test_failed_build_keeps_the_old_copy_and_waits_a_minute(
    site: Site, builds: Builds, clock: FakeClock
) -> None:
    first = await get(site, SOLS)
    builds.error = OSError("database is down")
    clock.advance(3700)
    with LogCapture("app") as log:
        responses = [await get(site, SOLS)]
        await settle()
        responses += [await get(site, SOLS) for _ in range(19)]
        switch_build(site.dist, SEO)
        responses += [await get(site, SOLS) for _ in range(5)]
        await settle()

    assert {(r.status_code, r.content) for r in responses} == {(200, first.content)}
    assert builds.count == 2
    assert len(log.warnings()) <= 1, [r.getMessage() for r in log.warnings()]

    clock.advance(61)
    await get(site, SOLS)
    await settle()
    assert builds.count == 3


async def test_new_seo_json_is_used_after_a_build_switch(site: Site) -> None:
    assert f"{BASE}/mars" in locs(await get(site, PAGES))
    seo = json.loads(json.dumps(SEO))
    seo["pages"]["/mars"]["sitemap"] = False

    switch_build(site.dist, seo)

    async def gone() -> bool:
        return f"{BASE}/mars" not in locs(await get(site, PAGES))

    await eventually(gone)


async def test_temporary_read_error_of_seo_json_is_not_cached(
    site: Site, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(file: Any, *args: Any, **kwargs: Any) -> Any:
        if str(file).endswith("seo.json"):
            raise PermissionError("locked")
        return open(file, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(page_head, "open", unreadable, raising=False)
        await get(site, "/sitemap.xml")
        await settle()

    clock.advance(61)

    await eventually(lambda: _has(site, f"{BASE}/mars", PAGES))


async def test_failing_background_build_leaves_no_unretrieved_exceptions(
    site: Site, builds: Builds, clock: FakeClock
) -> None:
    builds.error = OSError("database is down")
    with LogCapture("asyncio") as log:
        builds.gate.clear()
        gone = asyncio.create_task(site.client.get(SOLS))
        await settle()
        gone.cancel()  # the only client leaves before the build fails
        builds.gate.set()
        await settle()
        gc.collect()
        await asyncio.sleep(0)

    assert not [r.getMessage() for r in log.records if "never retrieved" in r.getMessage()]


@pytest.mark.parametrize("has_copy", [False, True], ids=["no-copy", "old-copy"])
async def test_build_over_the_overall_time_limit_is_a_failed_build(
    site: Site,
    builds: Builds,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    has_copy: bool,
) -> None:
    from app.api import sitemap

    first = await get(site, SOLS) if has_copy else None
    monkeypatch.setattr(sitemap, "BUILD_TIMEOUT_SECONDS", 0.2)
    builds.gate.clear()
    clock.advance(3700)

    response = await get(site, SOLS)
    await asyncio.sleep(0.4)
    later = await get(site, SOLS)

    for answer in (response, later):
        if first is None:
            assert answer.status_code == 503
        else:
            assert (answer.status_code, answer.content) == (200, first.content)
    assert builds.count == (2 if has_copy else 1)
