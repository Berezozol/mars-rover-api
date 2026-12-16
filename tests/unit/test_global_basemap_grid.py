"""Global basemap grid and mars.json schema (stage 24; AC-1, AC-2, AC-11).

Spec: docs/proposals/global-basemap-a.md, sections 2, 6.2 and 7.
"""

import copy
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import global_basemap_build as build  # noqa: E402
import global_basemap_grid as grid  # noqa: E402

pytestmark = pytest.mark.unit

FIXTURES = ROOT / "tests" / "fixtures" / "basemap"
VECTORS = json.loads((FIXTURES / "global_grid_vectors.json").read_text(encoding="utf-8"))
TILES = VECTORS["tiles"]
FIELDS = ("lat_top", "lat_ref", "dlon", "lon_left", "lon_right")

# Spec 6.2 constants, restated independently of the script.
M_PER_DEG = 59274.7
BAND_ROWS = 512
TILE_PX = 512
MAX_REF_LAT = 80.0


def spec_tile(z: int, y: int, x: int) -> dict:
    """Spec 6.2 formulas, written out independently of scripts/global_basemap_grid.py."""
    m_per_px = 24.0 * 2 ** (8 - z)
    dlat = m_per_px / M_PER_DEG
    h = BAND_ROWS * dlat
    lat_top = 90 - y * h
    lat_ref = lat_top - h / 2
    dlon = dlat / max(math.cos(math.radians(lat_ref)), math.cos(math.radians(MAX_REF_LAT)))
    lon_left = x * TILE_PX * dlon
    return {
        "lat_top": lat_top,
        "lat_ref": lat_ref,
        "dlon": dlon,
        "lon_left": lon_left,
        "lon_right": min(lon_left + TILE_PX * dlon, 360.0),
    }


def _id(t: dict) -> str:
    return f"z{t['z']}-y{t['y']}-x{t['x']}"


def test_vectors_file_covers_required_cases():
    assert len(TILES) >= 40
    lats = [t["lat_ref"] for t in TILES]
    assert any(abs(v) < 1 for v in lats)  # equator
    assert any(v > 85 for v in lats) and any(v < -85 for v in lats)
    assert any(abs(abs(v) - 30) < 1 for v in lats)
    assert any(abs(v) > 80 for v in lats)
    assert any(math.isclose(t["lon_right"], 360.0) for t in TILES)  # last column


@pytest.mark.parametrize("t", TILES, ids=_id)
def test_grid_functions_match_reference_vectors_within_tolerance(t):
    """AC-1: lat_top, lat_ref, dlon, lon_left (and lon_right) match the shared vectors."""
    z, y, x = t["z"], t["y"], t["x"]
    got = grid.tile_record(z, y, x)
    for name in FIELDS:
        assert got[name] == pytest.approx(t[name], rel=1e-12, abs=1e-9), name


@pytest.mark.parametrize("t", TILES, ids=_id)
def test_reference_vectors_match_spec_formulas(t):
    """AC-1: the vectors themselves agree with the spec formulas (guards a wrong generator)."""
    want = spec_tile(t["z"], t["y"], t["x"])
    for name in FIELDS:
        assert t[name] == pytest.approx(want[name], rel=1e-12, abs=1e-9), name


@pytest.mark.parametrize(
    ("z", "y", "x", "lat_ref", "regime"),
    [
        (8, 434, 0, 0.0, "equator"),
        (8, 294, 7, 29.0, "about 29 deg"),
        (8, 24, 3, 85.0, "about 85 deg, cos clamped"),
    ],
    ids=["equator", "lat29", "lat85-clamped"],
)
def test_grid_hand_checked_points_match_spec_formula(z, y, x, lat_ref, regime):
    """AC-1: three hand-verified points computed straight from the spec 6.2 formulas."""
    h = 512 * 24.0 / M_PER_DEG
    lat_top = 90 - y * h
    ref = lat_top - h / 2
    assert abs(ref) < 90
    # the row is the one nearest to the intended latitude (rows are ~0.2 deg tall)
    assert abs(abs(ref) - abs(lat_ref)) < 1.0 or lat_ref == 0.0 and abs(ref) < 0.5
    dlat = 24.0 / M_PER_DEG
    dlon = dlat / max(math.cos(math.radians(ref)), math.cos(math.radians(80)))
    assert grid.lat_top(z, y) == pytest.approx(lat_top, rel=1e-12)
    assert grid.lat_ref(z, y) == pytest.approx(ref, rel=1e-12)
    assert grid.dlon(z, y) == pytest.approx(dlon, rel=1e-12)
    assert grid.lon_left(z, y, x) == pytest.approx(x * 512 * dlon, rel=1e-12)
    if abs(ref) > 80:
        assert dlon == pytest.approx(dlat / math.cos(math.radians(80)), rel=1e-12)


def test_grid_rows_per_level_match_reference_levels():
    """Row count per level is ceil(180 / H) (taken from the vectors, the spec does not fix it)."""
    for lv in VECTORS["levels"]:
        z = lv["z"]
        h = 512 * (24.0 * 2 ** (8 - z) / M_PER_DEG)
        assert grid.n_rows(z) == lv["n_rows"]
        assert lv["n_rows"] == math.ceil(180 / h - 1e-9)


