"""The whole-Mars page is served by the real frontend build (stage 25, AC-13).

Green only after `npm run build` in frontend/ with the `/mars` page in ROUTE_TABLE (wave 2):
until then `dist/routes.json` has no `/mars` and the 200 checks fail. Skipped without a build.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from tests._site_build import client_for, dispose, make_app

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db")]

REAL_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

if not (REAL_DIST / "routes.json").is_file():
    pytest.skip("frontend/dist is not built (npm run build)", allow_module_level=True)


@pytest.fixture
async def real_app(settings: Settings, tmp_path: Path) -> AsyncIterator[FastAPI]:
    application = make_app(settings, REAL_DIST, tmp_path / "mer-images")
    try:
        yield application
    finally:
        await dispose(application)


@pytest.fixture
async def real_ui(real_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(real_app) as client:
        yield client


@pytest.mark.parametrize("path", ["/mars", "/mars?lat=1"], ids=["plain", "with-query"])
async def test_ac13_mars_page_is_200_html(real_ui: httpx.AsyncClient, path: str) -> None:
    response = await real_ui.get(path)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")


async def test_ac13_mars_subpath_is_404_by_site_404(real_ui: httpx.AsyncClient) -> None:
    response = await real_ui.get("/mars/x")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
