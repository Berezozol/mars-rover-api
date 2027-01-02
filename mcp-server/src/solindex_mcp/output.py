"""Compact JSON answers of the tools, never larger than ``MAX_BYTES``."""

import json
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

from solindex_mcp.cameras import UNGROUPED_CODES, rover_groups
from solindex_mcp.client import invalid_response

MAX_BYTES = 8000
PAGE_URL = "https://solindex.net/photos/{}"
_MAX_TEXT = 200
_SHORT_TITLE = 80
_MAX_URL = 600
_MAX_FLAGS = 20
_MAX_WINDOW = 10_000  # the largest page * limit that search_photos accepts

# Number of items and a builder of the payload that keeps the first ``kept`` of them.
Shrink = tuple[int, Callable[[int], dict[str, Any]]]


def text(value: Any, limit: int = _MAX_TEXT) -> Any:
    """Shorten a string that came from the API."""
    if not isinstance(value, str):
        return value
    value = value.encode("utf-8", "replace").decode("utf-8")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _url(value: Any) -> str | None:
    """A cut URL would be a broken one, so a rejected URL is replaced by the reason."""
    if value is None:
        return None
    if isinstance(value, str) and len(value) > _MAX_URL:
        return "(omitted: URL too long)"
    if (
        not isinstance(value, str)
        or not value.startswith("https://")
        or any(char.isspace() or unicodedata.category(char)[0] == "C" for char in value)
    ):
        return "(omitted: not a safe https URL)"
    return value


def _photo_id(photo: dict[str, Any]) -> int:
    value = photo.get("id")
    if type(value) is not int:
        raise invalid_response()
    return value


