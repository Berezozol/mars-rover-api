"""Real HTTP 404 for unknown web-interface paths (docs/proposals/site-404.md, AC-1..AC-7).

The build is faked in ``tmp_path`` with the ``routes.json`` of section 6 of the proposal.
A path that matches a route -> 200, otherwise 404; the body is the same ``index.html``.
"""

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from tests._site_build import (
    ROUTES_JSON,
    LogCapture,
    client_for,
    dispose,
    index_html,
    make_app,
    raw_get,
    write_build,
)

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db")]

MARKER = "SITE-404-FAKE-BUILD-MARKER"
INDEX = index_html(MARKER)

VALID_PATHS = [
    pytest.param("/", id="root"),
    pytest.param("/rovers/curiosity", id="rover"),
    pytest.param("/rovers/curiosity/timeline", id="timeline"),
    pytest.param("/rovers/curiosity/map", id="map"),
    pytest.param("/rovers/curiosity/flights", id="flights"),
    pytest.param("/rovers/curiosity/samples", id="rover-samples"),
    pytest.param("/rovers/curiosity/sols/1000/conditions", id="conditions"),
    pytest.param("/photos/1", id="photo"),
    pytest.param("/data", id="data"),
    pytest.param("/data/samples", id="data-samples"),
    pytest.param("/data/radiation", id="data-radiation"),
    pytest.param("/data/weather", id="data-weather"),
    pytest.param("/search", id="search"),
    pytest.param("/stats", id="stats"),
    pytest.param("/status", id="status"),
    pytest.param("/keys", id="keys"),
    pytest.param("/keys/confirm", id="keys-confirm"),
    pytest.param("/keys/manage", id="keys-manage"),
    pytest.param("/keys/delete", id="keys-delete"),
]

INVALID_PATHS = [
    pytest.param("/nope", id="unknown-top"),
    pytest.param("/rovers", id="rovers-list"),
    pytest.param("/rovers/curiosity/nope", id="unknown-rover-page"),
    pytest.param("/photos/abc", id="photo-not-number"),
    pytest.param("/photos/0", id="photo-zero"),
    pytest.param("/rovers/curiosity/sols/-1/conditions", id="sol-negative"),
    pytest.param("/rovers/curiosity/sols/2147483648/conditions", id="sol-over-max"),
    pytest.param("/data/nope", id="data-unknown-set"),
    pytest.param("/keys/nope", id="keys-unknown"),
    pytest.param("/search/extra", id="search-extra-part"),
]


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    return write_build(tmp_path / "dist", MARKER)


@pytest.fixture
async def ui_app(settings: Settings, dist: Path, tmp_path: Path) -> AsyncIterator[FastAPI]:
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        yield application
    finally:
        await dispose(application)


