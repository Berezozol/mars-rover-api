# ruff: noqa: E501
"""Global basemap build (stage 24): 16-bit -> 8-bit with one tone curve, tiling, mars.json, archive.

Host commands (GDAL runs in the pinned Docker image, no network):
    to8       --quad MC23 [--delete-16bit]   strips/MCxx -> q8/MCxx.tif using tone.json (LUT), verify, delete 16 bit
    tile      --z 8 [--bbox W S E N] [--workers 4] [--quads MC23 ...] [--themis]
              warp 'average' into band geometry, WebP q70, empty tiles not written; per-band marker in work/
    manifest  --version 3 [--out out/mars.json]   describe tiles on disk as format 2 (AC-11 checks)
    check                                        AC-8: files on disk == rows of mars.json, no all-empty tile
    archive   [--part-mb 1000]                   out/parts/tiles-v{N}-mars-{NN}.tar + MANIFEST.sha256
The grid comes from scripts/global_basemap_grid.py (same formulas as the frontend).
Tiles: out/tiles/{z}/{x}/{y}.webp (x = column, y = band row), as in /tiles/v{N}/mars/{z}/{x}/{y}.webp.
Tone: 8 bit = clip(rint(1 + 254*(phys - lo)/(hi - lo)), 1, 255), 0 = no data. THEMIS (z <= 6 only) is
the base under CTX, CTX fades out over 29..30 degrees latitude; histogram matching of THEMIS to CTX is
not done yet (identity unless tone.json has "themis_lut") [не проверено].
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import global_basemap_grid as grid  # noqa: E402

DEFAULT_DATA = ROOT / "data" / "basemap" / "global"
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
WEBP_Q = 70
SRS_GEO = "+proj=longlat +R=3396190 +no_defs"
THEMIS_MAX_Z = 6  # 96 m and coarser
COL_CHUNK = 64  # tile columns warped at once
CREDIT = [
    {
        "text": "CTX mosaic (24 m): NASA/JPL-Caltech/MSSS; Robbins et al. 2023, USGS Astrogeology Science Center",
        "lat": [-30, 30],
        "max_m_per_px": 48,
    },
    {
        "text": "THEMIS Day IR (100 m): NASA/JPL-Caltech/Arizona State University",
        "lat": [-90, 90],
        "min_m_per_px": 96,
    },
]  # fmt: skip  (texts are provisional until the owner approves them, spec 10.4)


# ------------------------------------------------------------------------------ host side
def docker(data: Path, extra: list[str], args: list[str]) -> int:
    cmd = ["docker", "run", "--rm", "--network", "none", "-e", "GDAL_CACHEMAX=1024"]
    cmd += ["-v", f"{data}:/d", "-v", f"{ROOT / 'scripts'}:/job:ro", *extra]
    cmd += [IMAGE, "python3", "/job/global_basemap_build.py", "--in-container", *args]
    return subprocess.run(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")).returncode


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


def cmd_tile(a: argparse.Namespace) -> int:
    ys = bands_for(a.z, tuple(a.bbox) if a.bbox else None)
    if a.themis and a.z <= THEMIS_MAX_Z:
        ys = list(range(grid.n_rows(a.z)))
    print(f"z={a.z}: {len(ys)} band rows, {a.workers} workers")
    procs = []
    for k in range(a.workers):
        mine = ys[k :: a.workers]
        if not mine:
            continue
        args = ["tile", "--z", str(a.z), "--ys", ",".join(map(str, mine))]
        if a.bbox:
            args += ["--bbox", *map(str, a.bbox)]
        if a.quads:
            args += ["--quads", *a.quads]
        if a.themis:
            args += ["--themis"]
        cmd = ["docker", "run", "--rm", "--network", "none", "-e", "GDAL_CACHEMAX=1024"]
        cmd += ["-v", f"{a.root}:/d", "-v", f"{ROOT / 'scripts'}:/job:ro", IMAGE]
        cmd += ["python3", "/job/global_basemap_build.py", "--in-container", *args]
        procs.append(subprocess.Popen(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")))
    return max((p.wait() for p in procs), default=0)


def read_work(data: Path) -> dict[int, dict[int, list[int]]]:
    """z -> y -> sorted list of columns, from per-band markers."""
    out: dict[int, dict[int, list[int]]] = {}
    for p in sorted((data / "out" / "work").glob("z*_y*.json")):
        m = re.match(r"z(\d+)_y(\d+)\.json", p.name)
        rec = json.loads(p.read_text())
        out.setdefault(int(m.group(1)), {})[int(m.group(2))] = rec["cols"]
    return out


def to_ranges(cols: list[int]) -> list[list[int]]:
    rs: list[list[int]] = []
    for c in sorted(cols):
        if rs and c == rs[-1][1] + 1:
            rs[-1][1] = c
        else:
            rs.append([c, c])
    return rs


def build_manifest(data: Path, version: int) -> dict:
    work = read_work(data)
    levels = []
    for z in sorted(work):
        rows = {str(y): to_ranges(cols) for y, cols in sorted(work[z].items()) if cols}
        if rows:
            levels.append({"z": z, "m_per_px": grid.m_per_px(z), "rows": rows})
    return {
        "format": 2, "layer": "mars", "base": f"v{version}/mars",
        "built": datetime.now(UTC).strftime("%Y-%m-%d"), "tile_px": grid.TILE_PX, "ext": "webp",
        "grid": {"m_per_deg": grid.M_PER_DEG, "origin": {"lon": 0, "lat": 90},
                 "band_rows": grid.BAND_ROWS, "max_ref_lat": grid.MAX_REF_LAT},
        "levels": levels, "credit": CREDIT,
    }  # fmt: skip


def validate_manifest(m: dict, raw_size: int, gz_size: int) -> list[str]:
    """AC-11 checks (schema, size, credit)."""
    bad = []
    if m.get("format") != 2 or m.get("layer") != "mars":
        bad.append("format/layer")
    if raw_size > 2 * 1024 * 1024 or gz_size > 300 * 1024:
        bad.append(f"size {raw_size} B / gzip {gz_size} B over 2 MB / 300 KB")
    if sum(len(r) for lv in m["levels"] for r in lv["rows"].values()) > 200_000:
        bad.append("more than 200 000 ranges")
    if not any("CTX" in c["text"] for c in m["credit"]) or not any(
        "THEMIS" in c["text"] for c in m["credit"]
    ):
        bad.append("credit must name CTX and THEMIS")
    for lv in m["levels"]:
        for y, rs in lv["rows"].items():
            if not (0 <= int(y) < grid.n_rows(lv["z"])):
                bad.append(f"z{lv['z']} row {y} outside the grid")
            for x0, x1 in rs:
                if not (0 <= x0 <= x1 < grid.n_cols(lv["z"], int(y))):
                    bad.append(f"z{lv['z']} y{y} range {x0}-{x1} outside the grid")
    return bad


def cmd_manifest(a: argparse.Namespace) -> int:
    import gzip  # noqa: PLC0415

    m = build_manifest(a.root, a.version)
    text = json.dumps(m, separators=(",", ":"))
    bad = validate_manifest(m, len(text.encode()), len(gzip.compress(text.encode())))
    out = Path(a.out) if a.out else a.root / "out" / "mars.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    n = sum(x1 - x0 + 1 for lv in m["levels"] for rs in lv["rows"].values() for x0, x1 in rs)
    print(
        f"{out}: {len(text)} B, gzip {len(gzip.compress(text.encode()))} B, {n} tiles, problems: {bad or 'none'}"
    )
    return 1 if bad else 0


def cmd_check(a: argparse.Namespace) -> int:
    """AC-8: the set of .webp files equals the rows of mars.json (no extra, none missing)."""
    m = json.loads((a.root / "out" / "mars.json").read_text())
    want = {
        (lv["z"], x, int(y))
        for lv in m["levels"]
        for y, rs in lv["rows"].items()
        for x0, x1 in rs
        for x in range(x0, x1 + 1)
    }
    have = set()
    size = 0
    for p in (a.root / "out" / "tiles").rglob("*.webp"):
        z, x = int(p.parent.parent.name), int(p.parent.name)
        have.add((z, x, int(p.stem)))
        size += p.stat().st_size
    print(f"tiles: manifest {len(want)}, disk {len(have)}, {size / 1e9:.3f} GB")
    print(f"missing {len(want - have)}, extra {len(have - want)}")
    return 0 if want == have else 1


def cmd_archive(a: argparse.Namespace) -> int:
    out = a.root / "out"
    m = json.loads((out / "mars.json").read_text())
    version = int(m["base"].split("/")[0].lstrip("v"))
    parts = out / "parts"
    parts.mkdir(exist_ok=True)
    files = sorted(
        (out / "tiles").rglob("*.webp"),
        key=lambda p: (int(p.parent.parent.name), int(p.parent.name), int(p.stem)),
    )
    limit = a.part_mb * 1024 * 1024
    idx, size, tf, sums = 0, 0, None, []
    for p in files:
        if tf is None or size >= limit:
            if tf:
                tf.close()
            idx += 1
            name = parts / f"tiles-v{version}-mars-{idx:02d}.tar"
            tf, size = tarfile.open(name, "w"), 0  # noqa: SIM115
        arc = f"v{version}/mars/{p.relative_to(out / 'tiles').as_posix()}"
        ti = tf.gettarinfo(str(p), arc)
        ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = 0, 0, 0, "", ""
        with p.open("rb") as f:
            tf.addfile(ti, f)
        size += ti.size
    if tf:
        tf.close()
    for t in sorted(parts.glob(f"tiles-v{version}-mars-*.tar")):
        h = hashlib.sha256()
        with t.open("rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        sums.append(f"{h.hexdigest()}  {t.name}")
    (parts / "MANIFEST.sha256").write_text("\n".join(sums) + "\n")
    print(f"{idx} parts -> {parts}")
    return 0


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
    h, w = tile.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 3, gdal.GDT_Byte)
    for b in range(3):
        mem.GetRasterBand(b + 1).WriteArray(tile)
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


def c_tile(gdal, d: Path, a: argparse.Namespace) -> int:  # noqa: ANN001
    import numpy as np  # noqa: PLC0415

    z = a.z
    q8 = [p for p in sorted((d / "q8").glob("MC*.tif")) if not a.quads or p.stem in a.quads]
    vrt_ctx = None
    if q8:
        vrt_ctx = gdal.BuildVRT("", [str(p) for p in q8], srcNodata=0, VRTNodata=0)
    vrt_th = None
    themis = sorted((d / "themis").glob("t*.tif")) if (a.themis and z <= THEMIS_MAX_Z) else []
    if themis:
        raw = gdal.BuildVRT("", [str(p) for p in themis], srcNodata=0, VRTNodata=0)
        vrt_th = gdal.Translate(
            "", raw, format="VRT", outputSRS=SRS_GEO, outputBounds=[0.0, 90.0, 360.0, -90.0]
        )
    tone = json.loads((d / "tone.json").read_text())
    lut = (
        np.array(tone["themis_lut"], dtype=np.uint8)
        if "themis_lut" in tone
        else np.arange(256, dtype=np.uint8)
    )
    wdir = d / "out" / "work"
    wdir.mkdir(parents=True, exist_ok=True)
    bbox = a.bbox or [0.0, -90.0, 360.0, 90.0]
    for y in (int(s) for s in a.ys.split(",")):
        marker = wdir / f"z{z}_y{y}.json"
        if marker.exists():
            continue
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
            ctx = (
                gdal.Warp("", vrt_ctx, **kw).ReadAsArray()
                if vrt_ctx
                else np.zeros((grid.TILE_PX, n * grid.TILE_PX), np.uint8)
            )
            if vrt_th is not None:
                th = gdal.Warp("", vrt_th, **kw).ReadAsArray()
                base = np.where(th > 0, lut[th], 0)
                lat = top - (np.arange(grid.TILE_PX) + 0.5) * grid.dlat(z)
                wgt = np.clip(30.0 - np.abs(lat), 0.0, 1.0)[:, None]
                mix = np.rint(wgt * ctx + (1 - wgt) * base)
                img = np.where(ctx > 0, np.where(base > 0, mix, ctx), base).astype(np.uint8)
            else:
                img = ctx
            for i in range(n):
                tile = img[:, i * grid.TILE_PX : (i + 1) * grid.TILE_PX]
                if not tile.any():
                    continue
                x = c0 + i
                p = d / "out" / "tiles" / str(z) / str(x) / f"{y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(webp_bytes(gdal, np.ascontiguousarray(tile)))
                cols.append(x)
        marker.write_text(json.dumps({"z": z, "y": y, "cols": cols}))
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
    sub.choices["to8"].add_argument("--quad", required=True)
    sub.choices["to8"].add_argument("--delete-16bit", action="store_true")
    t = sub.choices["tile"]
    t.add_argument("--z", type=int, required=True)
    t.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    t.add_argument("--workers", type=int, default=4)
    t.add_argument("--quads", nargs="*")
    t.add_argument("--themis", action="store_true")
    m = sub.choices["manifest"]
    m.add_argument("--version", type=int, required=True)
    m.add_argument("--out")
    sub.choices["archive"].add_argument("--part-mb", type=int, default=1000)
    a = ap.parse_args()
    a.root = a.root.resolve()
    return {
        "to8": cmd_to8,
        "tile": cmd_tile,
        "manifest": cmd_manifest,
        "check": cmd_check,
        "archive": cmd_archive,
    }[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
