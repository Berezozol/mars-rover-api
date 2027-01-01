"""Limits on routes.json (docs/proposals/site-404.md, section 6, "limits").

A value exactly at a limit -> the table works (/nope is 404, a valid path is 200). One over ->
the table is dropped as a whole: 200 on any interface path and exactly one WARNING in the log.
"""

import json
from pathlib import Path

import pytest

from app.api.frontend import (
    _MAX_PARAM_LENGTH,
    ROUTES_MAX_BYTES,
    ROUTES_MAX_COUNT,
    ROUTES_MAX_ENUM,
    ROUTES_MAX_INT,
    ROUTES_MAX_PARAMS,
    ROUTES_MAX_PATTERN_LENGTH,
    ROUTES_MAX_ROUTE_LENGTH,
    ROUTES_MAX_SEGMENTS,
)
from app.core.config import Settings
from tests._site_build import (
    ROUTES_JSON,
    LogCapture,
    client_for,
    dispose,
    make_app,
    write_build,
)

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db")]

MARKER = "SITE-404-LIMITS-MARKER"
INT64_MAX = ROUTES_MAX_INT


def _one_param(**spec: object) -> dict[str, object]:
    return {"version": 1, "routes": ["/n/{v}"], "params": {"v": spec}}


def _padded(routes: object, size: int) -> str:
    """Valid JSON of exactly ``size`` bytes: the document plus a whitespace tail."""
    text = json.dumps(routes)
    assert len(text) <= size
    return text + " " * (size - len(text))


# Each case: (routes.json content, a path that the table accepts) built at / over the limit.
def _bytes(over: int) -> tuple[object, str]:
    return _padded(ROUTES_JSON, ROUTES_MAX_BYTES + over), "/search"


def _count(over: int) -> tuple[object, str]:
    routes = ["/ok", *(f"/r{i}" for i in range(ROUTES_MAX_COUNT - 1 + over))]
    return {"version": 1, "routes": routes, "params": {}}, "/ok"


def _route_length(over: int) -> tuple[object, str]:
    route = "/" + "a" * (ROUTES_MAX_ROUTE_LENGTH - 1 + over)
    assert len(route) == ROUTES_MAX_ROUTE_LENGTH + over
    return {"version": 1, "routes": [route], "params": {}}, route


def _segments(over: int) -> tuple[object, str]:
    route = "/a" * (ROUTES_MAX_SEGMENTS + over)
    return {"version": 1, "routes": [route], "params": {}}, route


def _params(over: int) -> tuple[object, str]:
    params = {f"p{i}": {"pattern": "^x$"} for i in range(ROUTES_MAX_PARAMS + over)}
    return {"version": 1, "routes": ["/ok"], "params": params}, "/ok"


def _param_name(over: int) -> tuple[object, str]:
    name = "p" * (_MAX_PARAM_LENGTH + over)
    routes = {"version": 1, "routes": [f"/n/{{{name}}}"], "params": {name: {"pattern": "^1$"}}}
    return routes, "/n/1"


def _pattern(over: int) -> tuple[object, str]:
    # "$" repeated is a valid regex that still means "digits only".
    pattern = "^[0-9]+" + "$" * (ROUTES_MAX_PATTERN_LENGTH + over - len("^[0-9]+"))
    assert len(pattern) == ROUTES_MAX_PATTERN_LENGTH + over
    return _one_param(pattern=pattern), "/n/1"


def _enum_count(over: int) -> tuple[object, str]:
    values = [f"v{i}" for i in range(ROUTES_MAX_ENUM + over)]
    return _one_param(enum=values), "/n/v0"


def _enum_value(over: int) -> tuple[object, str]:
    long_value = "a" * (_MAX_PARAM_LENGTH + over)
    return _one_param(enum=["ok", long_value]), "/n/ok"


LIMITS = [
    pytest.param(_bytes, "ROUTES_MAX_BYTES", id="file-bytes"),
    pytest.param(_count, "ROUTES_MAX_COUNT", id="routes-count"),
    pytest.param(_route_length, "ROUTES_MAX_ROUTE_LENGTH", id="route-length"),
    pytest.param(_segments, "ROUTES_MAX_SEGMENTS", id="route-segments"),
    pytest.param(_params, "ROUTES_MAX_PARAMS", id="params-count"),
    pytest.param(_param_name, "_MAX_PARAM_LENGTH", id="param-name-length"),
    pytest.param(_pattern, "ROUTES_MAX_PATTERN_LENGTH", id="pattern-length"),
    pytest.param(_enum_count, "ROUTES_MAX_ENUM", id="enum-count"),
    pytest.param(_enum_value, "_MAX_PARAM_LENGTH", id="enum-value-length"),
]


async def _run(
    settings: Settings, tmp_path: Path, routes: object, paths: list[str]
) -> tuple[list[int], list[str]]:
    """Statuses of ``paths`` (several rounds, to see the log is not repeated) and warnings."""
    dist = write_build(
        tmp_path / "dist", MARKER, routes=None if isinstance(routes, bytes) else routes
    )
    if isinstance(routes, bytes):
        (dist / "routes.json").write_bytes(routes)
    with LogCapture("app.api.frontend") as log:
        application = make_app(settings, dist, tmp_path / "mer-images")
        try:
            async with client_for(application) as client:
                statuses = [(await client.get(p)).status_code for p in paths]
                for p in paths:
                    await client.get(p)
        finally:
            await dispose(application)
    return statuses, [r.getMessage() for r in log.routes_warnings()]