def _pick(source: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {key: text(source.get(key)) for key in keys}


def _encode(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _fit(payload: dict[str, Any]) -> str | None:
    """The encoded payload, if it is within the size limit."""
    # Lone surrogates from the API cannot be written to stdout; they are replaced here.
    raw = _encode(payload).encode("utf-8", "replace")
    return raw.decode("utf-8") if len(raw) <= MAX_BYTES else None


def render(*payloads: dict[str, Any], shrink: Shrink | None = None) -> str:
    """Encode the first payload that fits, else the shrunk one with the most items."""
    for payload in payloads:
        if encoded := _fit(payload):
            return encoded
    best = None
    if shrink is not None:
        count, build = shrink
        low, high = 0, count - 1
        while low <= high:
            middle = (low + high) // 2
            if encoded := _fit(build(middle)):
                best, low = encoded, middle + 1
            else:
                high = middle - 1
    return best or _encode(
        {"truncated": True, "note": "The answer is too large. Narrow the request."}
    )


def _shrinking(payload: dict[str, Any], key: str, note: Callable[[int], str]) -> Shrink:
    """The payload with fewer items under ``key``, marked as truncated."""
    items = payload[key]

    def build(kept: int) -> dict[str, Any]:
        return {
            **payload,
            key: items[:kept],
            "truncated": True,
            "omitted": len(items) - kept,
            "note": note(kept),
        }

    return len(items), build


def _rover(rover: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "name", "status", "landing_date", "end_date", "max_sol", "max_date")
    result = _pick(rover, (*keys, "total_photos"))
    rover_id = str(rover.get("id"))
    result["camera_groups"] = rover_groups(rover_id)
    if rover_id in UNGROUPED_CODES:
        result["other_camera_codes"] = list(UNGROUPED_CODES[rover_id])
    return result


def rovers_answer(rovers: list[dict[str, Any]]) -> str:
    payload = {"rovers": [_rover(rover) for rover in rovers]}
    return render(payload, shrink=_shrinking(payload, "rovers", lambda _: "Ask for one rover."))


def _photo_row(photo: dict[str, Any], title_limit: int) -> dict[str, Any]:
    photo_id = _photo_id(photo)
    return {
        "id": photo_id,
        "rover": text(photo.get("rover")),
        "sol": photo.get("sol"),
        "earth_date": text(photo.get("earth_date")),
        "camera": text((photo.get("camera") or {}).get("code")),
        "title": text(photo.get("title"), title_limit),
        "page_url": PAGE_URL.format(photo_id),
        "credit": text(photo.get("credit")),
    }


def _resume_note(kept: int, total: int, page: int, limit: int) -> str:
    """How to get the photos that did not fit: page numbers depend on the limit."""
    skipped = (page - 1) * limit + kept  # offset of the first photo left out
    size, number = 1, skipped + 1
    for candidate in range(kept, 0, -1):
        if (skipped // candidate + 1) * candidate <= _MAX_WINDOW:
            size, number = candidate, skipped // candidate + 1
            break
    return (
        f"Only {kept} of {total} photos of this page fit. Page numbers depend on limit, so "
        f"recalculate page when you change it: for the rest use the smaller limit={size} with "
        f"page={number}, then the following pages (some photos may repeat)."
    )


def photos_answer(body: dict[str, Any], page: int, limit: int) -> str:
    def payload(title_limit: int) -> dict[str, Any]:
        rows = [_photo_row(photo, title_limit) for photo in body["items"]]
        return {"total": body["total"], "page": page, "photos": rows}

    short = payload(_SHORT_TITLE)
    count = len(short["photos"])
    shrink = _shrinking(short, "photos", lambda kept: _resume_note(kept, count, page, limit))
    return render(payload(_MAX_TEXT), short, shrink=shrink)


def photo_answer(photo: dict[str, Any]) -> str:
    camera = photo.get("camera") or {}
    images = photo.get("images") or {}
    photo_id = _photo_id(photo)
    location = photo.get("location")
    local_time = photo.get("local_time")
    keys = ("id", "rover", "sol", "earth_date", "taken_at", "sample_type", "title")
    payload = {
        **_pick(photo, (*keys, "width", "height", "site", "drive", "credit")),
        "camera": _pick(camera, ("code", "name")),
        "local_time": _pick(local_time, ("time", "kind", "planet")) if local_time else None,
        "location": _pick(location, ("sol", "site", "drive", "lat", "lon", "elev_geoid", "exact"))
        if location
        else None,
        "images": {size: _url(images.get(size)) for size in ("small", "medium", "large", "full")},
        "page_url": PAGE_URL.format(photo_id),
    }
    return render(payload)


def _stats(value: Any) -> Any:
    """A small object of numbers (min/max/mean and alike), or ``None``."""
    if not isinstance(value, dict):
        return None
    return {key: text(item, 20) for key, item in list(value.items())[:6]}


def weather_summary(weather: dict[str, Any]) -> dict[str, Any]:
    """The daily weather without hourly values and source files.

    A key the rover does not have is absent from the API answer and stays absent here.
    """
    stats = ("air_temp_c", "ground_temp_c", "pressure_pa", "humidity_pct", "wind", "uv_wm2")
    flags = {
        text(":".join(str(part) for part in (flag.get("code"), flag.get("parameter")) if part), 60)
        for flag in weather.get("flags") or []
        if flag.get("code")
    }
    return {
        **_pick(weather, (key for key in ("ls", "coverage", "hours_covered") if key in weather)),
        **{key: _stats(weather[key]) for key in stats if key in weather},
        "flags": sorted(flags)[:_MAX_FLAGS],
        "credit": text(weather.get("credit")),
    }


def radiation_summary(radiation: dict[str, Any]) -> dict[str, Any]:
    """The daily radiation dose without hourly values."""
    return {
        "dose_b_ugy_day": _stats(radiation.get("dose_b_ugy_day")),
        "dose_e_ugy_day": _stats(radiation.get("dose_e_ugy_day")),
        **_pick(radiation, ("count_rate_b_per_s", "coverage", "timing_caveat", "credit")),
        "citation": text(radiation.get("citation"), 400),
    }


def sol_answer(payload: dict[str, Any]) -> str:
    if payload["photos_by_camera"] is None:
        return render(payload)
    shrink = _shrinking(payload, "photos_by_camera", lambda _: "Some cameras did not fit.")
    return render(payload, shrink=shrink)


def _stats_row(group: dict[str, Any], full: bool) -> dict[str, Any]:
    keys = ["rover", "camera", "period", "total_photos"]
    if full:
        keys += ["sols_with_photos", "first_sol", "last_sol", "first_date", "last_date"]
    return {key: value for key, value in _pick(group, keys).items() if value is not None}


def stats_answer(body: dict[str, Any]) -> str:
    keys = ("group_by", "total_photos", "sols_with_photos", "first_date", "last_date")
    head = _pick(body, keys)
    full = {**head, "groups": [_stats_row(group, True) for group in body["groups"]]}
    slim = {
        **head,
        "groups": [_stats_row(group, False) for group in body["groups"]],
        "truncated": True,
        "note": "Sol and date ranges of the groups are left out to fit the size limit.",
    }
    note = "Not all groups fit; totals cover everything. Narrow rovers, cameras, sols or dates."
    return render(full, slim, shrink=_shrinking(slim, "groups", lambda _: note))
