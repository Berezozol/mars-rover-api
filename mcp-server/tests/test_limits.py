"""AC-7: the largest allowed answers stay within 8 KB and mark what was cut.
AC-13: at most three concurrent requests to the API per process.
"""

import asyncio
import json

import httpx
import pytest
from api_fakes import (
    ROVERS,
    V2,
    call,
    call_json,
    cameras,
    dumps,
    mock_sol,
    photo,
    photo_detail,
    photo_list,
    photo_page,
    radiation,
    rovers_body,
    server,
    stats,
    stats_group,
    text_of,
    values_of,
    weather,
)
from mcp import Client

pytestmark = pytest.mark.unit

LIMIT = 8192
LONG_TITLE = "Марсоход смотрит на камни \U0001f916\U0001faa8 " * 100


async def sized(tool, args):
    result = await call(tool, args)
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert len(text.encode("utf-8")) <= LIMIT, len(text.encode("utf-8"))
    return json.loads(text)


async def test_ac7_search_with_25_long_titles_fits_and_marks_cut(api):
    items = [photo(i, title=LONG_TITLE) for i in range(1, 26)]
    api.get(f"{V2}/photos").respond(json=photo_page(items, total=10**6, per_page=25))

    data = await sized("search_photos", {"limit": 25})

    photos = photo_list(data)
    assert photos and data["total"] == 10**6
    for item in photos:
        assert len(item["title"]) <= 201
        assert item["credit"] == "NASA/JPL-Caltech"
    if len(photos) < 25:
        assert values_of(data, "truncated") and values_of(data, "truncated")[0]
    else:
        cut = all(p["title"].endswith(("…", "...")) for p in photos)
        assert cut or any(values_of(data, "truncated"))


async def test_ac7_long_source_title_is_cut_to_200_characters(api):
    api.get(f"{V2}/photos").respond(json=photo_page([photo(1, title=LONG_TITLE)]))

    data = await call_json("search_photos")

    title = photo_list(data)[0]["title"]
    assert len(title) <= 201
    assert title.startswith("Марсоход смотрит")


async def test_ac7_get_photo_with_huge_texts_fits(api):
    detail = photo_detail(
        1,
        title=LONG_TITLE,
        caption=LONG_TITLE * 20,
        extra={f"key_{i}": LONG_TITLE for i in range(50)},
        samples=list(range(1, 60)),
    )
    api.get(f"{V2}/photos/100001").respond(json=detail)

    data = await sized("get_photo", {"photo_id": 100001})

    assert "NASA/JPL-Caltech" in dumps(data)


async def test_ac7_list_rovers_with_all_rovers_fits(api):
    api.get(f"{V2}/rovers").respond(json=rovers_body())

    data = await sized("list_rovers", {})

    for slug in ROVERS:
        assert slug in dumps(data)


async def test_ac7_sol_report_with_every_camera_and_many_flags_fits(api):
    codes = {f"CURIOSITY_CAMERA_CODE_{i:02d}": 1_000_000 for i in range(30)}
    flags = [{"code": "out_of_range", "parameter": "pressure_pa", "count": i} for i in range(40)]
    mock_sol(
        api,
        cameras={"json": cameras(codes)},
        weather={"json": weather("curiosity", 1000) | {"flags": flags}},
        radiation={"json": radiation(1000)},
    )

    data = await sized("sol_report", {"rover": "curiosity", "sol": 1000})

    assert data["radiation"] is not None


@pytest.mark.parametrize("group_by", ["month", "camera"])
async def test_ac7_photo_stats_over_all_rovers_is_cut_and_marked(api, group_by):
    groups = [
        stats_group(
            slug,
            camera=f"FRONT_HAZCAM_LEFT_{i:03d}" if group_by == "camera" else None,
            period=f"{2004 + i // 12}-{i % 12 + 1:02d}" if group_by == "month" else None,
            total=1_000_000 + i,
        )
        for slug in ROVERS
        for i in range(180)
    ]
    api.get(f"{V2}/photos/stats").respond(json=stats(groups, group_by, total=10**9))

    data = await sized("photo_stats", {"group_by": group_by})

    assert data["total_photos"] == 10**9
    assert 0 < len(data["groups"]) < len(groups)
    assert data["truncated"]


class Gauge:
    """Async respx side effect that records how many requests are in flight."""

    def __init__(self):
        self.now = self.peak = self.total = 0

    async def __call__(self, request):
        self.now += 1
        self.total += 1
        self.peak = max(self.peak, self.now)
        try:
            await asyncio.sleep(0.02)
        finally:
            self.now -= 1
        path = request.url.path
        if path.endswith("/manifest"):
            return httpx.Response(200, json={"rover": {}, "sols": []})
        if path.endswith("/cameras"):
            return httpx.Response(200, json={"items": []})
        if path.endswith("/api/v2/photos"):
            return httpx.Response(200, json=photo_page([]))
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "Not found"}})


async def test_ac13_parallel_calls_never_exceed_three_requests(api):
    gauge = Gauge()
    api.route().mock(side_effect=gauge)

    async with Client(server()) as client:
        results = await asyncio.gather(
            client.call_tool("sol_report", {"rover": "curiosity", "sol": 1}),
            client.call_tool("sol_report", {"rover": "curiosity", "sol": 2}),
            *(client.call_tool("search_photos", {"sol": i}) for i in range(6)),
        )

    assert [r.is_error for r in results] == [False] * 8
    assert gauge.total == 14
    assert gauge.peak <= 3


async def test_ac13_limit_is_shared_by_the_whole_process(api):
    gauge = Gauge()
    api.route().mock(side_effect=gauge)

    async with Client(server()) as one, Client(server()) as two:
        await asyncio.gather(
            *(one.call_tool("search_photos", {"sol": i}) for i in range(5)),
            *(two.call_tool("search_photos", {"sol": i}) for i in range(5)),
        )

    assert gauge.total == 10
    assert gauge.peak <= 3
