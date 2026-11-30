"""GET /api/v2/photos/{id}/image refuses stored URLs outside the allow-list
(docs/proposals/media-url-allowlist.md, AC-8; owner decision: 502 upstream_error).

Photos are inserted straight into the database (as old rows loaded before the allow-list
could look): the redirect must never put a non-https or foreign-host address into `Location`.
- the requested size is not allowed, `full` is -> 302 to `full`;
- `full` is not allowed either -> 502 `upstream_error`, no `Location`, `Cache-Control: no-store`,
  a warning in the log.
"""

import logging
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.photos import recompute_sol_summaries, upsert_photos
from app.repositories.rovers import refresh_rover_stats
from tests.api.v2.conftest import V2, assert_error
from tests.conftest import build_record

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("clean_db")]

Factory = async_sessionmaker[AsyncSession]

GOOD = "https://mars.nasa.gov/mars2020-raw-images/ok"
BAD_URLS = {
    "http": "http://mars.nasa.gov/mars2020-raw-images/x.jpg",
    "foreign-host": "https://evil.example.test/x.jpg",
    "javascript": "javascript:alert(1)",
    "lookalike-host": "https://mars.nasa.gov.evil.example.test/x.jpg",
    "userinfo": "https://user:pw@mars.nasa.gov/x.jpg",
    "pds-geosciences": "https://pds-geosciences.wustl.edu/m2020/x.jpg",
    "percent-encoded-host": "https://evil.example.test%2F.nasa.gov/x.jpg",
}
BAD_VALUES = list(BAD_URLS.values())
BAD_IDS = list(BAD_URLS)
IMAGE_CACHE_CONTROL = "public, max-age=86400"


async def insert_photo(factory: Factory, **urls: str | None) -> int:
    """One Perseverance photo with the given `img_*` values, written without any URL check."""
    record = build_record(
        source_id="allowlist-photo",
        sol=2031,
        camera_code="NAVCAM_LEFT",
        img_full=urls.pop("img_full", f"{GOOD}.png"),
        **urls,
    )
    async with factory() as session:
        await upsert_photos(session, "perseverance", [record])
        await recompute_sol_summaries(session, "perseverance", {2031})
        await refresh_rover_stats(session, "perseverance")
        await session.commit()
        return await session.scalar(
            text("SELECT id FROM photos WHERE source_id = 'allowlist-photo'")
        )


def image(photo_id: int, size: str | None = None) -> str:
    return f"{V2}/photos/{photo_id}/image" + (f"?size={size}" if size else "")


def assert_refused(response: httpx.Response) -> None:
    assert_error(response, 502, "upstream_error")
    assert "location" not in response.headers
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("size", ["small", "medium", "large"])
async def test_ac8_image_disallowed_size_url_redirects_to_full(
    client: httpx.AsyncClient, clean_db: Factory, size: str, bad: str
) -> None:
    sizes: dict[str, str | None] = {
        "img_small": f"{GOOD}_320.jpg",
        "img_medium": f"{GOOD}_800.jpg",
        "img_large": f"{GOOD}_1200.jpg",
    }
    sizes[f"img_{size}"] = bad
    photo_id = await insert_photo(clean_db, **sizes)

    response = await client.get(image(photo_id, size))

    assert response.status_code == 302, response.text
    assert response.headers["location"] == f"{GOOD}.png"
    assert response.headers["cache-control"] == IMAGE_CACHE_CONTROL


@pytest.mark.parametrize("size", ["small", "medium", "large", "full"])
async def test_ac8_image_allowed_urls_still_redirect_to_the_requested_size(
    client: httpx.AsyncClient, clean_db: Factory, size: str
) -> None:
    photo_id = await insert_photo(
        clean_db,
        img_small=f"{GOOD}_320.jpg",
        img_medium=f"{GOOD}_800.jpg",
        img_large=f"{GOOD}_1200.jpg",
    )
    expected = {
        "small": f"{GOOD}_320.jpg",
        "medium": f"{GOOD}_800.jpg",
        "large": f"{GOOD}_1200.jpg",
        "full": f"{GOOD}.png",
    }[size]

    response = await client.get(image(photo_id, size))

    assert response.status_code == 302
    assert response.headers["location"] == expected
    assert response.headers["cache-control"] == IMAGE_CACHE_CONTROL


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("size", [None, "full", "large"], ids=["default", "full", "large-is-null"])
async def test_ac8_image_disallowed_full_gives_502_without_location(
    client: httpx.AsyncClient,
    clean_db: Factory,
    caplog: pytest.LogCaptureFixture,
    size: str | None,
    bad: str,
) -> None:
    photo_id = await insert_photo(clean_db, img_full=bad)
    caplog.set_level(logging.WARNING)

    response = await client.get(image(photo_id, size))

    assert_refused(response)
    assert any(
        record.levelno == logging.WARNING and str(photo_id) in record.getMessage()
        for record in caplog.records
    ), "a warning naming the photo is expected"
    assert bad not in response.text


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac8_image_disallowed_requested_size_and_full_gives_502(
    client: httpx.AsyncClient, clean_db: Factory, bad: str
) -> None:
    photo_id = await insert_photo(clean_db, img_full=bad, img_large=bad)

    response = await client.get(image(photo_id, "large"))

    assert_refused(response)


@pytest.mark.parametrize("bad", BAD_VALUES, ids=BAD_IDS)
async def test_ac8_image_disallowed_url_never_reaches_location_for_any_size(
    client: httpx.AsyncClient, clean_db: Factory, bad: str
) -> None:
    fields: dict[str, Any] = {"img_small": bad, "img_medium": bad, "img_large": bad}
    photo_id = await insert_photo(clean_db, img_full=bad, **fields)

    for size in (None, "small", "medium", "large", "full"):
        response = await client.get(image(photo_id, size))

        assert_refused(response)