@pytest.fixture
async def ui(ui_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(ui_app) as client:
        yield client


# --- AC-1 / AC-2 --------------------------------------------------------------------------


@pytest.mark.parametrize("path", VALID_PATHS)
async def test_ac1_known_route_is_200_with_index_html(ui: httpx.AsyncClient, path: str) -> None:
    response = await ui.get(path)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == INDEX
    assert response.headers.get("cache-control") == "no-cache"
    assert response.headers.get("etag")


def _template_of(path: str, templates: list[str]) -> str | None:
    """The template of ``routes.json`` that a valid example path instantiates."""
    parts = [p for p in path.split("/") if p]
    for template in templates:
        expected = [p for p in template.split("/") if p]
        if len(expected) == len(parts) and all(
            e.startswith("{") or e == a for e, a in zip(expected, parts, strict=True)
        ):
            # Literal-only templates win over a parameter one (``/data`` vs ``/data/{x}`` differ
            # in length anyway, so the first fit is the only fit here).
            return template
    return None


def test_ac1_the_list_covers_every_one_of_the_17_route_templates() -> None:
    routes = ROUTES_JSON["routes"]
    assert isinstance(routes, list)
    assert len(routes) == 17
    templates = [str(r) for r in routes]

    covered = {_template_of(str(p.values[0]), templates) for p in VALID_PATHS}

    assert None not in covered, "a VALID_PATHS example matches no template"
    assert set(templates) - covered == set()


@pytest.mark.parametrize("path", INVALID_PATHS)
async def test_ac2_unknown_path_is_404_with_the_same_index_html(
    ui: httpx.AsyncClient, path: str
) -> None:
    response = await ui.get(path)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == INDEX
    assert response.headers.get("cache-control") == "no-cache"


async def test_ac2_known_and_unknown_pages_have_the_same_body(ui: httpx.AsyncClient) -> None:
    ok = await ui.get("/search")
    missing = await ui.get("/nope")

    assert ok.content == missing.content


@pytest.mark.parametrize(
    ("path", "status"),
    [
        pytest.param("/rovers/curiosity/sols/0/conditions", 200, id="sol-zero"),
        pytest.param("/rovers/curiosity/sols/2147483647/conditions", 200, id="sol-max"),
        pytest.param("/rovers/curiosity/sols/01/conditions", 404, id="sol-leading-zero"),
        pytest.param("/rovers/curiosity/sols/1.5/conditions", 404, id="sol-fraction"),
        pytest.param("/photos/9999999999", 200, id="photo-ten-digits"),
        pytest.param("/photos/10000000000", 404, id="photo-eleven-digits"),
        pytest.param("/photos/999999999", 200, id="photo-nonexistent-is-still-200"),
        pytest.param("/data/Weather", 404, id="enum-is-case-sensitive"),
        pytest.param("/Rovers/curiosity", 404, id="literal-is-case-sensitive"),
    ],
)
async def test_ac2_parameter_constraints_decide_200_or_404(
    ui: httpx.AsyncClient, path: str, status: int
) -> None:
    response = await ui.get(path)

    assert response.status_code == status
    assert response.text == INDEX


# --- AC-3 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/rovers/foo", "/rovers/foo/timeline", "/rovers/foo/sols/1/conditions"],
    ids=["rover", "timeline", "conditions"],
)
async def test_ac3_unknown_rover_is_404(ui: httpx.AsyncClient, path: str) -> None:
    response = await ui.get(path)

    assert response.status_code == 404
    assert response.text == INDEX


@pytest.mark.parametrize(
    "path",
    [
        "/rovers/Curiosity",
        "/rovers/CURIOSITY",
        "/rovers/Perseverance/timeline",
        "/rovers/SPIRIT/map",
        "/rovers/Opportunity/sols/5/conditions",
    ],
    ids=["title-case", "upper-case", "perseverance-timeline", "spirit-map", "opportunity-sol"],
)
async def test_ac3_known_rover_in_any_case_is_200(ui: httpx.AsyncClient, path: str) -> None:
    response = await ui.get(path)

    assert response.status_code == 200
    assert response.text == INDEX


# --- AC-4 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "status"),
    [
        pytest.param("/search/", 200, id="trailing-slash"),
        pytest.param("//search", 200, id="leading-double-slash"),
        pytest.param("/search//", 200, id="trailing-double-slash"),
        pytest.param("/rovers/curiosity/", 200, id="rover-trailing-slash"),
        pytest.param("/rovers//curiosity", 200, id="empty-part-inside"),
        pytest.param("//", 200, id="only-slashes-is-root"),
        pytest.param("/rovers/%63uriosity", 200, id="percent-encoded-rover"),
        pytest.param("/%73earch", 200, id="percent-encoded-literal"),
        pytest.param("/Search", 404, id="literal-case"),
        pytest.param("/search/x/", 404, id="extra-part-with-slash"),
    ],
)
async def test_ac4_path_variations_follow_the_frontend_matcher(
    ui_app: FastAPI, path: str, status: int
) -> None:
    code, _headers, body = await raw_get(ui_app, path)

    assert code == status
    assert body.decode() == INDEX


@pytest.mark.parametrize(
    ("url", "status"),
    [
        pytest.param("/rovers/%63uriosity", 200, id="encoded-rover"),
        pytest.param("/rovers/curiosity/%74imeline", 200, id="encoded-timeline"),
        pytest.param("/Search", 404, id="literal-case"),
        pytest.param("/search/?q=1", 200, id="query-is-ignored"),
        pytest.param("/nope?x=/search", 404, id="query-does-not-match"),
    ],
)
async def test_ac4_path_variations_over_http(ui: httpx.AsyncClient, url: str, status: int) -> None:
    response = await ui.get(url)

    assert response.status_code == status
    assert response.text == INDEX


