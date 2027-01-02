"""Fake API v2 payloads (shapes from docs/openapi.json) and MCP call helpers."""

import json

from mcp import Client

from solindex_mcp.client import SolIndexClient
from solindex_mcp.server import create_server

BASE = "https://api.solindex.net"
V2 = f"{BASE}/api/v2"

TOOLS = {"list_rovers", "search_photos", "get_photo", "sol_report", "photo_stats"}
ROVERS = ["curiosity", "ingenuity", "opportunity", "perseverance", "spirit"]


def server(base=BASE):
    return create_server(SolIndexClient(base))


def text_of(result):
    return result.content[0].text


async def call(name, args=None, srv=None):
    async with Client(srv or server()) as client:
        return await client.call_tool(name, args or {})


async def call_json(name, args=None, srv=None):
    result = await call(name, args, srv)
    assert not result.is_error, text_of(result)
    return json.loads(text_of(result))


def error_body(code, message):
    return {"error": {"code": code, "message": message, "details": None}}


def walk(node):
    """Yield every dict and list inside a JSON value."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        yield node
        for value in node:
            yield from walk(value)


def photo_list(data):
    """The list of photo objects of a search answer, whatever its key is."""
    for node in walk(data):
        if isinstance(node, list) and node and isinstance(node[0], dict) and "id" in node[0]:
            return node
    return []


def values_of(data, key):
    return [n[key] for n in walk(data) if isinstance(n, dict) and key in n]


def dumps(data):
    return json.dumps(data, ensure_ascii=False)


def photo(i=1, rover="perseverance", title=None, code="NAVCAM_LEFT", sol=2031):
    base = f"https://mars.nasa.gov/mars2020-raw-images/pub/ods/surface/sol/{sol:05d}/NLF_{i}"
    return {
        "id": 100000 + i,
        "rover": rover,
        "sol": sol,
        "earth_date": "2026-11-06",
        "taken_at": "2026-11-06T12:16:25Z",
        "camera": {"code": code, "name": "Navigation Camera - Left"},
        "sample_type": "full",
        "title": title or f"Mars Perseverance Sol {sol}: Left Navigation Camera",
        "img_src": f"{base}_full.png",
        "images": {
            "small": f"{base}_320.jpg",
            "medium": f"{base}_800.jpg",
            "large": f"{base}_1200.jpg",
            "full": f"{base}_full.png",
        },
        "credit": "NASA/JPL-Caltech",
        "source": {"id": f"NLF_{i}", "link": f"https://mars.nasa.gov/raw-images/NLF_{i}"},
        "width": 1648,
        "height": 1200,
        "local_time": {"time": "11:25:43", "kind": "lmst", "planet": "mars"},
        "mast": {"azimuth": 309.89, "elevation": 16.9},
    }


def photo_page(photos, total=None, page=1, per_page=10):
    return {
        "items": photos,
        "page": page,
        "per_page": per_page,
        "total": len(photos) if total is None else total,
    }


def photo_detail(i=1, **overrides):
    data = photo(i) | {
        "caption": "A view from the mast.",
        "received_at": "2026-11-07T01:00:00Z",
        "site": 93,
        "drive": 1840,
        "extra": {"filter_name": "UNK"},
        "location": {
            "sol": 2020,
            "site": 93,
            "drive": 1840,
            "lat": 18.4447,
            "lon": 77.3951,
            "elev_geoid": -2489.7,
            "exact": True,
        },
        "in_sol": {"position": 17, "total": 52, "newer_id": 1, "older_id": 2},
        "flight": None,
        "samples": [],
    }
    return data | overrides


def rover(slug):
    active = slug in ("curiosity", "perseverance")
    return {
        "id": slug,
        "name": slug.capitalize(),
        "mission": "mars2020" if slug in ("perseverance", "ingenuity") else "msl",
        "launch_date": "2011-11-26",
        "landing_date": "2012-08-06",
        "end_date": None if active else "2019-02-13",
        "status": "active" if active else "complete",
        "max_sol": 4843,
        "max_date": "2026-11-06",
        "total_photos": 1234567,
        "cameras_count": 23,
        "last_synced_at": "2026-11-17T06:00:12Z",
        "data_source": "sync" if active else "archive",
    }


def rovers_body():
    return {"items": [rover(slug) for slug in ROVERS]}


def manifest(slug, sol, total=52):
    sols = []
    if total:
        sols = [
            {
                "sol": sol,
                "earth_date": "2015-05-30",
                "total_photos": total,
                "cameras": ["MAHLI", "NAV_LEFT_B"],
            }
        ]
    return {"rover": rover(slug), "sols": sols}


def cameras(counts):
    return {
        "items": [
            {"code": code, "name": f"{code} camera", "total_photos": n}
            for code, n in counts.items()
        ]
    }


def weather(slug, sol):
    stat = {"min": -82.4, "max": -18.9, "mean": -53.7}
    return {
        "rover": slug,
        "sol": sol,
        "earth_date": "2015-05-30",
        "ls": 52.4,
        "coverage": 0.61,
        "hours_covered": 24,
        "air_temp_c": stat,
        "pressure_pa": {"min": 708.3, "max": 745.1, "mean": 726.0},
        "humidity_pct": {"min": 0.0, "max": 14.6, "mean": 2.3},
        "ground_temp_c": {"min": -88.0, "max": 7.5, "mean": -40.2},
        "uv_wm2": {"max": 19.2, "mean": 5.1},
        "flags": [],
        "source_version": {"RMD": "P1"},
        "credit": "REMS / NASA PDS Atmospheres Node",
        "hours": [
            {"hour": h, "coverage": 0.5, "air_temp_c": -71.2, "pressure_pa": 735.4}
            for h in range(24)
        ],
        "source": {"files": [{"product": "RMD", "version": "P1", "file": "a", "link": "b"}]},
    }


def radiation(sol):
    return {
        "rover": "curiosity",
        "sol": sol,
        "earth_date": "2015-05-30",
        "dose_b_ugy_day": {"mean": 233.4, "min": 228.1, "max": 240.9},
        "dose_e_ugy_day": {"mean": 210.5, "min": 205.2, "max": 219.7},
        "count_rate_b_per_s": 7.012,
        "coverage": 0.92,
        "observations": {"used": 88, "dropped_qc": 1, "dropped_low_rate": 0, "dropped_invalid": 0},
        "timing_caveat": False,
        "source": {"file": "x.TXT", "link": "https://pds.example/x.TXT"},
        "credit": "MSL RAD (SwRI) / NASA PDS",
        "citation": "J. Peterson et al., NASA Planetary Data System, 2013.",
        "hours": [
            {"hour": h, "coverage": 0.9, "observations": 4, "dose_e_ugy_h": 6.61} for h in range(24)
        ],
    }


def stats(groups, group_by="camera", total=48209):
    return {
        "group_by": group_by,
        "total_photos": total,
        "sols_with_photos": 101,
        "first_date": "2021-06-01",
        "last_date": "2021-09-14",
        "groups": groups,
    }


def stats_group(slug="perseverance", camera=None, period=None, total=12345):
    return {
        "rover": slug,
        "camera": camera,
        "period": period,
        "total_photos": total,
        "sols_with_photos": 98,
        "first_sol": 100,
        "last_sol": 200,
        "first_date": "2021-06-01",
        "last_date": "2021-09-14",
    }


def mock_sol(api, slug="curiosity", sol=1000, **overrides):
    """Mock the four sub-requests of sol_report; `overrides` replace single responses."""
    routes = {
        "manifest": api.get(f"{V2}/rovers/{slug}/manifest"),
        "cameras": api.get(f"{V2}/rovers/{slug}/cameras"),
        "weather": api.get(f"{V2}/rovers/{slug}/weather/{sol}"),
        "radiation": api.get(f"{V2}/rovers/{slug}/radiation/{sol}"),
    }
    defaults = {
        "manifest": {"json": manifest(slug, sol)},
        "cameras": {"json": cameras({"MAHLI": 40, "NAV_LEFT_B": 12, "MARDI": 0})},
        "weather": {"json": weather(slug, sol)},
        "radiation": {"json": radiation(sol)},
    }
    for name, route in routes.items():
        spec = overrides.get(name, defaults[name])
        if isinstance(spec, Exception):
            route.mock(side_effect=spec)
        else:
            route.respond(**({"status_code": 200} | spec))
    return routes
