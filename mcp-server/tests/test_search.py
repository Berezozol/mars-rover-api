"""AC-2, AC-3: search_photos requests and answers; photo and stats parameter mapping."""

import pytest
from api_fakes import (
    V2,
    call,
    call_json,
    dumps,
    photo,
    photo_detail,
    photo_list,
    photo_page,
    rovers_body,
    stats,
    stats_group,
    text_of,
    values_of,
)

pytestmark = pytest.mark.unit

NAVCAM_CURIOSITY = {"NAV_LEFT_A", "NAV_LEFT_B", "NAV_RIGHT_A", "NAV_RIGHT_B"}


async def test_ac2_search_by_camera_group_sends_four_codes_and_returns_short_photos(api):
    items = [photo(i, rover="curiosity", code="NAV_LEFT_B", sol=1000) for i in range(1, 11)]
    route = api.get(f"{V2}/photos").respond(json=photo_page(items, total=137))

    data = await call_json(
        "search_photos", {"rovers": ["curiosity"], "cameras": ["navcam"], "sol": 1000}
    )

    assert route.call_count == 1 and len(api.calls) == 1
    params = route.calls.last.request.url.params
    assert params["rovers"] == "curiosity"
    assert sorted(params["camera"].split(",")) == sorted(NAVCAM_CURIOSITY)
    assert params["sol"] == "1000"
    assert params["per_page"] == "10"
    assert params["sort"] == "-sol"
    fields = set(params["fields"].split(","))
    assert {"rover", "sol", "earth_date", "camera", "title"} <= fields
    assert not fields & {"images", "source", "mast", "local_time"}

    assert data["total"] == 137
    assert data["page"] == 1
    photos = photo_list(data)
    assert [p["id"] for p in photos] == [p["id"] for p in items]
    first = photos[0]
    assert first["rover"] == "curiosity"
    assert first["sol"] == 1000
    assert first["earth_date"] == "2026-11-06"
    assert "NAV_LEFT_B" in dumps(first["camera"])
    assert first["title"] == items[0]["title"]
    assert first["credit"] == "NASA/JPL-Caltech"
    assert first["page_url"].startswith("https://")
    assert first["page_url"].endswith(f"/photos/{first['id']}")
    assert "/api/" not in first["page_url"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"sort": "newest"}, {"sort": "-taken_at"}),
        ({"sort": "oldest"}, {"sort": "taken_at"}),
        ({"page": 3}, {"page": "3"}),
        ({"sol_min": 10, "sol_max": 20}, {"sol_min": "10", "sol_max": "20"}),
        ({"earth_date": "2015-05-30"}, {"earth_date": "2015-05-30"}),
        (
            {"date_min": "2015-05-01", "date_max": "2015-05-30"},
            {"date_min": "2015-05-01", "date_max": "2015-05-30"},
        ),
        ({"rovers": ["curiosity", "perseverance"]}, {"rovers": "curiosity,perseverance"}),
        ({"cameras": ["MAHLI"], "rovers": ["curiosity"]}, {"camera": "MAHLI"}),
    ],
    ids=["newest", "oldest", "page", "sol-range", "date", "date-range", "rovers", "code"],
)
async def test_ac2_search_parameters_are_mapped_to_api_names(api, args, expected):
    route = api.get(f"{V2}/photos").respond(json=photo_page([photo(1)]))

    await call_json("search_photos", args)

    params = route.calls.last.request.url.params
    for key, value in expected.items():
        assert params[key] == value


async def test_ac2_camera_group_over_two_rovers_sends_codes_of_both(api):
    route = api.get(f"{V2}/photos").respond(json=photo_page([]))

    await call_json(
        "search_photos", {"rovers": ["curiosity", "perseverance"], "cameras": ["mastcam"]}
    )

    codes = sorted(route.calls.last.request.url.params["camera"].split(","))
    assert codes == ["MAST_LEFT", "MAST_RIGHT", "MCZ_LEFT", "MCZ_RIGHT"]


async def test_ac2_empty_result_keeps_zero_total_and_empty_list(api):
    api.get(f"{V2}/photos").respond(json=photo_page([]))

    data = await call_json("search_photos", {"sol": 99999})

    assert data["total"] == 0
    assert photo_list(data) == []


async def test_ac3_default_limit_is_ten(api):
    route = api.get(f"{V2}/photos").respond(json=photo_page([photo(1)]))

    await call_json("search_photos")

    assert route.calls.last.request.url.params["per_page"] == "10"


