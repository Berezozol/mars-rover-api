"""AC-5: sol_report sub-requests, summaries and honest nulls."""

import httpx
import pytest
from api_fakes import (
    call,
    call_json,
    cameras,
    dumps,
    error_body,
    manifest,
    mock_sol,
    text_of,
    values_of,
    walk,
)

pytestmark = pytest.mark.unit

ARGS = {"rover": "curiosity", "sol": 1000}
PARTS = ["manifest", "cameras", "weather", "radiation"]
NOT_FOUND = {"status_code": 404, "json": error_body("sol_not_found", "Sol 1000 not found")}


def camera_counts(data):
    """Camera code -> photo count, for a mapping or a list of objects."""
    counts = {}
    for node in walk(data):
        if not isinstance(node, dict):
            continue
        code = node.get("code") or node.get("camera")
        number = node.get("total_photos", node.get("photos", node.get("count")))
        if isinstance(code, str):
            counts[code] = number
        for key, value in node.items():
            if key in ("MAHLI", "NAV_LEFT_B", "MARDI") and isinstance(value, int):
                counts[key] = value
    return counts


async def test_ac5_report_collects_four_requests_into_date_counts_weather_radiation(api):
    routes = mock_sol(api)

    data = await call_json("sol_report", ARGS)

    assert {name: r.call_count for name, r in routes.items()} == dict.fromkeys(PARTS, 1)
    assert len(api.calls) == 4
    params = routes["manifest"].calls.last.request.url.params
    assert (params["from_sol"], params["to_sol"]) == ("1000", "1000")
    assert routes["cameras"].calls.last.request.url.params["sol"] == "1000"

    assert data["earth_date"] == "2015-05-30"
    counts = camera_counts(data)
    assert counts["MAHLI"] == 40
    assert counts["NAV_LEFT_B"] == 12
    assert data["weather"]["air_temp_c"] == {"min": -82.4, "max": -18.9, "mean": -53.7}
    assert data["radiation"]["dose_e_ugy_day"] == {"mean": 210.5, "min": 205.2, "max": 219.7}
    assert values_of(data, "hours") == []


@pytest.mark.parametrize("missing", ["weather", "radiation"])
async def test_ac5_404_of_optional_part_is_null_and_the_rest_stays(api, missing):
    mock_sol(api, **{missing: NOT_FOUND})

    data = await call_json("sol_report", ARGS)

    assert data[missing] is None
    other = "radiation" if missing == "weather" else "weather"
    assert data[other] is not None
    assert camera_counts(data)["MAHLI"] == 40


async def test_ac5_rover_without_instruments_reports_null_weather_and_radiation(api):
    no_data = {"status_code": 404, "json": error_body("not_found", "Not found")}
    mock_sol(api, slug="spirit", weather=no_data, radiation=no_data)

    data = await call_json("sol_report", {"rover": "spirit", "sol": 1000})

    assert data["weather"] is None
    assert data["radiation"] is None


async def test_ac5_sol_without_data_is_null_and_not_zero(api):
    mock_sol(
        api,
        sol=99999,
        manifest={"json": manifest("curiosity", 99999, total=0)},
        cameras={"json": cameras({"MAHLI": 0, "NAV_LEFT_B": 0, "MARDI": 0})},
        weather=NOT_FOUND,
        radiation=NOT_FOUND,
    )

    data = await call_json("sol_report", {"rover": "curiosity", "sol": 99999})

    assert data["earth_date"] is None
    assert data["weather"] is None
    assert data["radiation"] is None
    zeros = [
        key
        for node in walk(data)
        if isinstance(node, dict)
        for key, value in node.items()
        if value == 0 and value is not False
    ]
    assert zeros == [], dumps(data)


@pytest.mark.parametrize("status", [429, 503, 500])
@pytest.mark.parametrize("part", PARTS)
async def test_ac5_server_failure_of_a_part_is_an_error_not_no_data(api, part, status):
    failure = {
        "status_code": status,
        "headers": {"Retry-After": "37"},
        "json": error_body("rate_limited" if status == 429 else "service_busy", "Busy"),
    }
    mock_sol(api, **{part: failure})

    result = await call("sol_report", ARGS)

    assert result.is_error, text_of(result)
    if status != 500:
        assert "37" in text_of(result)


@pytest.mark.parametrize("part", PARTS)
async def test_ac5_timeout_of_a_part_is_an_error_not_no_data(api, part):
    mock_sol(api, **{part: httpx.ReadTimeout("timed out")})

    result = await call("sol_report", ARGS)

    assert result.is_error, text_of(result)
