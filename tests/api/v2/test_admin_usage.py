"""AC-24 (stage 23 part B): `GET /api/v2/admin/usage` (docs/API.md, Admin).

Rows are put into the usage tables by SQL, so the endpoint is tested on its own, apart from
the counters (tests/integration/test_usage_stats.py).
"""

from collections.abc import AsyncIterator
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.main import create_app
from tests._usage import (
    PINNED_DAY,
    STATUS_CLASSES,
    clean_usage_tables,
    insert_clients,
    insert_usage,
    pin_clock,
)
from tests.api.v2.conftest import V2, assert_error
from tests.api.v2.test_admin import ADMIN_TOKEN, AUTH, admin_settings, make_client

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("clean_db")]

Factory = async_sessionmaker[AsyncSession]

USAGE = f"{V2}/admin/usage"
MAX_ROUTES = 200
TODAY = PINNED_DAY  # the service clock is pinned: no midnight flakiness


def day(offset: int) -> date:
    return TODAY + timedelta(days=offset)


@pytest.fixture
async def usage_app(settings: Settings, session_factory: Factory) -> AsyncIterator[FastAPI]:
    await clean_usage_tables(session_factory)
    app = create_app(admin_settings(settings).model_copy(update={"usage_flush_seconds": 3600}))
    try:
        async with app.router.lifespan_context(app):
            pin_clock(app)
            yield app
    finally:
        await app.state.engine.dispose()
        await clean_usage_tables(session_factory)