async def test_ac3_limit_25_returns_25_photos(api):
    items = [photo(i) for i in range(1, 26)]
    route = api.get(f"{V2}/photos").respond(json=photo_page(items, total=300, per_page=25))

    data = await call_json("search_photos", {"limit": 25})

    assert route.calls.last.request.url.params["per_page"] == "25"
    assert len(photo_list(data)) == 25


@pytest.mark.parametrize("limit", [500, 26, 0, -1])
async def test_ac3_limit_out_of_range_is_error_without_request(no_api, limit):
    result = await call("search_photos", {"limit": limit})

    assert result.is_error
    assert ("25" if limit > 25 else "1") in text_of(result)
    assert len(no_api.calls) == 0


async def test_ac2_get_photo_returns_details_of_one_photo(api):
    route = api.get(f"{V2}/photos/100001").respond(json=photo_detail(1))

    data = await call_json("get_photo", {"photo_id": 100001})

    assert route.call_count == 1 and len(api.calls) == 1
    body = dumps(data)
    for expected in (
        "100001",
        "2026-11-06T12:16:25Z",
        "1648",
        "1200",
        "NLF_1_full.png",
        "77.3951",
        "NASA/JPL-Caltech",
        "NAVCAM_LEFT",
    ):
        assert expected in body, expected
    assert values_of(data, "page_url")[0].endswith("/photos/100001")


async def test_ac2_list_rovers_returns_rovers_and_camera_groups(api):
    route = api.get(f"{V2}/rovers").respond(json=rovers_body())

    data = await call_json("list_rovers")

    assert route.call_count == 1 and len(api.calls) == 1
    entry = next(
        n for n in values_of(data, "rovers")[0] if isinstance(n, dict) and n["id"] == "curiosity"
    )
    assert entry["name"] == "Curiosity"
    assert entry["status"] == "active"
    assert entry["landing_date"] == "2012-08-06"
    assert entry["max_sol"] == 4843
    assert entry["max_date"] == "2026-11-06"
    assert entry["total_photos"] == 1234567
    body = dumps(data)
    for text in ("navcam", "NAV_LEFT_A", "NAVCAM_RIGHT", "pancam", "heli_color", "HELI_RTE"):
        assert text in body, text


async def test_ac2_list_rovers_with_rover_returns_only_that_rover(api):
    api.get(f"{V2}/rovers").respond(json=rovers_body())

    data = await call_json("list_rovers", {"rover": "spirit"})

    body = dumps(data)
    assert "Spirit" in body
    assert "Perseverance" not in values_of(data, "name")
    assert "Curiosity" not in values_of(data, "name")
    assert "NAVCAM_LEFT" not in body


async def test_ac2_photo_stats_maps_parameters_and_keeps_totals(api):
    groups = [stats_group(camera="NAVCAM_LEFT"), stats_group(camera="NAVCAM_RIGHT", total=77)]
    route = api.get(f"{V2}/photos/stats").respond(json=stats(groups))

    data = await call_json(
        "photo_stats",
        {
            "rovers": ["perseverance"],
            "cameras": ["navcam"],
            "group_by": "camera",
            "sol_min": 100,
            "sol_max": 200,
        },
    )

    assert route.call_count == 1 and len(api.calls) == 1
    params = route.calls.last.request.url.params
    assert params["rovers"] == "perseverance"
    assert sorted(params["camera"].split(",")) == ["NAVCAM_LEFT", "NAVCAM_RIGHT"]
    assert params["group_by"] == "camera"
    assert (params["sol_min"], params["sol_max"]) == ("100", "200")
    assert data["total_photos"] == 48209
    assert [g["total_photos"] for g in data["groups"]] == [12345, 77]
    assert [g["camera"] for g in data["groups"]] == ["NAVCAM_LEFT", "NAVCAM_RIGHT"]
    assert not data.get("truncated")


async def test_ac2_photo_stats_passes_date_range(api):
    route = api.get(f"{V2}/photos/stats").respond(json=stats([], group_by="month", total=0))

    await call_json(
        "photo_stats",
        {"group_by": "month", "date_min": "2024-01-01", "date_max": "2024-12-31"},
    )

    params = route.calls.last.request.url.params
    assert (params["date_min"], params["date_max"]) == ("2024-01-01", "2024-12-31")
    assert "camera" not in params
