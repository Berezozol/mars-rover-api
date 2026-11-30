"""Media URL allow-list on ingestion (docs/proposals/media-url-allowlist.md, AC-5 ... AC-7).

Feeds are mocked with respx on the recorded fixtures of `tests/fixtures/upstream/` with one
field replaced by a foreign or non-https address; the real `SyncService` / `SampleSyncService`
write to a real Postgres (`clean_db`). Nothing here asserts on how the application checks a URL,
only on what ends up in the database and in the log.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.services.sample_sync import SampleSyncService
from app.services.sync import SyncService
from app.sources import http
from app.sources.m2020 import M2020Adapter
from app.sources.mer import MerAdapter
from app.sources.msl import MslAdapter
from tests._samples import (
    COL_NOTES,
    EXPECTED,
    SAMPLES_URL,
    mock_page,
    page_with_cell,
    sample_rows,
    trimmed_bytes,
)
from tests.integration._fakes import fetch_all
from tests.integration._thumbs import ThumbFeed, expected_small, frames_of, stored_small
from tests.unit._mer import MER_FIXTURES
from tests.unit._upstream import (
    M2020_URL,
    MSL_URL,
    FakeClock,
    load_fixture,
    make_settings,
    query,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("clean_db")]

SessionFactory = async_sessionmaker[AsyncSession]

EVIL = "https://evil.example.test/x.jpg"
BAD_URLS = {
    "http": "http://mars.nasa.gov/x.jpg",
    "foreign-host": EVIL,
    "javascript": "javascript:alert(1)",
    "lookalike-host": "https://mars.nasa.gov.evil.example.test/x.jpg",
    "pds-geosciences": "https://pds-geosciences.wustl.edu/m2020/x.jpg",
    "percent-encoded-host": "https://evil.example.test%2F.nasa.gov/x.jpg",
}
BAD_IDS = list(BAD_URLS)
BAD_VALUES = list(BAD_URLS.values())

M2020_SOL = 1000
MSL_SOL = 4327
THUMB_SOL = 5073


@pytest.fixture
async def upstream_client() -> AsyncIterator[http.UpstreamClient]:
    clock = FakeClock()
    client = http.UpstreamClient(make_settings(), sleep=clock.sleep, clock=clock)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def service(session_factory: SessionFactory, settings: Settings) -> SyncService:
    return SyncService(session_factory, settings.model_copy(update={"sync_chunk_sols": 10}))


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


async def stored_photos(factory: SessionFactory, rover: str) -> dict[str, dict[str, Any]]:
    rows = await fetch_all(
        factory,
        "SELECT source_id, img_full, img_small, img_medium, img_large, source_link "
        "FROM photos WHERE rover_id = :rover",
        rover=rover,
    )
    return {row["source_id"]: row for row in rows}


# --- Perseverance (M2020) -----------------------------------------------------------------


def m2020_images() -> list[dict[str, Any]]:
    """The four recorded sol-1000 images (distinct ids, all with every image size)."""
    images = copy.deepcopy(load_fixture("m2020/range_1000_page0.json")["images"])
    assert len(images) == 4
    for image in images:
        assert set(image["image_files"]) == {"full_res", "small", "medium", "large"}
    return images


def mock_m2020(router: respx.MockRouter, images: list[dict[str, Any]]) -> None:
    template = load_fixture("m2020/range_1000_page0.json")

    def respond(request: httpx.Request) -> httpx.Response:
        page = int(query(request)["page"])
        body = {
            **template,
            "page": page if page == 0 else str(page),
            "total_results": len(images),
            "images": images if page == 0 else [],
        }
        return httpx.Response(200, json=body)

    router.get(M2020_URL).mock(side_effect=respond)


async def sync_m2020(
    service: SyncService,
    router: respx.MockRouter,
    client: http.UpstreamClient,
    images: list[dict[str, Any]],
) -> Any:
    mock_m2020(router, images)
    adapter = M2020Adapter(client, make_settings())
    return await service.run(adapter, from_sol=M2020_SOL, to_sol=M2020_SOL)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac5_m2020_disallowed_img_full_skips_only_that_record(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    caplog: pytest.LogCaptureFixture,
    bad: str,
) -> None:
    images = m2020_images()
    skipped = images[0]["imageid"]
    images[0]["image_files"]["full_res"] = bad
    caplog.set_level(logging.WARNING)

    result = await sync_m2020(service, upstream_router, upstream_client, images)

    assert result.status == "success"
    stored = await stored_photos(session_factory, "perseverance")
    assert set(stored) == {image["imageid"] for image in images[1:]}
    assert skipped not in stored
    assert any(skipped in message for message in warnings_of(caplog)), "a warning is expected"
    counts = await fetch_all(
        session_factory,
        "SELECT received, dropped FROM sol_source_counts "
        "WHERE rover_id = 'perseverance' AND sol = :sol",
        sol=M2020_SOL,
    )
    assert [(c["received"], c["dropped"]) for c in counts] == [(4, 1)]


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("field", ["small", "medium", "large"])
async def test_ac5_m2020_disallowed_size_url_is_null_and_record_is_loaded(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    field: str,
    bad: str,
) -> None:
    images = m2020_images()
    target = images[1]
    good = copy.deepcopy(target["image_files"])
    target["image_files"][field] = bad

    await sync_m2020(service, upstream_router, upstream_client, images)

    stored = await stored_photos(session_factory, "perseverance")
    assert len(stored) == 4
    row = stored[target["imageid"]]
    assert row[f"img_{field}"] is None
    for name in ("small", "medium", "large"):
        if name != field:
            assert row[f"img_{name}"] == good[name]
    assert row["img_full"] == good["full_res"]
    assert all(bad not in str(value) for value in row.values())


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac5_m2020_disallowed_source_link_is_null_and_record_is_loaded(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    bad: str,
) -> None:
    images = m2020_images()
    images[2]["link"] = bad

    await sync_m2020(service, upstream_router, upstream_client, images)

    stored = await stored_photos(session_factory, "perseverance")
    assert len(stored) == 4
    assert stored[images[2]["imageid"]]["source_link"] is None
    assert stored[images[2]["imageid"]]["img_full"] == images[2]["image_files"]["full_res"]
    assert stored[images[3]["imageid"]]["source_link"] == images[3]["link"]


async def test_ac5_m2020_allowed_urls_are_stored_unchanged(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
) -> None:
    """Control for the cases above: the untouched fixture is stored as is."""
    images = m2020_images()

    await sync_m2020(service, upstream_router, upstream_client, images)

    stored = await stored_photos(session_factory, "perseverance")
    for image in images:
        row = stored[image["imageid"]]
        files = image["image_files"]
        assert (row["img_full"], row["img_small"], row["img_medium"], row["img_large"]) == (
            files["full_res"],
            files["small"],
            files["medium"],
            files["large"],
        )
        assert row["source_link"] == image["link"]


# --- Curiosity (MSL) frames ---------------------------------------------------------------


def msl_items() -> list[dict[str, Any]]:
    """Three recorded sol-4327 frames (not thumbnails) with distinct ids."""
    items: list[dict[str, Any]] = []
    for page in range(3):
        for item in load_fixture(f"msl/sol_4327_page{page}.json")["items"]:
            if item["is_thumbnail"] is False and len(items) < 3:
                items.append(copy.deepcopy(item))
    assert len({item["id"] for item in items}) == 3
    return items


class MslFeed:
    """Frames for the per-sol query, no thumbnails (the thumbnail query answers empty)."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if query(request).get("extended") == "thumbnail::sample_type::eq":
            items: list[dict[str, Any]] = []
        else:
            items = self.items
        return httpx.Response(
            200, json={"items": items, "more": False, "total": len(items), "page": 0}
        )