@pytest.fixture
async def admin(usage_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(usage_app) as client:
        client.headers.update(AUTH)
        yield client


def by_date(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["date"]: item for item in body["days"]}


# --- access ------------------------------------------------------------------------------


async def test_ac24_without_token_returns_401(usage_app: FastAPI) -> None:
    async with make_client(usage_app) as client:
        response = await client.get(USAGE)

    assert_error(response, 401, "unauthorized")


async def test_ac24_with_wrong_token_returns_401(usage_app: FastAPI) -> None:
    async with make_client(usage_app) as client:
        response = await client.get(USAGE, headers={"X-Admin-Token": ADMIN_TOKEN + "x"})

    assert_error(response, 401, "unauthorized")


async def test_ac24_without_admin_token_setting_the_route_is_404(
    settings: Settings, session_factory: Factory
) -> None:
    app = create_app(admin_settings(settings, token=None))
    try:
        async with app.router.lifespan_context(app), make_client(app) as client:
            response = await client.get(USAGE, headers=AUTH)
    finally:
        await app.state.engine.dispose()

    assert_error(response, 404, "not_found")


async def test_ac24_response_is_not_cached(admin: httpx.AsyncClient) -> None:
    response = await admin.get(USAGE)

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"


async def test_ac24_route_is_not_in_the_public_schema(admin: httpx.AsyncClient) -> None:
    schema = (await admin.get("/openapi.json")).json()

    assert not [path for path in schema["paths"] if "usage" in path.lower()]
    assert "admin/usage" not in str(schema)


# --- shape and defaults ------------------------------------------------------------------


async def test_ac24_empty_database_defaults_to_the_last_30_days(
    admin: httpx.AsyncClient,
) -> None:
    response = await admin.get(USAGE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert list(body) == ["from", "to", "days", "routes"]
    assert body["from"] == day(-29).isoformat()
    assert body["to"] == day(0).isoformat()
    assert body["days"] == []
    assert body["routes"] == []


async def test_ac24_default_window_includes_29_days_back_and_today_only(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    for offset in (-30, -29, 0):
        await insert_usage(session_factory, day(offset), "v2", "/api/v2/rovers", "2xx", 10)

    body = (await admin.get(USAGE)).json()

    assert set(by_date(body)) == {day(-29).isoformat(), day(0).isoformat()}


async def test_ac24_default_from_is_29_days_before_today_whatever_to_is(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    for offset in (-31, -30, -29, -3):
        await insert_usage(session_factory, day(offset), "v2", "/api/v2/rovers", "2xx", 1)

    early = (await admin.get(USAGE, params={"to": day(-3).isoformat()})).json()
    late = (await admin.get(USAGE, params={"to": day(10).isoformat()})).json()

    assert (early["from"], early["to"]) == (day(-29).isoformat(), day(-3).isoformat())
    assert set(by_date(early)) == {day(-29).isoformat(), day(-3).isoformat()}
    assert (late["from"], late["to"]) == (day(-29).isoformat(), day(10).isoformat())


async def test_ac24_day_object_has_totals_versions_statuses_and_clients(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    d = day(-1)
    rows = [
        ("v1", "/api/v1/rovers", "2xx", 40),
        ("v1", "/api/v1/rovers", "4xx", 2),
        ("v2", "/api/v2/photos", "2xx", 100),
        ("v2", "/api/v2/photos", "3xx", 7),
        ("v2", "/api/v2/photos", "429", 5),
        ("v2", "/api/v2/rovers", "5xx", 1),
    ]
    for version, route, status, n in rows:
        await insert_usage(session_factory, d, version, route, status, n)
    await insert_clients(session_factory, d, 12)

    body = (await admin.get(USAGE)).json()

    item = by_date(body)[d.isoformat()]
    assert set(item) >= {"date", "requests", "clients", "by_version", "by_status"}
    assert item["requests"] == 155
    assert item["clients"] == 12
    assert item["by_version"] == {"v1": 42, "v2": 113}
    assert item["by_status"] == {"2xx": 140, "3xx": 7, "4xx": 2, "429": 5, "5xx": 1}
    assert body["routes"] == []


async def test_ac24_day_without_a_clients_row_reports_zero_clients(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    await insert_usage(session_factory, day(-2), "v2", "/api/v2/rovers", "2xx", 3)

    item = by_date((await admin.get(USAGE)).json())[day(-2).isoformat()]

    assert item["clients"] == 0
    assert item["requests"] == 3


async def test_ac24_unmatched_rows_count_in_the_total_and_by_version_is_exactly_v1_and_v2(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    await insert_usage(session_factory, day(-1), "v2", "/api/v2/rovers", "2xx", 4)
    await insert_usage(session_factory, day(-1), "v2", "(unmatched)", "4xx", 6)

    item = by_date((await admin.get(USAGE)).json())[day(-1).isoformat()]

    assert item["requests"] == 10
    assert item["by_status"]["4xx"] == 6
    assert item["by_version"] == {"v1": 0, "v2": 10}


async def test_ac24_explicit_range_limits_the_days(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    for offset in (-6, -5, -4, -3, -2):
        await insert_usage(session_factory, day(offset), "v2", "/api/v2/rovers", "2xx", 1)

    response = await admin.get(
        USAGE, params={"from": day(-5).isoformat(), "to": day(-3).isoformat()}
    )

    body = response.json()
    assert (body["from"], body["to"]) == (day(-5).isoformat(), day(-3).isoformat())
    assert set(by_date(body)) == {day(-5).isoformat(), day(-4).isoformat(), day(-3).isoformat()}


# --- group=route -------------------------------------------------------------------------


async def test_ac24_group_route_sums_the_period_sorted_by_requests_descending(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    for offset in (-2, -1):
        await insert_usage(session_factory, day(offset), "v2", "/api/v2/photos", "2xx", 50)
        await insert_usage(session_factory, day(offset), "v2", "/api/v2/photos", "429", 3)
        await insert_usage(session_factory, day(offset), "v1", "/api/v1/rovers", "2xx", 70)
    await insert_usage(session_factory, day(-1), "v2", "/api/v2/rovers", "5xx", 1)

    body = (await admin.get(USAGE, params={"group": "route"})).json()

    assert body["routes"] == [
        {
            "api_version": "v1",
            "route": "/api/v1/rovers",
            "requests": 140,
            "by_status": {"2xx": 140, "3xx": 0, "4xx": 0, "429": 0, "5xx": 0},
        },
        {
            "api_version": "v2",
            "route": "/api/v2/photos",
            "requests": 106,
            "by_status": {"2xx": 100, "3xx": 0, "4xx": 0, "429": 6, "5xx": 0},
        },
        {
            "api_version": "v2",
            "route": "/api/v2/rovers",
            "requests": 1,
            "by_status": {"2xx": 0, "3xx": 0, "4xx": 0, "429": 0, "5xx": 1},
        },
    ]
    assert list(body["routes"][0]["by_status"]) == list(STATUS_CLASSES)
    assert len(body["days"]) == 2, "days are still returned with group=route"


async def test_ac24_group_route_returns_at_most_200_routes_keeping_the_busiest(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    total = MAX_ROUTES + 5
    async with session_factory() as session:
        for i in range(total):
            await session.execute(
                text(
                    "INSERT INTO api_usage_daily (day, api_version, route, status_class, requests) "
                    "VALUES (:d, 'v2', :r, '2xx', :n)"
                ),
                {"d": day(-1), "r": f"/api/v2/r{i:03d}", "n": i + 1},
            )
        await session.commit()

    body = (await admin.get(USAGE, params={"group": "route"})).json()

    routes = body["routes"]
    assert len(routes) == MAX_ROUTES
    assert routes[0]["requests"] == total
    assert routes[-1]["requests"] == total - MAX_ROUTES + 1
    assert [r["requests"] for r in routes] == sorted((r["requests"] for r in routes), reverse=True)


async def test_ac24_group_day_explicitly_gives_an_empty_routes_list(
    admin: httpx.AsyncClient, session_factory: Factory
) -> None:
    await insert_usage(session_factory, day(-1), "v2", "/api/v2/rovers", "2xx", 1)

    body = (await admin.get(USAGE, params={"group": "day"})).json()

    assert body["routes"] == []
    assert len(body["days"]) == 1


# --- validation --------------------------------------------------------------------------

INVALID = [
    pytest.param({"from": "2026-12-10", "to": "2026-12-09"}, id="from-after-to"),
    pytest.param({"from": "2025-12-31", "to": "2026-01-05"}, id="from-before-2026-01-01"),
    pytest.param({"from": "2026-01-01", "to": "2027-01-03"}, id="range-367-days"),
    pytest.param({"from": "2026-13-01"}, id="month-13"),
    pytest.param({"from": "yesterday"}, id="from-not-a-date"),
    pytest.param({"to": "12/10/2026"}, id="to-wrong-format"),
    pytest.param({"group": "week"}, id="group-unknown"),
    pytest.param({"group": ""}, id="group-empty"),
]


@pytest.mark.parametrize("params", INVALID)
async def test_ac24_invalid_parameters_return_validation_error(
    admin: httpx.AsyncClient, params: dict[str, str]
) -> None:
    response = await admin.get(USAGE, params=params)

    error = assert_error(response, 422, "validation_error")
    assert isinstance(error["details"], list) and error["details"]


async def test_ac24_from_after_default_to_returns_validation_error(
    admin: httpx.AsyncClient,
) -> None:
    response = await admin.get(USAGE, params={"from": day(5).isoformat()})

    assert_error(response, 422, "validation_error")


async def test_ac24_range_of_exactly_366_days_is_accepted(admin: httpx.AsyncClient) -> None:
    response = await admin.get(USAGE, params={"from": "2026-01-01", "to": "2027-01-02"})

    assert response.status_code == 200, response.text
    assert (response.json()["from"], response.json()["to"]) == ("2026-01-01", "2027-01-02")


async def test_ac24_from_on_the_lower_bound_2026_01_01_is_accepted(
    admin: httpx.AsyncClient,
) -> None:
    response = await admin.get(USAGE, params={"from": "2026-01-01", "to": "2026-01-01"})

    assert response.status_code == 200, response.text
    assert response.json()["from"] == response.json()["to"] == "2026-01-01"
