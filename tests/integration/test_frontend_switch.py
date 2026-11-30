"""Switching the build behind a directory link (docs/proposals/site-404.md, AC-8).

``frontend_dist_dir`` is a link (``www/current``) to one of two real builds. Re-pointing the
link must be seen by the next request: new ``index.html``, new ``ETag``, new ``routes.json``,
no restart. Both a junction/absolute symlink and an atomically switched relative symlink
(as in production) are exercised; the latter is skipped where symlinks are unavailable.
"""

import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from tests._site_build import (
    ROUTES_JSON,
    client_for,
    dispose,
    index_html,
    make_app,
    raw_get,
    write_build,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated_db")]

MARKER_A = "BUILD-A-MARKER"
MARKER_B = "BUILD-B-MARKER"

ROUTES_A = {**ROUTES_JSON, "routes": [*ROUTES_JSON["routes"], "/only-in-a"]}  # type: ignore[misc]
ROUTES_B = {**ROUTES_JSON, "routes": [*ROUTES_JSON["routes"], "/only-in-b"]}  # type: ignore[misc]


# "default": junction on Windows, absolute symlink elsewhere. "relative": a relative symlink
# switched atomically (temporary name + os.replace, like ``mv -T``), as ``current -> <tag>`` on
# the production host.
_LINK_KINDS = ["default", "relative-symlink"]
_state = {"kind": "default"}


@pytest.fixture(autouse=True, params=_LINK_KINDS)
def link_kind(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run every test in this module with each way of linking the build directory."""
    monkeypatch.setitem(_state, "kind", request.param)
    return request.param


def _relative_symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(os.path.relpath(target, link.parent), link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here (needs privilege on Windows)")


def _link_dir(link: Path, target: Path) -> None:
    if _state["kind"] == "relative-symlink":
        _relative_symlink(link, target)
        return
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]
    except ImportError:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a directory link here")


def _unlink_dir(link: Path) -> None:
    if os.name == "nt":
        os.rmdir(link)  # removes a junction without touching its target
    else:
        link.unlink()


def _retarget(link: Path, target: Path) -> None:
    if _state["kind"] == "relative-symlink":
        tmp = link.with_name(link.name + ".tmp")
        _relative_symlink(tmp, target)
        os.replace(tmp, link)  # atomic switch, the link never disappears
        return
    _unlink_dir(link)
    _link_dir(link, target)


@pytest.fixture
def builds(tmp_path: Path) -> tuple[Path, Path, Path]:
    """(link, build A, build B); the link points at A."""
    a = write_build(tmp_path / "www" / "a", MARKER_A, routes=ROUTES_A)
    b = write_build(tmp_path / "www" / "b", MARKER_B, routes=ROUTES_B)
    link = tmp_path / "www" / "current"
    _link_dir(link, a)
    return link, a, b


@pytest.fixture
async def linked_app(
    settings: Settings, builds: tuple[Path, Path, Path], tmp_path: Path
) -> AsyncIterator[FastAPI]:
    application = make_app(settings, builds[0], tmp_path / "mer-images")
    try:
        yield application
    finally:
        await dispose(application)


@pytest.fixture
async def ui(linked_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(linked_app) as client:
        yield client


async def test_ac8_linked_build_is_served_before_the_switch(ui: httpx.AsyncClient) -> None:
    root = await ui.get("/")
    only_a = await ui.get("/only-in-a")
    only_b = await ui.get("/only-in-b")

    assert root.status_code == 200
    assert MARKER_A in root.text
    assert only_a.status_code == 200
    assert only_b.status_code == 404


async def test_ac8_switch_serves_the_new_index_html_without_restart(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, _a, b = builds
    before = await ui.get("/")

    _retarget(link, b)
    after = await ui.get("/")

    assert after.status_code == 200
    assert MARKER_B in after.text
    assert MARKER_A not in after.text
    assert after.headers["etag"] != before.headers["etag"]


async def test_ac8_switch_decides_200_or_404_by_the_new_routes_json(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, _a, b = builds
    assert (await ui.get("/only-in-a")).status_code == 200  # warm up on the old build

    _retarget(link, b)
    gone = await ui.get("/only-in-a")
    appeared = await ui.get("/only-in-b")
    still = await ui.get("/search")

    assert gone.status_code == 404
    assert MARKER_B in gone.text
    assert appeared.status_code == 200
    assert still.status_code == 200


async def test_ac8_old_etag_does_not_give_304_for_the_new_build(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, _a, b = builds
    old_etag = (await ui.get("/")).headers["etag"]

    _retarget(link, b)
    response = await ui.get("/", headers={"If-None-Match": old_etag})

    assert response.status_code == 200
    assert MARKER_B in response.text


async def test_ac8_switch_back_returns_to_the_first_build(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, a, b = builds
    first = (await ui.get("/")).headers["etag"]

    _retarget(link, b)
    assert MARKER_B in (await ui.get("/")).text
    _retarget(link, a)
    back = await ui.get("/")

    assert MARKER_A in back.text
    assert back.headers["etag"] == first
    assert (await ui.get("/only-in-a")).status_code == 200


async def test_ac8_switch_to_a_build_without_routes_json_answers_200_everywhere(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    link, _a, _b = builds
    plain = write_build(tmp_path / "www" / "plain", "BUILD-PLAIN-MARKER", routes=None)
    assert (await ui.get("/nope")).status_code == 404

    _retarget(link, plain)
    response = await ui.get("/nope")

    assert response.status_code == 200
    assert "BUILD-PLAIN-MARKER" in response.text


async def test_ac8_switch_keeps_assets_of_the_new_build(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, _a, b = builds
    (b / "assets" / "only-b.js").write_bytes(b"console.log('b');\n")
    assert (await ui.get("/assets/only-b.js")).status_code == 404

    _retarget(link, b)
    response = await ui.get("/assets/only-b.js")

    assert response.status_code == 200
    assert response.text == "console.log('b');\n"


# --- directory traversal when the build directory is a link --------------------------------

SECRET = "TOP-SECRET-LINKED-CANARY-5b1c02"

_LINK_PROBES = [
    pytest.param(
        "/assets/" + "../" * 8 + "proc/self/environ",
        "/assets/" + "..%2f" * 8 + "proc/self/environ",
        id="deep-2f",
    ),
    pytest.param(
        "/assets/" + "..\\" * 8 + "proc/self/environ",
        "/assets/" + "..%5c" * 8 + "proc/self/environ",
        id="deep-5c",
    ),
    pytest.param("/assets/../../secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt", id="dots"),
    pytest.param("/assets/../../../secret.txt", "/assets/..%2f..%2f..%2fsecret.txt", id="3up"),
    pytest.param("/assets/..\\..\\secret.txt", "/assets/..\\..\\secret.txt", id="backslash"),
    pytest.param("/../../secret.txt", "/..%2f..%2fsecret.txt", id="root"),
]


@pytest.mark.parametrize(("path", "raw_path"), _LINK_PROBES)
async def test_traversal_through_a_linked_build_directory_reads_no_secret(
    settings: Settings, tmp_path: Path, path: str, raw_path: str
) -> None:
    real = write_build(tmp_path / "real" / "dist", MARKER_A)
    link = tmp_path / "www" / "current"
    link.parent.mkdir()
    _link_dir(link, real)
    # Canaries beside the real directory, above it, and beside the link.
    for directory in (tmp_path / "real", tmp_path, link.parent):
        (directory / "secret.txt").write_text(SECRET, encoding="utf-8")
    application = make_app(settings, link, tmp_path / "mer-images")
    try:
        code, _headers, body = await raw_get(application, path, raw_path=raw_path)
    finally:
        await dispose(application)

    assert code == 404
    assert SECRET.encode() not in body


async def test_link_inside_the_build_to_an_outside_directory_serves_nothing(
    settings: Settings, tmp_path: Path
) -> None:
    dist = write_build(tmp_path / "dist", MARKER_A)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ext.txt").write_text(SECRET, encoding="utf-8")
    _link_dir(dist / "assets" / "ext", outside)
    _link_dir(dist / "extdir", outside)
    application = make_app(settings, dist, tmp_path / "mer-images")
    try:
        results = [
            await raw_get(application, p)
            for p in ("/assets/ext/ext.txt", "/extdir/ext.txt", "/extdir", "/assets/ext")
        ]
        # Control: a regular file next to the link is still served.
        ok_code, _h, ok_body = await raw_get(application, "/assets/x.js")
    finally:
        await dispose(application)

    for code, _headers, body in results:
        assert code == 404
        assert SECRET.encode() not in body
    assert ok_code == 200
    assert ok_body == b"console.log('x');\n"


# --- index.html cache follows the file, not the process ------------------------------------


def _rewrite_index(build: Path, marker: str, *, mtime_ns: int) -> None:
    file = build / "index.html"
    file.write_text(index_html(marker), encoding="utf-8")
    os.utime(file, ns=(mtime_ns, mtime_ns))


async def test_index_unchanged_file_keeps_the_same_etag_and_body(ui: httpx.AsyncClient) -> None:
    first = await ui.get("/")
    second = await ui.get("/")
    third = await ui.get("/search")

    assert first.headers["etag"] == second.headers["etag"] == third.headers["etag"]
    assert first.text == second.text == third.text
    assert (await ui.get("/", headers={"If-None-Match": first.headers["etag"]})).status_code == 304


async def test_index_replaced_in_place_with_new_mtime_gives_new_text_and_etag(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    _link, a, _b = builds
    before = await ui.get("/")
    base = (a / "index.html").stat().st_mtime_ns
    new_marker = MARKER_A.replace("A", "Z")  # same size: only mtime_ns tells the files apart

    _rewrite_index(a, new_marker, mtime_ns=base + 5_000_000_000)
    after = await ui.get("/")
    stale = await ui.get("/", headers={"If-None-Match": before.headers["etag"]})

    assert new_marker in after.text
    assert MARKER_A not in after.text
    assert after.headers["etag"] != before.headers["etag"]
    assert stale.status_code == 200
    assert stale.text == after.text


async def test_index_replaced_in_place_with_a_different_size_is_picked_up(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    _link, a, _b = builds
    before = await ui.get("/")
    base = (a / "index.html").stat().st_mtime_ns

    _rewrite_index(a, MARKER_A + "-LONGER-MARKER", mtime_ns=base + 7_000_000_000)
    after = await ui.get("/")

    assert MARKER_A + "-LONGER-MARKER" in after.text
    assert after.headers["etag"] != before.headers["etag"]


async def test_index_switch_then_prune_of_the_old_build_keeps_serving_the_new_one(
    ui: httpx.AsyncClient, builds: tuple[Path, Path, Path]
) -> None:
    link, a, b = builds
    warm = await ui.get("/")  # the cache is warm on build A
    assert MARKER_A in warm.text

    _retarget(link, b)
    shutil.rmtree(a)  # what the release prune does to the previous build
    root = await ui.get("/")
    only_b = await ui.get("/only-in-b")
    nope = await ui.get("/nope")
    head = await ui.head("/")
    asset = await ui.get("/assets/x.js")
    icon = await ui.get("/favicon.svg")
    revalidated = await ui.get("/", headers={"If-None-Match": root.headers["etag"]})

    assert root.status_code == 200
    assert MARKER_B in root.text
    assert root.headers["etag"] != warm.headers["etag"]
    assert only_b.status_code == 200
    assert nope.status_code == 404
    assert MARKER_B in nope.text
    assert head.status_code == 200
    assert head.content == b""
    assert asset.status_code == 200
    assert icon.status_code == 200
    assert revalidated.status_code == 304