@pytest.mark.parametrize(("build", "limit_name"), LIMITS)
async def test_limit_value_exactly_at_the_limit_keeps_the_table(
    settings: Settings, tmp_path: Path, build: object, limit_name: str
) -> None:
    routes, valid_path = build(0)  # type: ignore[operator]

    statuses, warnings = await _run(settings, tmp_path, routes, [valid_path, "/nope"])

    assert statuses == [200, 404]
    assert warnings == []


@pytest.mark.parametrize(("build", "limit_name"), LIMITS)
async def test_limit_value_one_over_drops_the_table_with_one_warning(
    settings: Settings, tmp_path: Path, build: object, limit_name: str
) -> None:
    routes, valid_path = build(1)  # type: ignore[operator]

    statuses, warnings = await _run(settings, tmp_path, routes, [valid_path, "/nope", "/rovers/x"])

    assert statuses == [200, 200, 200]
    assert len(warnings) == 1, warnings
    assert "routes.json" in warnings[0]
    assert limit_name in warnings[0], warnings[0]


async def test_limit_enum_value_of_64_chars_matches_in_a_path(
    settings: Settings, tmp_path: Path
) -> None:
    value = "a" * _MAX_PARAM_LENGTH
    routes, _ = _enum_value(0)

    statuses, _w = await _run(settings, tmp_path, routes, [f"/n/{value}", f"/n/{value}b"])

    assert statuses == [200, 404]


async def test_limit_file_over_64_kib_with_a_long_whitespace_tail_is_200(
    settings: Settings, tmp_path: Path
) -> None:
    assert ROUTES_MAX_BYTES == 65536
    routes = _padded(ROUTES_JSON, 2 * ROUTES_MAX_BYTES)

    statuses, warnings = await _run(settings, tmp_path, routes, ["/search", "/nope"])

    assert statuses == [200, 200]
    assert len(warnings) == 1, warnings
    assert "ROUTES_MAX_BYTES" in warnings[0], warnings[0]


# --- max: an int (not a bool) in 0..2**63-1 ----------------------------------------------------


@pytest.mark.parametrize("max_value", [0, 1, INT64_MAX], ids=["zero", "one", "int64-max"])
async def test_limit_max_in_range_keeps_the_table(
    settings: Settings, tmp_path: Path, max_value: int
) -> None:
    routes = _one_param(pattern="^[0-9]+$", max=max_value)

    statuses, warnings = await _run(settings, tmp_path, routes, ["/n/0", "/n/abc", "/nope"])

    assert statuses == [200, 404, 404]
    assert warnings == []


async def test_limit_max_at_int64_max_still_cuts_a_larger_value(
    settings: Settings, tmp_path: Path
) -> None:
    routes = _one_param(pattern="^[0-9]+$", max=INT64_MAX)

    statuses, _w = await _run(
        settings, tmp_path, routes, [f"/n/{INT64_MAX}", f"/n/{INT64_MAX + 1}"]
    )

    assert statuses == [200, 404]


_OUTSIDE = "max is outside 0..ROUTES_MAX_INT="
_SHAPE = "max must be an integer"


@pytest.mark.parametrize(
    ("max_raw", "reason"),
    [
        pytest.param("-1", _OUTSIDE, id="negative"),
        pytest.param(str(2**63), _OUTSIDE, id="int64-max-plus-1"),
        pytest.param("true", _SHAPE, id="true"),
        pytest.param("false", _SHAPE, id="false"),
        pytest.param("1.5", _SHAPE, id="float"),
        pytest.param('"5"', _SHAPE, id="string"),
    ],
)
async def test_limit_max_out_of_range_or_not_int_drops_the_table(
    settings: Settings, tmp_path: Path, max_raw: str, reason: str
) -> None:
    raw = (
        '{"version": 1, "routes": ["/n/{v}"],'
        f' "params": {{"v": {{"pattern": "^[0-9]+$", "max": {max_raw}}}}}}}'
    )

    statuses, warnings = await _run(settings, tmp_path, raw, ["/n/1", "/nope"])

    assert statuses == [200, 200]
    assert len(warnings) == 1, warnings
    assert reason in warnings[0], warnings[0]


# --- content that is not a usable document ------------------------------------------------------

_VALID = json.dumps(ROUTES_JSON)
_NESTING = b"[" * 20_000  # well under 64 KiB, far over the parser's recursion depth


@pytest.mark.parametrize(
    "routes",
    [
        pytest.param(_NESTING, id="deep-nesting-open-brackets"),
        pytest.param(_NESTING + b"]" * 20_000, id="deep-nesting-balanced"),
        pytest.param(b"\xef\xbb\xbf" + _VALID.encode(), id="utf8-bom"),
        pytest.param(_VALID.encode()[:-3] + b"\xff\xfe}", id="broken-utf8"),
        pytest.param(_VALID.replace('"version": 1', '"version": true'), id="version-true"),
        pytest.param(_VALID.replace('"version": 1', '"version": 1.0'), id="version-float"),
    ],
)
async def test_limit_unusable_content_drops_the_table_with_one_warning(
    settings: Settings, tmp_path: Path, routes: object
) -> None:
    statuses, warnings = await _run(settings, tmp_path, routes, ["/search", "/nope"])

    assert statuses == [200, 200]
    assert len(warnings) == 1, warnings
    assert "routes.json" in warnings[0]