async def sync_msl(
    service: SyncService,
    router: respx.MockRouter,
    client: http.UpstreamClient,
    items: list[dict[str, Any]],
) -> Any:
    router.get(MSL_URL).mock(side_effect=MslFeed(items))
    return await service.run(MslAdapter(client, make_settings()), from_sol=MSL_SOL, to_sol=MSL_SOL)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("fields", [("https_url", "url"), ("https_url",)], ids=["both", "https"])
async def test_ac5_msl_disallowed_img_full_skips_only_that_record(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    caplog: pytest.LogCaptureFixture,
    fields: tuple[str, ...],
    bad: str,
) -> None:
    items = msl_items()
    skipped = str(items[0]["id"])
    for name in fields:
        items[0][name] = bad
    if fields == ("https_url",):
        items[0]["url"] = None  # the feed falls back to `url` when `https_url` is missing
    caplog.set_level(logging.WARNING)

    result = await sync_msl(service, upstream_router, upstream_client, items)

    assert result.status == "success"
    stored = await stored_photos(session_factory, "curiosity")
    assert set(stored) == {str(item["id"]) for item in items[1:]}
    assert any(skipped in message for message in warnings_of(caplog)), "a warning is expected"
    assert all(bad not in str(row.values()) for row in stored.values())


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac5_msl_disallowed_source_link_is_null_and_record_is_loaded(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    bad: str,
) -> None:
    items = msl_items()
    items[1]["link"] = bad

    await sync_msl(service, upstream_router, upstream_client, items)

    stored = await stored_photos(session_factory, "curiosity")
    assert len(stored) == 3
    assert stored[str(items[1]["id"])]["source_link"] is None
    assert stored[str(items[1]["id"])]["img_full"] == items[1]["https_url"]
    assert stored[str(items[0]["id"])]["source_link"] == f"https://mars.nasa.gov{items[0]['link']}"


