"""Page data and the database (search visibility, AC-11, AC-12, AC-21, AC-22)."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from tests._seo import (
    AC1_PATHS,
    BASE,
    Site,
    open_site,
    read_sitemap,
    seed_all_rovers,
    seed_photos,
)
from tests._site_build import LogCapture

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DB_PATHS = ["/", "/rovers/curiosity", "/rovers/curiosity?sol=100", "/photos/1"]


# --- AC-11: a database that does not answer ------------------------------------------------


@pytest.fixture
async def hanging_database() -> AsyncIterator[str]:
    """A TCP server that accepts connections and never answers."""
    writers: list[asyncio.StreamWriter] = []

    async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"postgresql+asyncpg://u:p@127.0.0.1:{port}/hanging_test"
    finally:
        server.close()
        for writer in writers:
            writer.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 2)


async def assert_plain_index_within_a_second(site: Site, paths: list[str]) -> None:
    index = (site.dist / "index.html").read_bytes()
    loop = asyncio.get_running_loop()
    for path in paths:
        started = loop.time()
        response = await asyncio.wait_for(site.client.get(path), 5)
        elapsed = loop.time() - started
        assert response.status_code == 200, path
        assert response.content == index, path
        assert elapsed <= 1.0, (path, elapsed)


def data_warnings(log: LogCapture) -> list[str]:
    return [r.getMessage() for r in log.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("kind", ["hangs", "refuses"])
async def test_ac11_unreachable_database_serves_plain_index_and_logs_once(
    settings: Settings, tmp_path: Path, hanging_database: str, kind: str
) -> None:
    """AC-11: plain index.html within 1 s, at most one log record per minute."""
    url = (
        hanging_database if kind == "hangs" else "postgresql+asyncpg://u:p@127.0.0.1:1/nothing_test"
    )
    async with open_site(settings, tmp_path, database_url=url) as site:
        with LogCapture("app") as log:
            await assert_plain_index_within_a_second(site, DB_PATHS * 2)

    assert len(data_warnings(log)) <= 1, data_warnings(log)


async def test_ac11_blocked_query_serves_plain_index(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-11: a connected but stuck database (locked tables) is cut off as well."""
    await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as site, clean_db() as blocker:
        await blocker.execute(
            text("LOCK TABLE rovers, cameras, photos, sol_summaries IN ACCESS EXCLUSIVE MODE")
        )
        try:
            await assert_plain_index_within_a_second(site, DB_PATHS)
        finally:
            await blocker.rollback()


# --- AC-12: speed ---------------------------------------------------------------------------


@contextlib.contextmanager
def sql_statements() -> Iterator[list[str]]:
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", record)


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/", 0),
        ("/rovers/curiosity", 0),
        ("/rovers/curiosity?sol=1000", 1),
        ("/photos/1", 2),
    ],
    ids=["home", "rover", "sol", "photo"],
)
async def test_ac12_sql_statements_with_a_warm_cache(
    settings: Settings, tmp_path: Path, clean_db: Factory, path: str, limit: int
) -> None:
    """AC-12: 0 statements for home and rover, 1 for a sol, at most 2 for a photo."""
    await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as site:
        await site.client.get("/")
        await site.client.get("/rovers/curiosity")
        with sql_statements() as seen:
            response = await site.client.get(path)
        index = (site.dist / "index.html").read_bytes()

    assert response.content != index, "the page was not filled in"
    assert len(seen) <= limit, seen
    if "sol=" in path:
        assert len(seen) == 1, seen  # also proves that statements are being counted


async def test_ac12_html_size_stays_small(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-12: at most 16 KB uncompressed and 8 KB more than index.html."""
    photo = await seed_all_rovers(clean_db)
    async with open_site(settings, tmp_path) as site:
        index = (site.dist / "index.html").read_bytes()
        for template in AC1_PATHS:
            path = template.format(photo=photo)
            response = await site.client.get(path, headers={"Accept-Encoding": "identity"})
            assert len(response.content) <= 16 * 1024, path
            assert len(response.content) - len(index) <= 8 * 1024, path


# --- AC-21: lastmod -------------------------------------------------------------------------


async def test_ac21_lastmod_is_the_latest_feed_at_and_the_file_is_stable(
    settings: Settings, tmp_path: Path, clean_db: Factory
) -> None:
    """AC-21: lastmod = last feed_at; archive sol without lastmod; same body and ETag."""
    await seed_photos(clean_db, "curiosity", [100], mark_new=True, prefix="first")
    await seed_photos(clean_db, "curiosity", [100], mark_new=True, prefix="second")
    await seed_photos(clean_db, "curiosity", [200])
    async with clean_db() as session:
        for source_id, moment in (
            ("first-curiosity-100", datetime(2026, 12, 20, 10, 0, tzinfo=UTC)),
            ("second-curiosity-100", datetime(2026, 12, 30, 10, 0, tzinfo=UTC)),
        ):
            await session.execute(
                text("UPDATE photos SET feed_at = :m WHERE source_id = :s"),
                {"m": moment, "s": source_id},
            )
        await session.commit()
    path = "/sitemaps/sols-curiosity.xml"
    async with open_site(settings, tmp_path) as site:
        first = await site.client.get(path)
        again = await site.client.get(path)
    async with open_site(settings, tmp_path, name="restarted") as other:
        rebuilt = await other.client.get(path)

    entries = dict(read_sitemap(first.content, "urlset"))
    lastmod = entries[f"{BASE}/rovers/curiosity?sol=100"]
    assert lastmod is not None and lastmod.startswith("2026-12-30"), lastmod
    assert entries[f"{BASE}/rovers/curiosity?sol=200"] is None
    assert len(entries) == 2
    for response in (again, rebuilt):
        assert response.content == first.content
        assert response.headers["etag"] == first.headers["etag"]


# --- AC-22: splitting -----------------------------------------------------------------------


async def test_ac22_sols_over_the_limit_split_into_numbered_files(
    settings: Settings,
    tmp_path: Path,
    clean_db: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-22: with the limit set to 3, seven sols make three files, all in the index."""
    from app.api import sitemap  # lazy: a missing module fails the test, not collection

    monkeypatch.setattr(sitemap, "SITEMAP_MAX_URLS", 3)
    await seed_photos(clean_db, "curiosity", range(1, 8))
    names = ["sols-curiosity", "sols-curiosity-2", "sols-curiosity-3"]
    async with open_site(settings, tmp_path) as site:
        index = await site.client.get("/sitemap.xml")
        listed = [loc for loc, _ in read_sitemap(index.content, "sitemapindex")]
        parts = []
        for name in names:
            response = await site.client.get(f"/sitemaps/{name}.xml")
            assert response.status_code == 200, name
            parts.append([loc for loc, _ in read_sitemap(response.content, "urlset")])

    assert {f"{BASE}/sitemaps/{name}.xml" for name in names} <= set(listed)
    assert [len(part) for part in parts] == [3, 3, 1]
    assert sorted(loc for part in parts for loc in part) == sorted(
        f"{BASE}/rovers/curiosity?sol={sol}" for sol in range(1, 8)
    )


def test_ac22_limit_is_the_protocol_limit() -> None:
    """AC-22: the constant is 50 000 URLs per file."""
    from app.api import sitemap

    assert sitemap.SITEMAP_MAX_URLS == 50_000