@pytest.mark.parametrize("z", range(9), ids=lambda z: f"z{z}")
def test_dlon_polar_rows_clamped_to_cos_80(z):
    """AC-2: lat_ref beyond +-80 deg gives dlon = dlat / cos(80 deg)."""
    dlat = (24.0 * 2 ** (8 - z)) / M_PER_DEG
    seen = 0
    for y in range(grid.n_rows(z)):
        if abs(grid.lat_ref(z, y)) > 80:
            seen += 1
            assert grid.dlon(z, y) == pytest.approx(dlat / math.cos(math.radians(80)), rel=1e-12)
    assert seen > 0


@pytest.mark.parametrize("z", [0, 4, 8], ids=lambda z: f"z{z}")
def test_polar_row_column_count_not_above_clamped_bound(z):
    """AC-2: a polar row has at most ceil(360 / (512 * dlon)) columns, with dlon from the clamp."""
    dlat = (24.0 * 2 ** (8 - z)) / M_PER_DEG
    dlon_clamped = dlat / math.cos(math.radians(80))
    bound = math.ceil(360 / (512 * dlon_clamped))
    for y in range(grid.n_rows(z)):
        if abs(grid.lat_ref(z, y)) > 80:
            assert grid.n_cols(z, y) <= bound
            assert grid.n_cols(z, y) == bound  # clamped dlon is constant for all polar rows


def test_last_column_is_clipped_at_360():
    z, y = 8, 289
    last = grid.n_cols(z, y) - 1
    assert grid.lon_right(z, y, last) == 360.0
    assert grid.lon_left(z, y, last) < 360.0
    assert grid.lon_left(z, y, last + 1) >= 360.0 - 1e-9


# ---------------------------------------------------------------- AC-11: mars.json format 2
def _small() -> dict:
    return json.loads((FIXTURES / "mars_manifest_small.json").read_text(encoding="utf-8"))


def _sizes(m: dict) -> tuple[int, int]:
    import gzip

    raw = json.dumps(m, separators=(",", ":")).encode()
    return len(raw), len(gzip.compress(raw))


def test_small_manifest_fixture_follows_spec_62_shape():
    """AC-11: the fixture itself has the format 2 shape from spec 6.2."""
    m = _small()
    assert m["format"] == 2 and m["layer"] == "mars"
    assert m["tile_px"] == 512 and m["ext"] == "webp"
    assert set(m["grid"]) == {"m_per_deg", "origin", "band_rows", "max_ref_lat"}
    assert len(m["levels"]) == 2
    for lv in m["levels"]:
        assert set(lv) == {"z", "m_per_px", "rows"}
        assert lv["m_per_px"] == 24 * 2 ** (8 - lv["z"])
        for y, rs in lv["rows"].items():
            assert y.isdigit()
            assert all(0 <= a <= b for a, b in rs)
    joined = " ".join(c["text"] for c in m["credit"])
    assert "CTX" in joined and "Robbins" in joined and "THEMIS" in joined
    raw, gz = _sizes(m)
    assert raw <= 2 * 1024 * 1024 and gz <= 300 * 1024


def test_validate_manifest_small_fixture_has_no_problems():
    """AC-11: a correct format 2 description passes the script's schema check."""
    assert build.validate_manifest(_small(), *_sizes(_small())) == []


def _mut_format(m):
    m["format"] = 1


def _mut_layer(m):
    m["layer"] = "curiosity"


def _mut_no_ctx(m):
    m["credit"] = [c for c in m["credit"] if "CTX" not in c["text"]]


def _mut_no_themis(m):
    m["credit"] = [c for c in m["credit"] if "THEMIS" not in c["text"]]


def _mut_row_out_of_grid(m):
    m["levels"][0]["rows"]["99"] = [[0, 1]]


def _mut_range_out_of_grid(m):
    m["levels"][1]["rows"]["289"] = [[0, 99999]]


@pytest.mark.parametrize(
    "mutate",
    [
        _mut_format,
        _mut_layer,
        _mut_no_ctx,
        _mut_no_themis,
        _mut_row_out_of_grid,
        _mut_range_out_of_grid,
    ],
    ids=["format", "layer", "no-ctx", "no-themis", "row-outside-grid", "range-outside-grid"],
)
def test_validate_manifest_broken_description_reports_problems(mutate):
    m = copy.deepcopy(_small())
    mutate(m)
    assert build.validate_manifest(m, *_sizes(m)) != []


@pytest.mark.parametrize(
    ("raw", "gz"),
    [(2 * 1024 * 1024 + 1, 1000), (1000, 300 * 1024 + 1)],
    ids=["raw-over-2mb", "gzip-over-300kb"],
)
def test_validate_manifest_oversize_reports_problem(raw, gz):
    assert build.validate_manifest(_small(), raw, gz) != []


def test_validate_manifest_size_limits_are_inclusive():
    assert build.validate_manifest(_small(), 2 * 1024 * 1024, 300 * 1024) == []


def test_validate_manifest_too_many_ranges_reports_problem():
    big = copy.deepcopy(_small())
    # more than 200 000 single-tile ranges spread over many rows of the finest level
    big["levels"][1]["rows"] = {
        str(y): [[i * 2, i * 2] for i in range(700)] for y in range(300, 586)
    }
    assert sum(len(r) for r in big["levels"][1]["rows"].values()) > 200_000
    assert build.validate_manifest(big, 1000, 1000) != []