# --- Spirit / Opportunity (MER): URLs are built from MER_PDS_BASE_URL ----------------------


@pytest.mark.parametrize(
    "base_url",
    ["http://planetarydata.jpl.nasa.gov/img/data/mer/", "https://evil.example.test/img/data/mer/"],
    ids=["http", "foreign-host"],
)
async def test_ac5_mer_disallowed_base_url_skips_records_with_warning(
    caplog: pytest.LogCaptureFixture, base_url: str
) -> None:
    caplog.set_level(logging.WARNING)
    # Settings itself refuses such a value (see tests/unit/test_config.py); `model_copy` skips
    # validation, so this checks the adapter's own defence in depth.
    settings = Settings(mer_cache_dir=MER_FIXTURES).model_copy(
        update={"mer_pds_base_url": base_url}
    )
    adapter = MerAdapter("spirit", settings=settings)

    batches = [(sol, list(records)) async for sol, records in adapter.fetch_sols(0, 2116)]

    assert [record for _, records in batches for record in records] == []
    assert warnings_of(caplog), "skipped records must be logged"


async def test_ac5_mer_allowed_base_url_still_loads_records() -> None:
    """Control: the same fixture with the default base URL yields records."""
    adapter = MerAdapter(
        "spirit",
        settings=Settings(
            mer_cache_dir=MER_FIXTURES,
            mer_pds_base_url="https://planetarydata.jpl.nasa.gov/img/data/mer/",
        ),
    )

    records = [r async for _, batch in adapter.fetch_sols(0, 2116) for r in batch]

    assert records
    assert all(
        r.img_full and r.img_full.startswith("https://planetarydata.jpl.nasa.gov/") for r in records
    )


# --- Curiosity thumbnails (AC-6) ----------------------------------------------------------


def thumbnail_frame_items(sol: int) -> list[dict[str, Any]]:
    """Feed items (not thumbnails) of the stored frames of the sol, in the real item shape."""
    template = load_fixture(f"msl/thumbnails_sol_{sol}.json")["items"][0]
    items = []
    for frame in frames_of(sol):
        item = copy.deepcopy(template)
        item.update(
            id=int(frame["source_id"]),
            imageid=frame["imageid"],
            sol=sol,
            instrument=frame["camera"],
            url=frame["img_full"],
            https_url=frame["img_full"],
            is_thumbnail=False,
            link=f"/raw_images/{frame['source_id']}",
        )
        item["extended"] = {
            **item["extended"],
            "sample_type": frame["sample_type"],
            "url_list": frame["img_full"],
        }
        items.append(item)
    return items


def mock_thumbnail_feed(router: respx.MockRouter, thumbs: ThumbFeed) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if query(request).get("extended") == "thumbnail::sample_type::eq":
            return thumbs(request)
        items = thumbnail_frame_items(THUMB_SOL)
        return httpx.Response(
            200, json={"items": items, "more": False, "total": len(items), "page": 0}
        )

    router.get(MSL_URL).mock(side_effect=respond)


def with_thumbnail_urls(sol: int, url: str) -> list[dict[str, Any]]:
    items = ThumbFeed().items_of(sol)
    for item in items:
        item["https_url"] = url
        item["url"] = url
    return items


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac6_msl_disallowed_thumbnail_url_is_not_stored(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    bad: str,
) -> None:
    thumbs = ThumbFeed()
    thumbs.override[THUMB_SOL] = with_thumbnail_urls(THUMB_SOL, bad)
    mock_thumbnail_feed(upstream_router, thumbs)

    result = await service.run(
        MslAdapter(upstream_client, make_settings()), from_sol=THUMB_SOL, to_sol=THUMB_SOL
    )

    assert result.status != "failed"
    stored = await stored_small(session_factory, THUMB_SOL)
    assert len(stored) == len(frames_of(THUMB_SOL))
    assert all(value is None for value in stored.values())


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac6_msl_disallowed_thumbnail_url_keeps_previous_img_small(
    service: SyncService,
    session_factory: SessionFactory,
    upstream_router: respx.MockRouter,
    upstream_client: http.UpstreamClient,
    bad: str,
) -> None:
    thumbs = ThumbFeed()
    mock_thumbnail_feed(upstream_router, thumbs)
    adapter = MslAdapter(upstream_client, make_settings())
    await service.run(adapter, from_sol=THUMB_SOL, to_sol=THUMB_SOL)
    assert await stored_small(session_factory, THUMB_SOL) == expected_small(THUMB_SOL)

    thumbs.override[THUMB_SOL] = with_thumbnail_urls(THUMB_SOL, bad)
    result = await service.run(adapter, from_sol=THUMB_SOL, to_sol=THUMB_SOL)

    assert result.status != "failed"
    assert await stored_small(session_factory, THUMB_SOL) == expected_small(THUMB_SOL)