@pytest.mark.parametrize(
    ("path", "raw_path", "status"),
    [
        # An encoded slash is one part of the raw path (2 parts: rover "curiosity/timeline"),
        # while the decoded scope["path"] looks like the valid /rovers/curiosity/timeline.
        pytest.param(
            "/rovers/curiosity/timeline",
            "/rovers/curiosity%2Ftimeline",
            404,
            id="encoded-slash-decoded-path-would-match",
        ),
        pytest.param("/rovers/curiosity/timeline", "/rovers/curiosity%2ftimeline", 404, id="lower"),
        # Broken escapes stay as they are (decodeURIComponent would throw): no route matches.
        pytest.param("/%E0%A4%A", "/%E0%A4%A", 404, id="truncated-escape"),
        pytest.param("/rovers/%FF", "/rovers/%FF", 404, id="invalid-utf8-rover"),
        pytest.param("/photos/%zz", "/photos/%zz", 404, id="not-hex-photo-id"),
        # Control: the decoded and the raw path agree on a valid escape.
        pytest.param("/rovers/curiosity", "/rovers/%63uriosity", 200, id="valid-escape-control"),
    ],
)
async def test_ac4_raw_path_not_the_decoded_one_decides(
    ui_app: FastAPI, path: str, raw_path: str, status: int
) -> None:
    code, _headers, body = await raw_get(ui_app, path, raw_path=raw_path)

    assert code == status
    assert body.decode() == INDEX


# --- AC-5 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", VALID_PATHS[:4] + VALID_PATHS[-2:])
async def test_ac5_head_on_known_route_is_200_without_body(
    ui: httpx.AsyncClient, path: str
) -> None:
    response = await ui.head(path)

    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers.get("cache-control") == "no-cache"


@pytest.mark.parametrize("path", INVALID_PATHS)
async def test_ac5_head_on_unknown_path_is_404_without_body(
    ui: httpx.AsyncClient, path: str
) -> None:
    response = await ui.head(path)

    assert response.status_code == 404
    assert response.content == b""
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("path", ["/", "/rovers/curiosity/timeline", "/photos/1"])
async def test_ac5_if_none_match_with_current_etag_on_known_route_is_304(
    ui: httpx.AsyncClient, path: str
) -> None:
    etag = (await ui.get(path)).headers["etag"]

    response = await ui.get(path, headers={"If-None-Match": etag})

    assert response.status_code == 304
    assert response.content == b""


@pytest.mark.parametrize("path", [p.values[0] for p in INVALID_PATHS[:5]])
async def test_ac5_if_none_match_on_unknown_path_is_404_not_304(
    ui: httpx.AsyncClient, path: str
) -> None:
    etag = (await ui.get("/")).headers["etag"]  # the validator of the very same index.html

    response = await ui.get(path, headers={"If-None-Match": etag})

    assert response.status_code == 404
    assert response.text == INDEX


