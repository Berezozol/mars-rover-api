# ruff: noqa: E501
"""Global basemap build (stage 24): 16-bit -> 8-bit with one tone curve, tiling, mars.json, archive.

Host commands (GDAL runs in the pinned Docker image, no network):
    to8       --quad MC23 [--delete-16bit]   strips/MCxx -> q8/MCxx.tif using tone.json (LUT), verify, delete 16 bit
    tile      --z 8 [--bbox W S E N] [--workers 4] [--quads MC23 ...] [--themis]
              warp into band geometry (CTX 'average'), WebP q70, empty tiles not written; per band a marker
              work/z{z}_y{y}.json with the inputs (quads, bbox, THEMIS files, parameters, GDAL): a band whose
              inputs differ is cut again; build.json (image, parameters) is written next to the tiles
    manifest  --version 3 [--out out/mars.json]   describe tiles on disk as format 2 (AC-11 checks)
    check                                        AC-8: files on disk == rows of mars.json, no all-empty tile
    archive   [--part-mb 1000]                   out/parts/tiles-v{N}-mars-{NN}.tar + MANIFEST.sha256
Every command takes --out-dir NAME (default "out", a directory under --root): trial runs go to their own.
The grid comes from scripts/global_basemap_grid.py (same formulas as the frontend).
Tiles: out/tiles/{z}/{x}/{y}.webp (x = column, y = band row), as in /tiles/v{N}/mars/{z}/{x}/{y}.webp.
Tone: 8 bit = clip(rint(1 + 254*(phys - lo)/(hi - lo)), 1, 255), 0 = no data (written transparent, never
black). THEMIS is the base under CTX at every level: z <= 6 over the whole globe, z 7-8 only in the bands
of the CTX belt (fills CTX holes and the parts beyond +-30 degrees, stretched from 100 m, bilinear). CTX
fades out over 29..30 degrees latitude.
Tone of THEMIS (stage 25, ADR-4): tone.json "themis_sectors" = gain/offset per 5x5 degree cell of the CTX belt
(global_basemap_verify.py themis-sectors), bilinear per pixel, beyond +-30 faded to identity over fade_deg.
CTX hole edges (stage 25, ADR-5): CTX alpha ramps 0..1 over HOLE_RAMP_PX pixels of the current level inward from
a hole (CTX is read with a HOLE_MARGIN_PX margin so the ramp does not break at chunk edges).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import global_basemap_grid as grid  # noqa: E402

DEFAULT_DATA = ROOT / "data" / "basemap" / "global"
STOP_NAME = "STOP"  # file in --root: a run that sees it is incomplete (INCOMPLETE line, exit 3)
MAX_PARTS = 99  # part names end with a two-digit number
HOLE_RAMP_PX = 8  # ADR-5: CTX alpha 0 -> 1 over this many pixels inward from a hole edge
HOLE_MARGIN_PX = 16  # CTX is read with this margin around a chunk (ramp is not cut at chunk edges)
READ_RETRIES = 3
READ_RETRY_PAUSE_S = 2
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
WEBP_Q = 70
SRS_GEO = "+proj=longlat +R=3396190 +no_defs"
THEMIS_MAX_Z = (
    6  # up to here (96 m and coarser) the bands cover the whole globe; z 7-8 only the CTX belt
)
COL_CHUNK = 64  # tile columns warped at once
THEMIS_ROWS = 4096  # rows per THEMIS strip (global_basemap_fetch.py themis --rows)
MDEG = 3396190.0 * math.pi / 180.0  # metres per degree on the sphere
THEMIS_CM = 180.0  # central meridian of the THEMIS mosaic: x = 0 at 180 degrees east
PARAMS = {
    "webp_quality": WEBP_Q,
    "resample_ctx": "average",
    "resample_themis": "average at z <= 6, bilinear above (stretched from 100 m)",
    "col_chunk": COL_CHUNK,
    "tile_px": grid.TILE_PX,
    "fade_deg": [29.0, 30.0],
    "themis_tone": "tone.json themis_sectors: gain/offset per cell, bilinear, identity beyond +-(30 + fade_deg)",
    "ctx_hole_ramp_px": HOLE_RAMP_PX,
    "ctx_hole_margin_px": HOLE_MARGIN_PX,
    "alpha": "RGBA only in tiles with no-data pixels; RGB under no-data = mean of the valid pixels",
}
# Credit texts (spec 6.2, edition of 2026-12-15): no resolution limits, CTX while the view meets the
# belt +-30, THEMIS while the layer is visible. Provisional until the owner approves the texts.
CREDIT = [
    {
        "text": "CTX mosaic (24 m): NASA/JPL-Caltech/MSSS; Robbins et al. 2023, USGS Astrogeology Science Center",
        "lat": [-30, 30],
    },
    {
        "text": "THEMIS Day IR (100 m): NASA/JPL-Caltech/Arizona State University",
        "lat": [-90, 90],
    },
]  # fmt: skip


# ------------------------------------------------------------------------------ host side
def docker(data: Path, extra: list[str], args: list[str]) -> int:
    cmd = ["docker", "run", "--rm", "--network", "none", "-e", "GDAL_CACHEMAX=1024"]
    cmd += ["-v", f"{data}:/d", "-v", f"{ROOT / 'scripts'}:/job:ro", *extra]
    cmd += [IMAGE, "python3", "/job/global_basemap_build.py", "--in-container", *args]
    return subprocess.run(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")).returncode


def out_path(a: argparse.Namespace) -> Path:
    return a.root / a.out_dir


def cmd_to8(a: argparse.Namespace) -> int:
    args = ["to8", "--quad", a.quad] + (["--delete-16bit"] if a.delete_16bit else [])
    return docker(a.root, [], args)


def bands_for(z: int, bbox: tuple[float, float, float, float] | None) -> list[int]:
    ys = range(grid.n_rows(z))
    if bbox is None:
        bbox = (0.0, -30.01, 360.0, 30.01)
    _, s, _, n = bbox
    return [
        y for y in ys if grid.lat_top(z, y) - grid.band_height(z) < n and grid.lat_top(z, y) > s
    ]


def combine_rc(codes: list[int], stopped: bool) -> int:
    """Exit code of a tiling run from the exit codes of its workers (AC-18).

    A code outside {0, 3} (a real failure) outranks 3 ("not finished"); of several such codes the largest
    wins. 3 is returned when a worker stopped or the STOP file is there; otherwise 0.
    """
    failures = [c for c in codes if c not in (0, 3)]
    if failures:
        return max(failures)
    return 3 if stopped or 3 in codes else 0


def params_record(root: Path | None = None) -> dict:
    """Image + parameters of a build; with root also the hash and layout of its tone.json (AC-24)."""
    rec: dict = {"image": IMAGE, **PARAMS}
    tone_p = root / "tone.json" if root else None
    if tone_p is not None and tone_p.exists():
        rec["tone_sha256"] = sha_file(tone_p)
        sec = json.loads(tone_p.read_text()).get("themis_sectors")
        if sec:
            rec["themis_sectors"] = {
                k: sec[k]
                for k in ("cell_deg", "fade_deg", "edge_strip_deg", "rows", "cols", "source")
                if k in sec
            }
    return rec


def cmd_tile(a: argparse.Namespace) -> int:
    # ramp weights must never overwrite real tiles; the name is compared as Windows resolves it
    if getattr(a, "debug_ramp", False) and a.out_dir.rstrip(". ").lower() == "out":
        raise SystemExit(
            "--debug-ramp needs its own --out-dir (not 'out'): it writes weights as tiles"
        )
    ys = bands_for(a.z, tuple(a.bbox) if a.bbox else None)
    if a.themis and a.z <= THEMIS_MAX_Z:
        ys = list(range(grid.n_rows(a.z)))
    print(f"z={a.z}: {len(ys)} band rows, {a.workers} workers")
    out = out_path(a)
    out.mkdir(parents=True, exist_ok=True)
    # AC-9: the image and the parameters of the build, next to the tiles
    (out / "build.json").write_text(
        json.dumps(
            {"updated": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), **params_record(a.root)},
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    procs = []
    for k in range(a.workers):
        mine = ys[k :: a.workers]
        if not mine:
            continue
        args = ["tile", "--z", str(a.z), "--ys", ",".join(map(str, mine)), "--out-dir", a.out_dir]
        if a.bbox:
            args += ["--bbox", *map(str, a.bbox)]
        if a.quads:
            args += ["--quads", *a.quads]
        if a.themis:
            args += ["--themis"]
        if getattr(a, "debug_ramp", False):
            args += ["--debug-ramp"]
        cmd = ["docker", "run", "--rm", "--network", "none", "-e", "GDAL_CACHEMAX=1024"]
        cmd += ["-v", f"{a.root}:/d", "-v", f"{ROOT / 'scripts'}:/job:ro", IMAGE]
        cmd += ["python3", "/job/global_basemap_build.py", "--in-container", *args]
        procs.append(subprocess.Popen(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")))
    codes = [p.wait() for p in procs]
    stopped = (a.root / STOP_NAME).exists()
    rc = combine_rc(codes, stopped)
    if rc != 0:  # AC-19: a failed or stopped worker is never a silent success
        why = f"{a.root / STOP_NAME} exists, run stopped" if stopped else "a worker failed"
        print(f"INCOMPLETE z={a.z}: {why} (worker exit codes {codes}); run the command again")
    return rc


def read_work(data: Path, out_dir: str = "out") -> dict[int, dict[int, list[int]]]:
    """z -> y -> sorted list of columns, from per-band markers."""
    out: dict[int, dict[int, list[int]]] = {}
    for p in sorted((data / out_dir / "work").glob("z*_y*.json")):
        m = re.match(r"z(\d+)_y(\d+)\.json", p.name)
        rec = json.loads(p.read_text())
        out.setdefault(int(m.group(1)), {})[int(m.group(2))] = rec["cols"]
    return out


def to_ranges(cols: list[int]) -> list[list[int]]:
    rs: list[list[int]] = []
    for c in sorted(cols):
        if rs and c <= rs[-1][1]:
            continue  # duplicate column
        if rs and c == rs[-1][1] + 1:
            rs[-1][1] = c
        else:
            rs.append([c, c])
    return rs


def build_manifest(data: Path, version: int, out_dir: str = "out") -> dict:
    work = read_work(data, out_dir)
    levels = []
    for z in sorted(work):
        rows = {str(y): to_ranges(cols) for y, cols in sorted(work[z].items()) if cols}
        if rows:
            levels.append({"z": z, "m_per_px": int(grid.m_per_px(z)), "rows": rows})
    return {
        "format": 2, "layer": "mars", "base": f"v{version}/mars",
        "built": datetime.now(UTC).strftime("%Y-%m-%d"), "tile_px": grid.TILE_PX, "ext": "webp",
        "grid": {"m_per_deg": grid.M_PER_DEG, "origin": {"lon": 0, "lat": 90},
                 "band_rows": grid.BAND_ROWS, "max_ref_lat": int(grid.MAX_REF_LAT)},
        "levels": levels, "credit": CREDIT,
    }  # fmt: skip


def _num(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def validate_manifest(m: dict, raw_size: int, gz_size: int) -> list[str]:
    """AC-11 checks and the schema of spec 6.2 (shape, grid, levels, credit)."""
    bad: list[str] = []
    if m.get("format") != 2 or m.get("layer") != "mars":
        bad.append("format/layer")
    if raw_size > 2 * 1024 * 1024 or gz_size > 300 * 1024:
        bad.append(f"size {raw_size} B / gzip {gz_size} B over 2 MB / 300 KB")
    if m.get("tile_px") != grid.TILE_PX:
        bad.append(f"tile_px must be {grid.TILE_PX}")
    if m.get("ext") != "webp":
        bad.append('ext must be "webp"')
    if not re.fullmatch(r"v\d+/mars", str(m.get("base", ""))):
        bad.append('base must be "v<N>/mars"')
    g = m.get("grid")
    want_grid = {
        "m_per_deg": grid.M_PER_DEG,
        "origin": {"lon": 0, "lat": 90},
        "band_rows": grid.BAND_ROWS,
        "max_ref_lat": grid.MAX_REF_LAT,
    }
    if not isinstance(g, dict) or g != want_grid:
        bad.append(f"grid must be {want_grid}")
    levels = m.get("levels")
    if not isinstance(levels, list):
        return [*bad, "levels must be a list"]
    seen_z: set[int] = set()
    for lv in levels:
        z = lv.get("z")
        if not isinstance(z, int) or isinstance(z, bool) or not 0 <= z <= grid.Z_MAX:
            bad.append(f"level z {z!r} outside 0..{grid.Z_MAX}")
            continue
        if z in seen_z:
            bad.append(f"level z{z} twice")
        seen_z.add(z)
        if lv.get("m_per_px") != grid.m_per_px(z):
            bad.append(f"z{z} m_per_px {lv.get('m_per_px')!r}, expected {grid.m_per_px(z):g}")
    n_ranges = sum(len(r) for lv in levels for r in lv.get("rows", {}).values())
    if n_ranges > 200_000:
        bad.append("more than 200 000 ranges")
    credit = m.get("credit")
    if not isinstance(credit, list) or not credit:
        bad.append("credit must be a non-empty list")
        credit = []
    for c in credit:
        if not isinstance(c, dict) or not isinstance(c.get("text"), str) or not c["text"]:
            bad.append(f"credit entry without text: {c!r}")
            continue
        lat = c.get("lat")
        if lat is not None and not (
            isinstance(lat, list)
            and len(lat) == 2
            and all(_num(v) for v in lat)
            and lat[0] <= lat[1]
        ):
            bad.append(f"credit lat must be [south, north]: {lat!r}")
        for k in ("min_m_per_px", "max_m_per_px"):
            if k in c and not _num(c[k]):
                bad.append(f"credit {k} must be a number")
    texts = [c.get("text", "") for c in credit if isinstance(c, dict)]
    if not any("CTX" in t for t in texts) or not any("THEMIS" in t for t in texts):
        bad.append("credit must name CTX and THEMIS")
    for lv in levels:
        z = lv.get("z")
        if not isinstance(z, int) or not 0 <= z <= grid.Z_MAX:
            continue
        for y, rs in lv.get("rows", {}).items():
            if not (str(y).isdigit() and 0 <= int(y) < grid.n_rows(z)):
                bad.append(f"z{z} row {y} outside the grid")
                continue
            for x0, x1 in rs:
                if not (0 <= x0 <= x1 < grid.n_cols(z, int(y))):
                    bad.append(f"z{z} y{y} range {x0}-{x1} outside the grid")
    return bad


def cmd_manifest(a: argparse.Namespace) -> int:
    import gzip  # noqa: PLC0415

    m = build_manifest(a.root, a.version, a.out_dir)
    text = json.dumps(m, separators=(",", ":"))
    bad = validate_manifest(m, len(text.encode()), len(gzip.compress(text.encode())))
    out = Path(a.out) if a.out else out_path(a) / "mars.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    n = sum(x1 - x0 + 1 for lv in m["levels"] for rs in lv["rows"].values() for x0, x1 in rs)
    print(
        f"{out}: {len(text)} B, gzip {len(gzip.compress(text.encode()))} B, {n} tiles, problems: {bad or 'none'}"
    )
    return 1 if bad else 0


def cmd_check(a: argparse.Namespace) -> int:
    """AC-8: the set of .webp files equals the rows of mars.json (no extra, none missing)."""
    m = json.loads((out_path(a) / "mars.json").read_text())
    want = {
        (lv["z"], x, int(y))
        for lv in m["levels"]
        for y, rs in lv["rows"].items()
        for x0, x1 in rs
        for x in range(x0, x1 + 1)
    }
    have = set()
    size = 0
    for p in (out_path(a) / "tiles").rglob("*.webp"):
        z, x = int(p.parent.parent.name), int(p.parent.name)
        have.add((z, x, int(p.stem)))
        size += p.stat().st_size
    print(f"tiles: manifest {len(want)}, disk {len(have)}, {size / 1e9:.3f} GB")
    print(f"missing {len(want - have)}, extra {len(have - want)}")
    return 0 if want == have else 1


class _Hashing:
    """File wrapper: tarfile reads the file once, the SHA-256 is taken on the way."""

    def __init__(self, f) -> None:  # noqa: ANN001
        self.f, self.h = f, hashlib.sha256()

    def read(self, n: int = -1) -> bytes:
        b = self.f.read(n)
        self.h.update(b)
        return b


def _tar_add(tf: tarfile.TarFile, arc: str, data: bytes | Path) -> str:
    """Adds a file under the name arc (fixed owner, time and mode); returns its SHA-256."""
    ti = tarfile.TarInfo(arc)
    ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname, ti.mode = 0, 0, 0, "", "", 0o644
    if isinstance(data, bytes):
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
        return hashlib.sha256(data).hexdigest()
    ti.size = data.stat().st_size
    with data.open("rb") as f:
        w = _Hashing(f)
        tf.addfile(ti, w)  # type: ignore[arg-type]
    return w.h.hexdigest()


def cmd_archive(a: argparse.Namespace) -> int:
    """Parts = slices of one tree tiles/mars.json, tiles/v{N}/SHA256SUMS, tiles/v{N}/mars/... (publish-tiles.sh)."""
    if cmd_check(a) != 0:
        print("archive refused: files on disk differ from mars.json (run manifest again)")
        return 1
    if (a.root / STOP_NAME).exists():
        print(f"INCOMPLETE archive: {a.root / STOP_NAME} exists, nothing written")
        return 3
    out = out_path(a)
    desc_path = out / "mars.json"
    desc_bytes = desc_path.read_bytes()
    m = json.loads(desc_bytes)
    mt = re.fullmatch(r"v(\d+)/mars", m["base"])
    if not mt or m.get("layer") != "mars":
        print(f"archive refused: base {m.get('base')!r} is not v<N>/mars")
        return 1
    version = int(mt.group(1))
    parts, old = out / "parts", out / "parts.old"
    # an interrupted swap leaves parts.old as the only complete set
    if old.exists() and not parts.exists():
        old.rename(parts)
    files = sorted(
        (out / "tiles").rglob("*.webp"),
        key=lambda p: (int(p.parent.parent.name), int(p.parent.name), int(p.stem)),
    )
    limit = a.part_mb * 1024 * 1024
    # AC-20: refuse before writing anything (same greedy rule as the loop below), parts/ stays as it was
    need, acc = 0, 0
    for p in files:
        if need == 0 or acc >= limit:
            need, acc = need + 1, 0
        acc += p.stat().st_size
    if need > MAX_PARTS:
        print(
            f"archive refused: {need} parts, at most {MAX_PARTS} (names end with -NN); "
            f"raise --part-mb (now {a.part_mb})"
        )
        return 1
    tmp = out / "parts.tmp"  # the new set is built here and replaces parts/ only when complete
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        idx, count = _write_parts(tmp, files, out, version, limit, desc_bytes)
        if idx > MAX_PARTS:
            print(f"archive refused: {idx} parts, at most {MAX_PARTS}")
            shutil.rmtree(tmp)
            return 1
        if old.exists():
            shutil.rmtree(old)
        if parts.exists():
            parts.rename(old)
        try:
            tmp.rename(parts)
        except BaseException:
            if old.exists() and not parts.exists():
                old.rename(parts)
            raise
        if old.exists():
            shutil.rmtree(old)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    print(f"{idx} parts, {count} tiles -> {parts}")
    return 0


def _write_parts(
    dest: Path, files: list[Path], out: Path, version: int, limit: int, desc_bytes: bytes
) -> tuple[int, int]:
    """Writes tiles-v{N}-mars-NN.tar parts and MANIFEST.sha256 into dest; returns (parts, tiles)."""
    idx, size, tf = 0, 0, None
    names: list[str] = []
    sums: list[str] = []  # lines of v{N}/SHA256SUMS, paths relative to v{N}/

    def new_part() -> tarfile.TarFile:
        nonlocal idx, size
        idx += 1
        size = 0
        names.append(f"tiles-v{version}-mars-{idx:02d}.tar")
        return tarfile.open(dest / names[-1], "w", format=tarfile.GNU_FORMAT)  # noqa: SIM115

    for p in files:
        if tf is None or size >= limit:
            if tf:
                tf.close()
            tf = new_part()
        rel = f"mars/{p.relative_to(out / 'tiles').as_posix()}"
        digest = _tar_add(tf, f"tiles/v{version}/{rel}", p)
        sums.append(f"{digest}  {rel}")
        size += p.stat().st_size
    if tf is None:
        tf = new_part()
    _tar_add(tf, f"tiles/v{version}/SHA256SUMS", ("\n".join(sums) + "\n").encode())
    _tar_add(tf, "tiles/mars.json", desc_bytes)
    tf.close()
    lines = []
    for name in names:
        h = hashlib.sha256()
        with (dest / name).open("rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        lines.append(f"{h.hexdigest()}  {name}")
    (dest / "MANIFEST.sha256").write_bytes(
        ("\n".join(lines) + "\n").encode()
    )  # LF only, also on Windows
    return idx, len(sums)


# ------------------------------------------------------------------------------ in container
def c_main(argv: list[str]) -> int:
    from osgeo import gdal, osr  # noqa: PLC0415,F401

    gdal.UseExceptions()
    ap = argparse.ArgumentParser()
    ap.add_argument("mode")
    ap.add_argument("--quad")
    ap.add_argument("--delete-16bit", action="store_true")
    ap.add_argument("--z", type=int)
    ap.add_argument("--ys")
    ap.add_argument("--bbox", nargs=4, type=float)
    ap.add_argument("--quads", nargs="*")
    ap.add_argument("--themis", action="store_true")
    ap.add_argument("--debug-ramp", action="store_true")
    ap.add_argument("--out-dir", default="out")
    a = ap.parse_args(argv)
    d = Path("/d")
    return {"to8": c_to8, "tile": c_tile}[a.mode](gdal, d, a)


def c_to8(gdal, d: Path, a: argparse.Namespace) -> int:  # noqa: ANN001
    import numpy as np  # noqa: PLC0415
    from osgeo import osr  # noqa: PLC0415

    q = a.quad
    tone = json.loads((d / "tone.json").read_text())
    meta = json.loads((d / "meta" / f"{q}.json").read_text())
    lo, hi = tone["lo"], tone["hi"]
    raw = np.arange(-32768, 32768, dtype=np.float64)
    v = np.clip(np.rint(1 + 254 * (meta["offset"] + meta["scale"] * raw - lo) / (hi - lo)), 1, 255)
    lut = v.astype(np.uint8)
    if meta["nodata"] is not None:
        lut[int(meta["nodata"]) + 32768] = 0
    strips = sorted((d / "strips" / q).glob("s*.tif"))
    assert strips, f"no strips for {q}"
    w = gdal.Open(str(strips[0])).RasterXSize
    total_h = sum(gdal.Open(str(s)).RasterYSize for s in strips)
    out = d / "q8" / f"{q}.tif"
    out.parent.mkdir(exist_ok=True)
    part = out.with_name(out.name + ".partial")
    dx = (meta["lon_e"] - meta["lon_w"]) / meta["w24"]
    dy = (meta["lat_n"] - meta["lat_s"]) / meta["h24"]
    ds = gdal.GetDriverByName("GTiff").Create(
        str(part), w, total_h, 1, gdal.GDT_Byte,
        ["TILED=YES", "BLOCKXSIZE=512", "BLOCKYSIZE=512", "COMPRESS=LZW", "PREDICTOR=2", "BIGTIFF=YES"],
    )  # fmt: skip
    ds.SetGeoTransform([meta["lon_w"], dx, 0, meta["lat_n"], 0, -dy])
    srs = osr.SpatialReference()
    srs.ImportFromProj4(SRS_GEO)
    ds.SetProjection(srs.ExportToWkt())
    ob = ds.GetRasterBand(1)
    ob.SetNoDataValue(0)
    y_off = 0
    for s in strips:
        src = gdal.Open(str(s))
        sb = src.GetRasterBand(1)
        h = src.RasterYSize
        for r0 in range(0, h, 256):
            n = min(256, h - r0)
            arr = sb.ReadAsArray(0, r0, w, n)
            ob.WriteArray(lut[arr.astype(np.int32) + 32768], 0, y_off + r0)
        y_off += h
    ds.FlushCache()
    ds = None
    chk = gdal.Open(str(part))
    ok = (chk.RasterXSize, chk.RasterYSize) == (w, total_h)
    last = chk.GetRasterBand(1).ReadAsArray(0, total_h - 16, 512, 16)
    first = chk.GetRasterBand(1).ReadAsArray(0, 0, 512, 16)
    chk = None
    if not ok or last is None or first is None:
        print("verify failed")
        return 1
    part.rename(out)
    print(f"{q}: {w}x{total_h} -> {out.name} {out.stat().st_size / 1e9:.2f} GB")
    if a.delete_16bit:
        import shutil  # noqa: PLC0415

        shutil.rmtree(d / "strips" / q)
        print(f"deleted 16-bit strips of {q}")
    return 0


def webp_bytes(gdal, tile) -> bytes:  # noqa: ANN001
    """WebP of one 8-bit tile; 0 = no data. RGB when the tile is full, else RGBA with alpha 0 there."""
    import numpy as np  # noqa: PLC0415

    h, w = tile.shape
    valid = tile > 0
    partial = not valid.all()
    nb = 4 if partial else 3
    if partial:
        # RGB under transparent pixels: the mean of the valid ones (no dark fringe on edges)
        tile = np.where(valid, tile, np.uint8(int(tile[valid].mean() + 0.5)))
    mem = gdal.GetDriverByName("MEM").Create("", w, h, nb, gdal.GDT_Byte)
    for b in range(3):
        mem.GetRasterBand(b + 1).WriteArray(tile)
    if partial:
        mem.GetRasterBand(4).WriteArray(np.where(valid, 255, 0).astype(np.uint8))
    tmp = f"/vsimem/t_{os.getpid()}.webp"
    gdal.GetDriverByName("WEBP").CreateCopy(tmp, mem, options=[f"QUALITY={WEBP_Q}"])
    f = gdal.VSIFOpenL(tmp, "rb")
    gdal.VSIFSeekL(f, 0, 2)
    n = gdal.VSIFTellL(f)
    gdal.VSIFSeekL(f, 0, 0)
    data = gdal.VSIFReadL(1, n, f)
    gdal.VSIFCloseL(f)
    gdal.Unlink(tmp)
    return bytes(data)


def themis_vrt(gdal, d: Path, files: list[Path]):  # noqa: ANN001, ANN201
    """THEMIS strips as one VRT in longitude 0..360 / latitude; refuses a central meridian other than 180."""
    first = gdal.Open(str(files[0]))
    srs = first.GetSpatialRef()
    cm = srs.GetProjParm("central_meridian", -999.0) if srs is not None else -999.0
    if abs(cm - THEMIS_CM) > 1e-6:
        raise SystemExit(f"THEMIS central meridian is {cm}, expected {THEMIS_CM}: refusing to tile")
    meta_p = d / "meta" / "themis.json"
    if meta_p.exists():
        meta = json.loads(meta_p.read_text())
        if abs(meta["w"] * meta["gt"][1] / MDEG - 360.0) > 0.01:
            raise SystemExit("THEMIS width is not 360 degrees: refusing to tile")
        want = math.ceil(meta["h"] / THEMIS_ROWS)
        if len(files) != want:
            raise SystemExit(
                f"THEMIS: {len(files)} strips on disk, {want} expected: download not finished"
            )
    raw = gdal.BuildVRT("", [str(p) for p in files], srcNodata=0, VRTNodata=0)
    gt = raw.GetGeoTransform()
    w, h = raw.RasterXSize, raw.RasterYSize
    lon_w = THEMIS_CM + gt[0] / MDEG  # x = 0 is the central meridian
    bounds = [lon_w, gt[3] / MDEG, lon_w + w * gt[1] / MDEG, (gt[3] + h * gt[5]) / MDEG]
    return gdal.Translate("", raw, format="VRT", outputSRS=SRS_GEO, outputBounds=bounds)


def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def retry_read(gdal, src, kw):  # noqa: ANN001, ANN201
    """Warp + read; retry when the source TIFF gave an incomplete block (seen on Windows Docker)."""
    for attempt in range(1, READ_RETRIES + 1):
        try:
            return gdal.Warp("", src, **kw).ReadAsArray()
        except RuntimeError as e:
            transient = "IReadBlock failed" in str(e) or "TIFFReadEncodedTile" in str(e)
            if not transient or attempt == READ_RETRIES:
                raise
            print(
                f"read error (attempt {attempt}/{READ_RETRIES}), retrying: {str(e)[:200]}",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(READ_RETRY_PAUSE_S)


def sector_fields(sec: dict, lat, lon):  # noqa: ANN001, ANN201
    """Gain and offset of THEMIS tone at pixel rows (lat) and columns (lon): (len(lat), len(lon)) float32.

    sec = tone.json themis_sectors: gain/offset grids; rows run north to south between the latitudes
    row_edges (a 1-degree strip at each belt edge, then cell_deg cells), columns are cell_deg wide from 0 E.
    Bilinear between cell centres (wraps in longitude, clamps beyond the edge rows); beyond +-30 the
    correction fades linearly to identity (gain 1, offset 0) over fade_deg.
    """
    import numpy as np  # noqa: PLC0415

    cell = float(sec["cell_deg"])
    gain, offs = np.asarray(sec["gain"], np.float32), np.asarray(sec["offset"], np.float32)
    rows, cols = gain.shape
    edges = np.asarray(sec["row_edges"], np.float64)
    centres = (edges[:-1] + edges[1:]) / 2.0
    fc = (np.asarray(lon, np.float64) % 360.0) / cell - 0.5
    c0f = np.floor(fc)
    f = (fc - c0f).astype(np.float32)
    c0 = c0f.astype(np.int64) % cols
    c1 = (c0 + 1) % cols
    gr = gain[:, c0] * (1 - f) + gain[:, c1] * f  # (rows, W)
    br = offs[:, c0] * (1 - f) + offs[:, c1] * f
    fr = np.interp(-np.asarray(lat, np.float64), -centres, np.arange(rows, dtype=np.float64))
    r0 = np.minimum(np.floor(fr).astype(np.int64), rows - 1)
    r1 = np.minimum(r0 + 1, rows - 1)
    fv = (fr - r0).astype(np.float32)[:, None]
    g = gr[r0] * (1 - fv) + gr[r1] * fv
    b = br[r0] * (1 - fv) + br[r1] * fv
    fade = max(float(sec["fade_deg"]), 1e-6)
    w = np.clip(1.0 - np.maximum(np.abs(np.asarray(lat)) - 30.0, 0.0) / fade, 0.0, 1.0)
    w = w.astype(np.float32)[:, None]
    return 1.0 + w * (g - 1.0), w * b


def _dilate(m, box: bool):  # noqa: ANN001, ANN202
    out = m.copy()
    out[1:] |= m[:-1]
    out[:-1] |= m[1:]
    out[:, 1:] |= m[:, :-1]
    out[:, :-1] |= m[:, 1:]
    if box:
        out[1:, 1:] |= m[:-1, :-1]
        out[1:, :-1] |= m[:-1, 1:]
        out[:-1, 1:] |= m[1:, :-1]
        out[:-1, :-1] |= m[1:, 1:]
    return out


def hole_ramp(holes, ramp_px: int):  # noqa: ANN001, ANN201
    """CTX weight 0..1 by distance (octagonal, px) from hole pixels: 0 in a hole, k/ramp_px at distance k, 1 from ramp_px on."""
    import numpy as np  # noqa: PLC0415

    w = np.ones(holes.shape, np.float32)
    w[holes] = 0.0
    cover = holes
    for k in range(1, ramp_px):
        nxt = _dilate(cover, box=bool(k % 2 == 0))
        w[nxt & ~cover] = k / ramp_px
        cover = nxt
    return w


def c_tile(gdal, d: Path, a: argparse.Namespace) -> int:  # noqa: ANN001
    import numpy as np  # noqa: PLC0415

    z = a.z
    q8 = [p for p in sorted((d / "q8").glob("MC*.tif")) if not a.quads or p.stem in a.quads]
    vrt_ctx = None
    if q8:
        vrt_ctx = gdal.BuildVRT("", [str(p) for p in q8], srcNodata=0, VRTNodata=0)
    vrt_th = None
    themis = sorted((d / "themis").glob("t*.tif")) if a.themis else []
    if a.themis and not themis:
        raise SystemExit("--themis: no strips in themis/")
    if themis:
        vrt_th = themis_vrt(gdal, d, themis)
    th_alg = "average" if z <= THEMIS_MAX_Z else "bilinear"  # above 96 m THEMIS is stretched
    tone_p = d / "tone.json"
    tone = json.loads(tone_p.read_text())
    lut = (
        np.array(tone["themis_lut"], dtype=np.uint8)
        if "themis_lut" in tone
        else np.arange(256, dtype=np.uint8)
    )
    sectors = tone.get("themis_sectors")
    bbox = a.bbox or [0.0, -90.0, 360.0, 90.0]
    # what a band depends on: a marker with other inputs is not trusted, the band is cut again
    inputs = {
        "z": z,
        "bbox": bbox,
        "ctx": [[p.name, p.stat().st_size, int(p.stat().st_mtime)] for p in q8],
        "themis": [[p.name, p.stat().st_size, int(p.stat().st_mtime)] for p in themis],
        "tone_sha256": sha_file(tone_p),
        "gdal": gdal.__version__,
        "params": PARAMS,
    }
    out = d / a.out_dir
    wdir = out / "work"
    wdir.mkdir(parents=True, exist_ok=True)
    for y in (int(s) for s in a.ys.split(",")):
        if (d / STOP_NAME).exists():
            print(f"INCOMPLETE z{z}: STOP file, worker stops before y{y}", flush=True)
            return 3
        marker = wdir / f"z{z}_y{y}.json"
        if marker.exists():
            rec = json.loads(marker.read_text())
            if rec.get("inputs") == inputs:
                continue
            for x in rec.get("cols", []):  # stale band: remove its tiles before cutting again
                (out / "tiles" / str(z) / str(x) / f"{y}.webp").unlink(missing_ok=True)
            marker.unlink()
            print(f"z{z} y{y}: inputs changed, cutting again", flush=True)
        top, bot = grid.lat_top(z, y), grid.lat_top(z, y) - grid.band_height(z)
        x0, x1 = grid.cols_for_lon_range(z, y, bbox[0], bbox[2])
        tw = grid.tile_width_deg(z, y)
        cols: list[int] = []
        for c0 in range(x0, x1 + 1, COL_CHUNK):
            c1 = min(c0 + COL_CHUNK - 1, x1)
            n = c1 - c0 + 1
            kw = {"format": "MEM", "outputBounds": [c0 * tw, bot, (c1 + 1) * tw, top], "width": n * grid.TILE_PX,
                  "height": grid.TILE_PX, "resampleAlg": "average", "outputType": gdal.GDT_Byte,
                  "srcNodata": 0, "dstNodata": 0, "warpMemoryLimit": 1024, "multithread": False}  # fmt: skip
            pxw, pxh = tw / grid.TILE_PX, grid.dlat(z)
            m = HOLE_MARGIN_PX if (vrt_ctx is not None and vrt_th is not None) else 0
            if m:  # CTX with a margin: the hole ramp is not cut at chunk edges (same pixel grid, shifted)
                kwm = {**kw, "outputBounds": [c0 * tw - m * pxw, bot - m * pxh, (c1 + 1) * tw + m * pxw, top + m * pxh],
                       "width": n * grid.TILE_PX + 2 * m, "height": grid.TILE_PX + 2 * m}  # fmt: skip
                ctx_m = retry_read(gdal, vrt_ctx, kwm)
                ctx = ctx_m[m:-m, m:-m]
            else:
                ctx = (
                    retry_read(gdal, vrt_ctx, kw)
                    if vrt_ctx
                    else np.zeros((grid.TILE_PX, n * grid.TILE_PX), np.uint8)
                )
            debug_img = None
            if vrt_th is not None:
                th = retry_read(gdal, vrt_th, {**kw, "resampleAlg": th_alg})
                lat = top - (np.arange(grid.TILE_PX) + 0.5) * grid.dlat(z)
                lon = c0 * tw + (np.arange(n * grid.TILE_PX) + 0.5) * pxw
                base_v = lut[th].astype(np.float32)
                if sectors:  # ADR-4: THEMIS tone to CTX by cell gain/offset
                    gg, bb = sector_fields(sectors, lat, lon)
                    base_v = np.clip(np.rint(gg * base_v + bb), 1, 255)
                base = np.where(th > 0, base_v, 0).astype(np.uint8)
                wgt = np.clip(30.0 - np.abs(lat), 0.0, 1.0)[:, None]
                if m and ctx.any():  # ADR-5: ramp of CTX weight inward from hole edges
                    latm = top + (m - np.arange(grid.TILE_PX + 2 * m) - 0.5) * pxh
                    lonm = c0 * tw + (np.arange(n * grid.TILE_PX + 2 * m) - m + 0.5) * pxw
                    holes = ctx_m == 0
                    holes[(np.abs(latm) >= 30.0)] = (
                        False  # belt edge: the 29..30 fade does that job
                    )
                    holes[:, (lonm < 0.0) | (lonm >= 360.0)] = (
                        False  # no CTX beyond the planet seam
                    )
                    rw = hole_ramp(holes, HOLE_RAMP_PX)[m:-m, m:-m] if holes.any() else 1.0
                    wgt = wgt * rw
                    if (
                        a.debug_ramp
                    ):  # analysis only (own --out-dir): the CTX weight itself as 8 bit
                        img = np.where(ctx > 0, 1 + np.rint(254 * rw), 1).astype(np.uint8)
                        img = np.broadcast_to(img, ctx.shape) if img.ndim == 0 else img
                        debug_img = img
                mix = np.rint(wgt * ctx + (1 - wgt) * base)
                img = np.where(ctx > 0, np.where(base > 0, mix, ctx), base).astype(np.uint8)
                if a.debug_ramp:
                    img = debug_img if debug_img is not None else np.full(ctx.shape, 255, np.uint8)
            else:
                img = ctx
            for i in range(n):
                tile = img[:, i * grid.TILE_PX : (i + 1) * grid.TILE_PX]
                if not tile.any():
                    continue
                x = c0 + i
                p = out / "tiles" / str(z) / str(x) / f"{y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(webp_bytes(gdal, np.ascontiguousarray(tile)))
                cols.append(x)
        marker.write_text(json.dumps({"z": z, "y": y, "cols": cols, "inputs": inputs}))
        print(f"z{z} y{y}: {len(cols)} tiles", flush=True)
    return 0


def main() -> int:
    if "--in-container" in sys.argv:
        argv = [x for x in sys.argv[1:] if x != "--in-container"]
        return c_main(argv)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("to8", "tile", "manifest", "check", "archive"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=DEFAULT_DATA)
        if name != "to8":
            p.add_argument("--out-dir", default="out", help="output directory under --root")
    sub.choices["to8"].add_argument("--quad", required=True)
    sub.choices["to8"].add_argument("--delete-16bit", action="store_true")
    t = sub.choices["tile"]
    t.add_argument("--z", type=int, required=True)
    t.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    t.add_argument("--workers", type=int, default=4)
    t.add_argument("--quads", nargs="*")
    t.add_argument("--themis", action="store_true")
    t.add_argument(
        "--debug-ramp",
        action="store_true",
        help="write the CTX ramp weight as tiles (analysis, own --out-dir)",
    )
    m = sub.choices["manifest"]
    m.add_argument("--version", type=int, required=True)
    m.add_argument("--out")
    sub.choices["archive"].add_argument("--part-mb", type=int, default=1000)
    a = ap.parse_args()
    a.root = a.root.resolve()
    if "out_dir" in a and (
        not re.fullmatch(r"[A-Za-z0-9_.-]+", a.out_dir) or a.out_dir in {".", ".."}
    ):
        ap.error("--out-dir must be a single directory name")
    return {
        "to8": cmd_to8,
        "tile": cmd_tile,
        "manifest": cmd_manifest,
        "check": cmd_check,
        "archive": cmd_archive,
    }[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