# --- Samples (AC-7) -----------------------------------------------------------------------


@pytest.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_db, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def make_sample_service(
    engine: AsyncEngine, settings: Settings
) -> AsyncIterator[Callable[[], SampleSyncService]]:
    values = settings.model_copy(
        update={
            "samples_url": SAMPLES_URL,
            "samples_refresh_hours": 24,
            "samples_sync_enabled": True,
            "upstream_max_rps": 0,
            "upstream_max_retries": 0,
            "upstream_retry_base_seconds": 0.0,
        }
    )
    clients: list[http.UpstreamClient] = []

    def build() -> SampleSyncService:
        client = http.UpstreamClient(values)
        clients.append(client)
        return SampleSyncService(engine, client, values)

    try:
        yield build
    finally:
        for client in clients:
            await client.aclose()


def dossiers(rows: list[dict[str, Any]]) -> dict[int, str | None]:
    return {row["number"]: row["dossier_url"] for row in rows}


@pytest.mark.parametrize(
    "href",
    [
        "https://evil.example.test/dossier.pdf",
        "http://pds-geosciences.wustl.edu/m2020/dossier.pdf",
        "javascript:alert(1)",
        "https://pds-geosciences.wustl.edu.evil.example.test/dossier.pdf",
    ],
    ids=["foreign-host", "http", "javascript", "lookalike-host"],
)
async def test_ac7_samples_dossier_on_disallowed_host_is_null_and_sample_is_kept(
    make_sample_service: Callable[[], SampleSyncService],
    clean_db: SessionFactory,
    upstream_router: respx.MockRouter,
    href: str,
) -> None:
    mock_page(upstream_router, page_with_cell(1, COL_NOTES, f'<a href="{href}">PDF</a>'))

    result = await make_sample_service().refresh_due(datetime.now(UTC))

    assert result.status == "changed"
    rows = await sample_rows(clean_db)
    assert len(rows) == 7
    first = next(row for row in rows if row["number"] == 1)
    assert first["name"] == EXPECTED[1]["name"]
    assert first["dossier_url"] is None
    others = {n: url for n, url in dossiers(rows).items() if n != 1}
    assert others == {n: EXPECTED[n]["dossier_url"] for n in others}


async def test_ac7_samples_dossier_on_pds_geosciences_is_stored_as_is(
    make_sample_service: Callable[[], SampleSyncService],
    clean_db: SessionFactory,
    upstream_router: respx.MockRouter,
) -> None:
    mock_page(upstream_router, trimmed_bytes())

    result = await make_sample_service().refresh_due(datetime.now(UTC))

    assert result.status == "changed"
    rows = await sample_rows(clean_db)
    assert dossiers(rows) == {number: EXPECTED[number]["dossier_url"] for number in EXPECTED}
    assert dossiers(rows)[1] is not None
    assert dossiers(rows)[1].startswith("https://pds-geosciences.wustl.edu/")  # type: ignore[union-attr]


async def test_ac7_samples_first_link_on_foreign_host_second_on_pds_stores_the_second(
    make_sample_service: Callable[[], SampleSyncService],
    clean_db: SessionFactory,
    upstream_router: respx.MockRouter,
) -> None:
    """The first link passing the dossier allow-list wins; a foreign one before it is skipped."""
    good = "https://pds-geosciences.wustl.edu/m2020/dossier.pdf"
    cell = f'<a href="https://evil.example.test/a.pdf">x</a><a href="{good}">PDF</a>'
    mock_page(upstream_router, page_with_cell(1, COL_NOTES, cell))

    result = await make_sample_service().refresh_due(datetime.now(UTC))

    assert result.status == "changed"
    assert dossiers(await sample_rows(clean_db))[1] == good