async def test_ac5_if_none_match_wildcard_on_unknown_path_is_404(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/nope", headers={"If-None-Match": "*"})

    assert response.status_code == 404


async def test_ac5_head_if_none_match_on_unknown_path_is_404(ui: httpx.AsyncClient) -> None:
    etag = (await ui.get("/")).headers["etag"]

    response = await ui.head("/nope", headers={"If-None-Match": etag})

    assert response.status_code == 404
    assert response.content == b""


async def test_ac5_stale_etag_on_known_route_is_200(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/", headers={"If-None-Match": '"stale-validator"'})

    assert response.status_code == 200
    assert response.text == INDEX


# --- AC-6 ---------------------------------------------------------------------------------


async def test_ac6_existing_asset_is_still_immutable(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/assets/x.js")

    assert response.status_code == 200
    assert response.text == "console.log('x');\n"
    assert response.headers.get("cache-control") == "public, max-age=31536000, immutable"


async def test_ac6_missing_asset_is_404_without_index_html(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/assets/missing.js")

    assert response.status_code == 404
    assert MARKER not in response.text


async def test_ac6_top_level_file_is_served_as_before(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/favicon.svg")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.headers.get("cache-control") == "public, max-age=3600"
    assert MARKER not in response.text


async def test_ac6_unknown_api_v2_path_is_still_json_404(ui: httpx.AsyncClient) -> None:
    response = await ui.get("/api/v2/nope")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "not_found"
    assert MARKER not in response.text


@pytest.mark.parametrize("path", ["/search", "/nope"], ids=["known-route", "unknown-path"])
async def test_ac6_post_on_interface_path_is_json_404_of_v2(
    ui: httpx.AsyncClient, path: str
) -> None:
    response = await ui.post(path)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "not_found"


async def test_ac6_api_and_health_are_not_taken_by_the_route_table(ui: httpx.AsyncClient) -> None:
    rovers = await ui.get("/api/v2/rovers")
    health = await ui.get("/health")

    assert rovers.status_code == 200
    assert rovers.headers["content-type"].startswith("application/json")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "db": "ok"}


# --- AC-7 ---------------------------------------------------------------------------------

_UNKNOWN_VERSION = {**ROUTES_JSON, "version": 2}

NO_TABLE_BUILDS = [
    pytest.param(None, id="missing-file"),
    pytest.param("{ this is not json", id="broken-json"),
    pytest.param("", id="empty-file"),
    pytest.param(json.dumps(_UNKNOWN_VERSION), id="unknown-version"),
    # Well-formed JSON of the wrong shape: still no table, 200 everywhere, one warning.
    pytest.param(json.dumps([1, 2]), id="root-not-an-object"),
    pytest.param(json.dumps({**ROUTES_JSON, "routes": "/search"}), id="routes-not-a-list"),
    pytest.param(json.dumps({**ROUTES_JSON, "routes": ["/rovers/{nope}"]}), id="unknown-param"),
    pytest.param(
        json.dumps({**ROUTES_JSON, "params": {**ROUTES_JSON["params"], "sol": {"pattern": "("}}}),  # type: ignore[dict-item]
        id="invalid-regex",
    ),
    pytest.param(
        json.dumps({**ROUTES_JSON, "params": {**ROUTES_JSON["params"], "sol": {}}}),  # type: ignore[dict-item]
        id="param-without-kind-pattern-enum",
    ),
]


@pytest.mark.parametrize("routes", NO_TABLE_BUILDS)
async def test_ac7_build_without_usable_routes_json_answers_200_on_any_path(
    settings: Settings, tmp_path: Path, routes: str | None
) -> None:
    dist = write_build(tmp_path / "dist", MARKER, routes=routes)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        async with client_for(application) as client:
            codes = {
                path: (await client.get(path)).status_code
                for path in ("/", "/nope", "/rovers/foo", "/photos/abc", "/search/extra")
            }
            body = (await client.get("/rovers/foo")).text
    finally:
        await dispose(application)

    assert codes == dict.fromkeys(codes, 200)
    assert body == INDEX


@pytest.mark.parametrize("routes", NO_TABLE_BUILDS)
async def test_ac7_build_without_usable_routes_json_logs_one_warning(
    settings: Settings, tmp_path: Path, routes: str | None
) -> None:
    dist = write_build(tmp_path / "dist", MARKER, routes=routes)
    with LogCapture("app.api.frontend") as log:
        application = make_app(settings, dist, tmp_path / "mer-images")
        try:
            async with client_for(application) as client:
                for path in ("/", "/nope", "/rovers/foo", "/search"):
                    await client.get(path)
        finally:
            await dispose(application)

    warnings = log.routes_warnings()
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert "routes.json" in warnings[0].getMessage()


async def test_ac7_build_with_a_valid_routes_json_logs_no_warning(
    settings: Settings, dist: Path, tmp_path: Path
) -> None:
    with LogCapture("app.api.frontend") as log:
        application = make_app(settings, dist, tmp_path / "mer-images")
        try:
            async with client_for(application) as client:
                await client.get("/nope")
                await client.get("/")
        finally:
            await dispose(application)

    assert log.routes_warnings() == []


# --- limits of parameter values -------------------------------------------------------------


def _custom_routes(**params: object) -> dict[str, object]:
    return {"version": 1, "routes": ["/n/{v}"], "params": {"v": params}}


async def _statuses(
    settings: Settings, tmp_path: Path, routes: object, paths: list[str]
) -> list[int]:
    dist = write_build(tmp_path / "dist", MARKER, routes=routes)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        return [(await raw_get(application, path))[0] for path in paths]
    finally:
        await dispose(application)


@pytest.mark.parametrize(
    ("routes", "value", "status"),
    [
        pytest.param(ROUTES_JSON, "1" * 65, 404, id="photo-id-65-digits"),
        pytest.param(_custom_routes(pattern="^[0-9]+$"), "1" * 64, 200, id="64-chars-is-allowed"),
        pytest.param(_custom_routes(pattern="^[0-9]+$"), "1" * 65, 404, id="65-chars-no-match"),
        pytest.param(
            _custom_routes(pattern="^[0-9]+$", max=2147483647),
            "1" * 5000,
            404,
            id="5000-digits-max",
        ),
        pytest.param(_custom_routes(pattern="^.+$"), "a" * 5000, 404, id="5000-chars-free-pattern"),
    ],
)
async def test_ac7_parameter_value_over_64_chars_is_404_not_500(
    settings: Settings, tmp_path: Path, routes: object, value: str, status: int
) -> None:
    path = f"/photos/{value}" if routes is ROUTES_JSON else f"/n/{value}"

    assert await _statuses(settings, tmp_path, routes, [path]) == [status]


async def test_ac7_pattern_is_ascii_only_arabic_indic_digits_do_not_match(
    settings: Settings, tmp_path: Path
) -> None:
    routes = {"version": 1, "routes": ["/photos/{n}"], "params": {"n": {"pattern": r"^\d+$"}}}

    codes = await _statuses(settings, tmp_path, routes, ["/photos/12", "/photos/١٢"])

    assert codes == [200, 404]


# --- the table follows routes.json changed in place ----------------------------------------


def _replace_routes(dist: Path, routes: object, *, mtime_ns: int) -> None:
    file = dist / "routes.json"
    file.write_text(json.dumps(routes), encoding="utf-8")
    os.utime(file, ns=(mtime_ns, mtime_ns))  # a distinct mtime_ns whatever the FS granularity


async def test_ac7_routes_json_replaced_in_place_is_picked_up_by_the_next_request(
    settings: Settings, dist: Path, tmp_path: Path
) -> None:
    base = (dist / "routes.json").stat().st_mtime_ns
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        before = [(await raw_get(application, p))[0] for p in ("/nope", "/search")]
        _replace_routes(
            dist, {"version": 1, "routes": ["/nope"], "params": {}}, mtime_ns=base + 5_000_000_000
        )
        after = [(await raw_get(application, p))[0] for p in ("/nope", "/search")]
    finally:
        await dispose(application)

    assert before == [404, 200]
    assert after == [200, 404]


async def test_ac7_routes_json_appearing_after_start_starts_to_apply(
    settings: Settings, tmp_path: Path
) -> None:
    dist = write_build(tmp_path / "dist", MARKER, routes=None)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        before = (await raw_get(application, "/nope"))[0]
        _replace_routes(dist, ROUTES_JSON, mtime_ns=1_800_000_000_000_000_000)
        after = [(await raw_get(application, p))[0] for p in ("/nope", "/search")]
    finally:
        await dispose(application)

    assert before == 200  # no table: everything is 200
    assert after == [404, 200]


# --- a vanished index.html is logged once per build ----------------------------------------


async def test_ac7_missing_index_html_logs_one_warning_not_one_per_request(
    settings: Settings, dist: Path, tmp_path: Path
) -> None:
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        with LogCapture("app.api.frontend") as log:
            (dist / "index.html").unlink()
            codes = [(await raw_get(application, p))[0] for p in ("/", "/search", "/nope", "/")]
    finally:
        await dispose(application)

    assert codes == [404, 404, 404, 404]  # the router's JSON 404, never a broken page
    gone = [r for r in log.warnings() if "index.html is gone" in r.getMessage()]
    assert len(gone) == 1, [r.getMessage() for r in log.warnings()]


# --- directory traversal through the file routes ---------------------------------------------

SECRET = "TOP-SECRET-TRAVERSAL-CANARY-7f3a91"

# (decoded scope["path"], raw_path) as uvicorn would pass them behind a proxy that does not
# normalize: the decoded path carries real "..", the raw one is still encoded.
_DEEP = "/assets/" + "../" * 8 + "proc/self/environ"
TRAVERSAL_PROBES = [
    pytest.param(_DEEP, "/assets/" + "..%2f" * 8 + "proc/self/environ", id="assets-deep-2f"),
    pytest.param(_DEEP, "/assets/" + "..%2F" * 8 + "proc/self/environ", id="assets-deep-2F"),
    pytest.param(
        "/assets/" + "..\\" * 8 + "proc/self/environ",
        "/assets/" + "..%5c" * 8 + "proc/self/environ",
        id="assets-deep-5c",
    ),
    pytest.param(_DEEP, "/assets/" + "%2e%2e%2f" * 8 + "proc/self/environ", id="assets-deep-dots"),
    pytest.param("/assets/../../secret.txt", "/assets/..%2f..%2fsecret.txt", id="assets-2up-2f"),
    pytest.param(
        "/assets/../../../secret.txt", "/assets/..%2f..%2f..%2fsecret.txt", id="assets-3up-2f"
    ),
    pytest.param(
        "/assets/../../secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt", id="assets-dots-slash"
    ),
    pytest.param("/assets/..\\..\\secret.txt", "/assets/..\\..\\secret.txt", id="assets-backslash"),
    pytest.param("/assets/../private.txt", "/assets/%2e%2e/private.txt", id="assets-to-build-root"),
    pytest.param("/assets/../routes.json", "/assets/..%2froutes.json", id="assets-to-routes-json"),
    pytest.param("/../../secret.txt", "/..%2f..%2fsecret.txt", id="root-2f"),
    pytest.param("/../x", "/%2e%2e/x", id="root-dots"),
    pytest.param("/..\\secret.txt", "/..%5csecret.txt", id="root-5c"),
    pytest.param("/..\\..\\secret.txt", "/..\\..\\secret.txt", id="root-backslash"),
]


def _plant_secrets(root: Path) -> None:
    """Canary files at every level above the build (``root/site/dist``) and inside it."""
    for directory in (root / "site", root):
        (directory / "secret.txt").write_text(SECRET, encoding="utf-8")
    (root / "site" / "dist" / "private.txt").write_text(SECRET, encoding="utf-8")


@pytest.mark.parametrize(("path", "raw_path"), TRAVERSAL_PROBES)
async def test_traversal_probe_never_reads_a_file_outside_the_asset_directory(
    settings: Settings, tmp_path: Path, path: str, raw_path: str
) -> None:
    dist = write_build(tmp_path / "site" / "dist", MARKER)
    _plant_secrets(tmp_path)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        code, headers, body = await raw_get(application, path, raw_path=raw_path)
        head_code, _h, head_body = await raw_get(application, path, "HEAD", raw_path=raw_path)
    finally:
        await dispose(application)

    assert SECRET.encode() not in body
    assert code == 404
    assert head_code == 404
    assert SECRET.encode() not in head_body
    if path.startswith("/assets/"):
        # The router's JSON 404 (the raw ASGI call does not strip a HEAD body, a server does).
        assert headers["content-type"].startswith("application/json")
        assert MARKER not in body.decode()
    else:
        assert body.decode() == INDEX
        assert head_body == b""


async def test_traversal_canary_in_the_build_root_is_served_by_its_own_name_control(
    settings: Settings, tmp_path: Path
) -> None:
    """Control: the canary is a real, readable file, so a 404 on a probe is a refusal."""
    dist = write_build(tmp_path / "site" / "dist", MARKER)
    _plant_secrets(tmp_path)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        code, _h, body = await raw_get(application, "/private.txt")
    finally:
        await dispose(application)

    assert code == 200
    assert body.decode() == SECRET
