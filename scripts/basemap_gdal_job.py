# ruff: noqa: E501
"""In-container part of the basemap build (pinned GDAL image, no network).

Started by scripts/basemap_build.py through ``docker run --network none``; do not run on the host.
Mounts: /src (sources, ro), /loc (data/locations, ro), /job (this directory, ro),
        /work (scratch, rw), /out (tiles, rw), /check (check output, rw).

Modes: build, verify, ac2, ac3, seam, info, sums.  Scheme: docs/proposals/route-map-basemap.md
(ADR-2..7, 6.2, 6.3).  Everything is deterministic: fixed grid, fixed resampling, fixed encoder.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import random
import shutil
import sys
import time
from pathlib import Path

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
gdal.SetConfigOption("GDAL_CACHEMAX", "2048")

R_MARS = 3396190.0
M_PER_DEG = R_MARS * math.pi / 180.0  # metres per degree on the source sphere
TILE = 512
# Build profile (env BASEMAP_PROFILE, set by basemap_build.py --profile):
#   v1  z0..z7, z5..z7 in the +-1 km corridor, z0..z4 over route bbox + 3 km (default, unchanged)
#   v2  z0..z7 over the full footprint of the sources, plus z8 (0.25 m/px) in the +-1 km corridor
PROFILE = os.environ.get("BASEMAP_PROFILE", "v1")
if PROFILE not in ("v1", "v2"):
    raise SystemExit(f"unknown BASEMAP_PROFILE {PROFILE!r}")
FULL = PROFILE == "v2"
ZREF = 7  # grid is defined from z7 (0.5 m/px); finer levels halve it
ZMAX = 8 if FULL else 7
CORRIDOR_M = 1000.0
SNAP_M = 10.0  # traverse vertices are snapped to a 10 m grid before the corridor mask is stamped
MASK_M = 1010.0  # 1000 m + 7.1 m snapping + 1.4 m pixel quantisation + margin
BOX_M = 3000.0
SRS_GEO = f"+proj=longlat +R={int(R_MARS)} +no_defs"
SRS_EQC = f"+proj=eqc +lat_ts=0 +lon_0=0 +R={int(R_MARS)} +no_defs"
CREDIT = {
    "curiosity": (
        "Basemap: HiRISE orthomosaic, NASA/JPL-Caltech/University of Arizona; mosaic by "
        "T. Parker and F. J. Calef III (JPL), USGS Astrogeology Science Center."
    ),
    "perseverance": (
        "Basemap: HiRISE orthomosaics, NASA/JPL-Caltech/University of Arizona; USGS "
        "Astrogeology Science Center (Fergason et al. 2020; Bland et al. 2024)."
    ),
}
TRAVERSE = {"curiosity": "/loc/MSL_traverse.json", "perseverance": "/loc/M20_traverse.json"}
WAYPOINTS = {"curiosity": "/loc/MSL_waypoints.json", "perseverance": "/loc/M20_waypoints.json"}


# ----------------------------------------------------------------------------- sources / grid
def source_paths(rover: str) -> list[str]:
    """Bottom-to-top order (later files are drawn on top in the VRT)."""
    if rover == "curiosity":
        return ["/src/gale_color_cog.tif"]
    msr = sorted(glob.glob("/src/msr/**/*Orthomosaic*NoBlend*.tif", recursive=True))
    out = [msr[0]] if msr and os.environ.get("USE_MSR", "1") == "1" else []
    return out + ["/src/jezero_trn_soc006.tif"]


def source_dataset(rover: str, work: str):
    paths = source_paths(rover)
    if len(paths) == 1:
        return gdal.Open(paths[0])
    vrt = f"{work}/{rover}_src.vrt"
    top_first = os.environ.get("VRT_ORDER", "msr_then_trn")
    if top_first == "trn_then_msr":
        paths = paths[::-1]
    ds = gdal.BuildVRT(vrt, paths, srcNodata=0, VRTNodata=0, allowProjectionDifference=True)
    ds.FlushCache()
    return ds


def dataset_bounds(ds) -> tuple[float, float, float, float]:
    """(min_lon, max_lon, min_lat, max_lat) of an eqc lat_ts=0 dataset on the source sphere."""
    gt = ds.GetGeoTransform()
    x0, y0 = gt[0], gt[3]
    x1, y1 = x0 + gt[1] * ds.RasterXSize, y0 + gt[5] * ds.RasterYSize
    return (x0 / M_PER_DEG, x1 / M_PER_DEG, y1 / M_PER_DEG, y0 / M_PER_DEG)


def load_vertices(path: str) -> np.ndarray:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    pts = []
    for f in data["features"]:
        g = f["geometry"]
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        if g["type"] not in ("MultiLineString", "LineString"):
            continue
        for line in lines:
            pts += [(c[0], c[1]) for c in line]
    return np.array(pts, dtype=np.float64)


class Grid:
    """Degree grid of ADR-2: one origin per rover, dlat/dlon per level, 2x2 nesting."""

    def __init__(self, pts: np.ndarray, extent: tuple | None = None):
        """``extent`` (min_lon, max_lon, min_lat, max_lat): widen the origin so that no tile index is negative."""
        lon, lat = pts[:, 0], pts[:, 1]
        self.lat_ref = round(float((lat.min() + lat.max()) / 2), 2)
        cl = math.cos(math.radians(self.lat_ref))
        self.cos = cl
        m3 = BOX_M / M_PER_DEG
        w0, n0 = float(lon.min()) - m3 / cl, float(lat.max()) + m3
        if extent is not None:
            w0, n0 = min(w0, extent[0] - m3 / cl), max(n0, extent[3] + m3)
        self.olon = round(math.floor(w0 * 100) / 100, 2)
        self.olat = round(math.ceil(n0 * 100) / 100, 2)
        d7 = float(f"{0.5 / M_PER_DEG:.12g}")
        l7 = float(f"{d7 / cl:.12g}")
        self.dlat = {z: d7 * 2 ** (ZREF - z) for z in range(ZMAX + 1)}
        self.dlon = {z: l7 * 2 ** (ZREF - z) for z in range(ZMAX + 1)}
        self.lon_min, self.lon_max = float(lon.min()), float(lon.max())
        self.lat_min, self.lat_max = float(lat.min()), float(lat.max())
        self.m3_lat, self.m3_lon = m3, m3 / cl

    def px(self, lon, lat, z):
        """Global pixel coordinates (float) of lon/lat at level z."""
        return (lon - self.olon) / self.dlon[z], (self.olat - lat) / self.dlat[z]


# ----------------------------------------------------------------------------- pixel helpers
def down2(rgb: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """2x2 reduction: colour weighted by alpha, alpha = max (never shrinks coverage)."""
    h, w = a.shape
    wt = (a.astype(np.float32) / 255.0).reshape(h // 2, 2, w // 2, 2)
    den = wt.sum(axis=(1, 3))
    out = np.zeros((rgb.shape[0], h // 2, w // 2), dtype=np.uint8)
    for c in range(rgb.shape[0]):
        ch = rgb[c].astype(np.float32).reshape(h // 2, 2, w // 2, 2)
        num = (ch * wt).sum(axis=(1, 3))
        with np.errstate(invalid="ignore", divide="ignore"):
            v = np.where(den > 0, num / den, 0.0)
        out[c] = np.clip(np.rint(v), 0, 255).astype(np.uint8)
    amax = a.reshape(h // 2, 2, w // 2, 2).max(axis=(1, 3))
    return out, amax


def feather_alpha(a: np.ndarray, f: float, outside_invalid: bool = False) -> np.ndarray:
    """Alpha ramp inward from the edge of valid data (alpha > 0): alpha * min(1, d / f).

    ``d`` is the Euclidean distance in pixels to the nearest pixel with alpha 0 (an edge pixel has
    d = 1, so the ramp reaches 255 at d = f).  Only pixels within f of an invalid pixel are
    touched.  ``outside_invalid``: pixels beyond the array are no data (whole-level rasters);
    otherwise they count as valid and the caller supplies a margin of >= ceil(f) px.
    """
    if f <= 0:
        return a
    r = int(math.ceil(f))
    inv = np.pad(a == 0, r, constant_values=outside_invalid)
    if not inv.any():
        return a
    dil = inv.copy()
    for axis in (0, 1):
        src = dil.copy()
        for s in range(1, r + 1):
            sl_a = [slice(None)] * 2
            sl_b = [slice(None)] * 2
            sl_a[axis], sl_b[axis] = slice(s, None), slice(None, -s)
            dil[tuple(sl_a)] |= src[tuple(sl_b)]
            dil[tuple(sl_b)] |= src[tuple(sl_a)]
    band = (dil & ~inv)[r:-r, r:-r]
    ys, xs = np.nonzero(band)
    if ys.size == 0:
        return a
    ys, xs = ys + r, xs + r
    d2 = np.full(ys.size, f * f + 1.0)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            q = dy * dy + dx * dx
            if q == 0 or q > f * f:
                continue
            d2 = np.where(inv[ys + dy, xs + dx], np.minimum(d2, q), d2)
    ramp = np.clip(np.sqrt(d2) / f, 0.0, 1.0)
    out = a.copy()
    out[ys - r, xs - r] = np.rint(a[ys - r, xs - r] * ramp).astype(np.uint8)
    return out


def write_webp(path: str, rgb: np.ndarray, a: np.ndarray, quality: int) -> int:
    h, w = a.shape
    rgb = rgb.copy()
    opaque = bool(a.min() == 255)
    if not opaque:
        hole = a == 0
        if hole.any() and not hole.all():
            for c in range(3):
                rgb[c][hole] = int(rgb[c][~hole].mean())
    nb = 3 if opaque else 4
    mem = gdal.GetDriverByName("MEM").Create("", w, h, nb, gdal.GDT_Byte)
    for c in range(3):
        mem.GetRasterBand(c + 1).WriteArray(rgb[c])
    mem.GetRasterBand(1).SetColorInterpretation(gdal.GCI_RedBand)
    mem.GetRasterBand(2).SetColorInterpretation(gdal.GCI_GreenBand)
    mem.GetRasterBand(3).SetColorInterpretation(gdal.GCI_BlueBand)
    if nb == 4:
        mem.GetRasterBand(4).WriteArray(a)
        mem.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    gdal.GetDriverByName("WEBP").CreateCopy(path, mem, options=[f"QUALITY={quality}", "METHOD=4"])
    mem = None
    aux = path + ".aux.xml"
    if os.path.exists(aux):
        os.remove(aux)
    return os.path.getsize(path)


def read_webp(path: str) -> tuple[np.ndarray, np.ndarray]:
    ds = gdal.Open(path)
    arr = ds.ReadAsArray()
    if ds.RasterCount == 3:
        return arr, np.full(arr.shape[1:], 255, dtype=np.uint8)
    return arr[:3], arr[3]


def warp_window(src, g: Grid, z: int, gx: int, gy: int, w: int, h: int, ovr: str):
    """Warp a window of the level-z global pixel grid; returns (rgb(3,h,w), alpha(h,w))."""
    west = g.olon + gx * g.dlon[z]
    east = west + w * g.dlon[z]
    north = g.olat - gy * g.dlat[z]
    south = north - h * g.dlat[z]
    args = [
        "-of", "MEM", "-s_srs", SRS_EQC, "-t_srs", SRS_GEO,
        "-te", repr(west), repr(south), repr(east), repr(north), "-ts", str(w), str(h),
        "-r", "average", "-dstalpha", "-ovr", ovr, "-multi", "-wo", "NUM_THREADS=ALL_CPUS",
        "-wm", "1024",
    ]  # fmt: skip
    ds = gdal.Warp("", src, options=args)
    arr = ds.ReadAsArray()
    ds = None
    if arr.ndim == 2:
        arr = arr[None]
    a = arr[-1]
    rgb = arr[:-1]
    if rgb.shape[0] == 1:
        rgb = np.repeat(rgb, 3, axis=0)
    return rgb, a


def warp_padded(src, g: Grid, z: int, gx: int, gy: int, w: int, h: int, ovr: str, pad: int):
    """Like warp_window, but also returns the alpha of the window grown by ``pad`` px on every side.

    The colour and alpha of the window itself come from the very same warp call as without a
    margin (so they stay identical to v2: GDAL's approximate transformer depends on the window).
    The margin is warped as four thin strips and is only used to measure the distance to the edge.
    """
    rgb, al = warp_window(src, g, z, gx, gy, w, h, ovr)
    if pad == 0:
        return rgb, al, al
    big = np.zeros((h + 2 * pad, w + 2 * pad), dtype=np.uint8)
    big[pad:-pad, pad:-pad] = al
    big[:pad] = warp_window(src, g, z, gx - pad, gy - pad, w + 2 * pad, pad, ovr)[1]
    big[-pad:] = warp_window(src, g, z, gx - pad, gy + h, w + 2 * pad, pad, ovr)[1]
    big[pad:-pad, :pad] = warp_window(src, g, z, gx - pad, gy, pad, h, ovr)[1]
    big[pad:-pad, -pad:] = warp_window(src, g, z, gx + w, gy, pad, h, ovr)[1]
    return rgb, al, big


def maxpool2(a: np.ndarray) -> np.ndarray:
    h, w = a.shape
    return a.reshape(h // 2, 2, w // 2, 2).max(axis=(1, 3))


# ----------------------------------------------------------------------------- build
def build_mask(g: Grid, pts: np.ndarray):
    """Corridor mask at z5 (2 m/px) over whole z5 tiles; returns (mask, tx0, ty0)."""
    z = 5
    x, y = g.px(pts[:, 0], pts[:, 1], z)
    step = SNAP_M / 2.0  # z5 pixel = 2 m
    cx, cy = np.floor(x / step).astype(np.int64), np.floor(y / step).astype(np.int64)
    cells = np.unique(np.stack([cx, cy], axis=1), axis=0)
    ix = (cells[:, 0] * step + step / 2).astype(np.int64)  # centre pixel of the snapped cell
    iy = (cells[:, 1] * step + step / 2).astype(np.int64)
    r_px = MASK_M / 2.0
    r = int(math.ceil(r_px))
    yy, xx = np.mgrid[-r : r + 1, -r : r + 1]
    disc = (xx * xx + yy * yy) <= r_px * r_px
    tx0, tx1 = (ix.min() - r) // TILE, (ix.max() + r) // TILE
    ty0, ty1 = (iy.min() - r) // TILE, (iy.max() + r) // TILE
    mask = np.zeros(((ty1 - ty0 + 1) * TILE, (tx1 - tx0 + 1) * TILE), dtype=bool)
    ox, oy = tx0 * TILE, ty0 * TILE
    for cxp, cyp in zip(ix.tolist(), iy.tolist(), strict=True):
        x0, y0 = cxp - r - ox, cyp - r - oy
        mask[y0 : y0 + disc.shape[0], x0 : x0 + disc.shape[1]] |= disc
    return mask, int(tx0), int(ty0)


class Stats:
    def __init__(self):
        self.tiles = {z: set() for z in range(ZMAX + 1)}
        self.bytes = {z: 0 for z in range(ZMAX + 1)}
        self.opaque_px = {z: 0 for z in range(ZMAX + 1)}

    def add(self, z, x, y, nbytes, a):
        self.tiles[z].add((x, y))
        self.bytes[z] += nbytes
        self.opaque_px[z] += int((a > 0).sum())


def rows_of(tiles: set) -> dict:
    by_y: dict[int, list[int]] = {}
    for x, y in tiles:
        by_y.setdefault(y, []).append(x)
    rows = {}
    for y in sorted(by_y):
        xs = sorted(by_y[y])
        ranges = []
        s = p = xs[0]
        for x in xs[1:]:
            if x == p + 1:
                p = x
                continue
            ranges.append([s, p])
            s = p = x
        ranges.append([s, p])
        rows[str(y)] = ranges
    return rows


def full_chunks(g: Grid, cov) -> list[tuple[int, int]]:
    """z5 tiles (1024 m) touching the source footprint box, row-major (keeps the GDAL block cache warm)."""
    w5, h5 = TILE * g.dlon[5], TILE * g.dlat[5]
    x0, x1 = int(math.floor((cov[0] - g.olon) / w5)), int(math.floor((cov[1] - g.olon) / w5))
    y0, y1 = int(math.floor((g.olat - cov[3]) / h5)), int(math.floor((g.olat - cov[2]) / h5))
    return [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]


def pick_part(items: list, part: str) -> list:
    """``part`` 'k/n': k-th contiguous block of n (0-based)."""
    k, n = (int(v) for v in part.split("/"))
    return items[len(items) * k // n : len(items) * (k + 1) // n]


def stats_from_disk(st: Stats, tiles_root: str) -> None:
    for p in glob.glob(f"{tiles_root}/*/*/*.webp"):
        z, x, y = p.replace("\\", "/").rsplit("/", 3)[1:]
        st.tiles[int(z)].add((int(x), int(y[:-5])))
        st.bytes[int(z)] += os.path.getsize(p)


def do_build(a) -> None:
    rover, ver, stage = a.rover, a.version, a.stage
    feather = float(a.feather_px)
    if feather > 0 and not FULL:
        raise SystemExit("--feather-px needs BASEMAP_PROFILE=v2")
    pts = load_vertices(TRAVERSE[rover])
    work = f"/work/{rover}"
    tiles_root = f"/out/tiles/v{ver}/{rover}"
    if stage in ("all", "clean"):
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(tiles_root, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    if stage == "clean":
        return
    src = source_dataset(rover, work)
    cov = dataset_bounds(src)
    g = Grid(pts, cov if FULL else None)
    print(json.dumps({"rover": rover, "profile": PROFILE, "stage": stage, "grid_lat_ref": g.lat_ref,
                      "origin": [g.olon, g.olat], "source_bounds": cov, "sources": source_paths(rover)}), flush=True)  # fmt: skip
    st = Stats()
    t0 = time.time()

    def emit(z, x, y, rgb, al):
        if al.max() == 0:
            return
        n = write_webp(f"{tiles_root}/{z}/{x}/{y}.webp", rgb, al, a.quality)
        st.add(z, x, y, n, al)

    # corridor mask (z5 grid, 2 m/px): z5..z7 in v1, z8 in v2
    mask = tx0 = ty0 = None
    if stage in ("all", "z57", "z8") and (not FULL or stage in ("all", "z8")):
        mask, tx0, ty0 = build_mask(g, pts)
        print(
            f"mask {mask.shape}, {int(mask.sum())} px at 2 m/px, {time.time() - t0:.0f} s",
            flush=True,
        )

    def corridor_chunks():
        out = []
        for by in range(mask.shape[0] // TILE):
            for bx in range(mask.shape[1] // TILE):
                if mask[by * TILE : (by + 1) * TILE, bx * TILE : (bx + 1) * TILE].any():
                    out.append((tx0 + bx, ty0 + by, bx, by))
        return out

    # --- z5..z7: chunk = one z5 tile (2048 x 2048 px at z7). v1: corridor only; v2: whole footprint
    if stage in ("all", "z57"):
        chunks = [(x, y, None, None) for x, y in full_chunks(g, cov)] if FULL else corridor_chunks()
        print(f"{len(chunks)} z5 chunks", flush=True)
        chunks = pick_part(chunks, a.part)
        print(f"{len(chunks)} z5 chunks in part {a.part}", flush=True)
        p7 = 4 * int(math.ceil(feather))  # margin (z7 px) so the ramp sees the neighbouring chunks
        for n, (x5, y5, bx, by) in enumerate(chunks):
            rgb, al, big = warp_padded(src, g, 7, x5 * 2048, y5 * 2048, 2048, 2048, "NONE", p7)
            if al.max() == 0:
                continue
            if bx is not None:
                m = mask[by * TILE : (by + 1) * TILE, bx * TILE : (bx + 1) * TILE]
                al = np.where(np.repeat(np.repeat(m, 4, axis=0), 4, axis=1), al, 0).astype(np.uint8)
            level = {7: (rgb, al)}
            level[6] = down2(*level[7])
            level[5] = down2(*level[6])
            bigs = {7: big}
            bigs[6] = maxpool2(bigs[7])
            bigs[5] = maxpool2(bigs[6])
            for z in (7, 6, 5):
                c, k = level[z]
                if feather > 0:
                    pz = p7 >> (7 - z)
                    k = feather_alpha(bigs[z], feather)[pz:-pz, pz:-pz]
                per = 1 << (z - 5)
                for j in range(per):
                    for i in range(per):
                        sl = (slice(j * TILE, (j + 1) * TILE), slice(i * TILE, (i + 1) * TILE))
                        emit(z, x5 * per + i, y5 * per + j, c[:, sl[0], sl[1]], k[sl])
            if n % 10 == 0:
                print(f"  chunk {n + 1}/{len(chunks)} ({time.time() - t0:.0f} s)", flush=True)

    # --- z8 (v2): corridor only, native 0.25 m/px, chunk = one z5 tile (4096 x 4096 px at z8)
    if FULL and stage in ("all", "z8"):
        chunks = pick_part(corridor_chunks(), a.part)
        print(f"{len(chunks)} z8 chunks in part {a.part}", flush=True)
        for n, (x5, y5, _bx, _by) in enumerate(chunks):
            p8 = int(math.ceil(feather))
            rgb, al, big = warp_padded(src, g, 8, x5 * 4096, y5 * 4096, 4096, 4096, "NONE", p8)
            al = big
            wx0, wy0 = x5 * 4096 - p8, y5 * 4096 - p8
            cx0, cy0 = wx0 // 8, wy0 // 8
            cx1, cy1 = (wx0 + al.shape[1] - 1) // 8 + 1, (wy0 + al.shape[0] - 1) // 8 + 1
            mw = np.zeros((cy1 - cy0, cx1 - cx0), dtype=bool)
            ya, yb = max(cy0, ty0 * TILE), min(cy1, ty0 * TILE + mask.shape[0])
            xa, xb = max(cx0, tx0 * TILE), min(cx1, tx0 * TILE + mask.shape[1])
            if ya < yb and xa < xb:
                mw[ya - cy0 : yb - cy0, xa - cx0 : xb - cx0] = mask[
                    ya - ty0 * TILE : yb - ty0 * TILE, xa - tx0 * TILE : xb - tx0 * TILE
                ]
            mw = np.repeat(np.repeat(mw, 8, axis=0), 8, axis=1)
            oy, ox = wy0 - cy0 * 8, wx0 - cx0 * 8
            mw = mw[oy : oy + al.shape[0], ox : ox + al.shape[1]]
            al = np.where(mw, al, 0).astype(np.uint8)
            al = feather_alpha(al, feather)
            if p8:
                al = al[p8:-p8, p8:-p8]
            for j in range(8):
                for i in range(8):
                    sl = (slice(j * TILE, (j + 1) * TILE), slice(i * TILE, (i + 1) * TILE))
                    emit(8, x5 * 8 + i, y5 * 8 + j, rgb[:, sl[0], sl[1]], al[sl])
            if n % 10 == 0:
                print(f"  z8 chunk {n + 1}/{len(chunks)} ({time.time() - t0:.0f} s)", flush=True)

    # --- z0..z4: v1 bbox + 3 km clipped to the source; v2 the whole source box. One warp at 4 m/px
    if stage in ("all", "z04"):
        if FULL:
            bw, be, bs, bn = cov
        else:
            bw = max(g.lon_min - g.m3_lon, cov[0])
            be = min(g.lon_max + g.m3_lon, cov[1])
            bs = max(g.lat_min - g.m3_lat, cov[2])
            bn = min(g.lat_max + g.m3_lat, cov[3])
        gx0 = int(math.floor((bw - g.olon) / g.dlon[4]))
        gx1 = int(math.ceil((be - g.olon) / g.dlon[4]))
        gy0 = int(math.floor((g.olat - bn) / g.dlat[4]))
        gy1 = int(math.ceil((g.olat - bs) / g.dlat[4]))
        w4, h4 = gx1 - gx0, gy1 - gy0
        rgb4, al4 = warp_window(src, g, 4, gx0, gy0, w4, h4, "AUTO")
        print(f"z4 raster {w4}x{h4} ({time.time() - t0:.0f} s)", flush=True)
        cur: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
        for ty in range(gy0 // TILE, (gy1 - 1) // TILE + 1):
            for tx in range(gx0 // TILE, (gx1 - 1) // TILE + 1):
                c = np.zeros((3, TILE, TILE), np.uint8)
                k = np.zeros((TILE, TILE), np.uint8)
                xa, ya = max(tx * TILE, gx0), max(ty * TILE, gy0)
                xb, yb = min((tx + 1) * TILE, gx1), min((ty + 1) * TILE, gy1)
                c[:, ya - ty * TILE : yb - ty * TILE, xa - tx * TILE : xb - tx * TILE] = rgb4[
                    :, ya - gy0 : yb - gy0, xa - gx0 : xb - gx0
                ]
                k[ya - ty * TILE : yb - ty * TILE, xa - tx * TILE : xb - tx * TILE] = al4[
                    ya - gy0 : yb - gy0, xa - gx0 : xb - gx0
                ]
                cur[(tx, ty)] = (c, k)
        for z in (4, 3, 2, 1, 0):
            feathered = {}
            if feather > 0:
                kx0, ky0 = min(x for x, _ in cur), min(y for _, y in cur)
                kx1, ky1 = max(x for x, _ in cur), max(y for _, y in cur)
                mos = np.zeros(((ky1 - ky0 + 1) * TILE, (kx1 - kx0 + 1) * TILE), np.uint8)
                for (x, y), (_, k) in cur.items():
                    mos[
                        (y - ky0) * TILE : (y - ky0 + 1) * TILE,
                        (x - kx0) * TILE : (x - kx0 + 1) * TILE,
                    ] = k
                mos = feather_alpha(mos, feather, outside_invalid=True)
                for x, y in cur:
                    feathered[(x, y)] = mos[
                        (y - ky0) * TILE : (y - ky0 + 1) * TILE,
                        (x - kx0) * TILE : (x - kx0 + 1) * TILE,
                    ]
            for (x, y), (c, k) in sorted(cur.items()):
                emit(z, x, y, c, feathered.get((x, y), k))
            if z == 0:
                break
            nxt_keys = sorted({(x // 2, y // 2) for x, y in cur})
            nxt = {}
            for px_, py_ in nxt_keys:
                cc = np.zeros((3, 2 * TILE, 2 * TILE), np.uint8)
                kk = np.zeros((2 * TILE, 2 * TILE), np.uint8)
                for dj in (0, 1):
                    for di in (0, 1):
                        t = cur.get((2 * px_ + di, 2 * py_ + dj))
                        if t is not None:
                            cc[:, dj * TILE : (dj + 1) * TILE, di * TILE : (di + 1) * TILE] = t[0]
                            kk[dj * TILE : (dj + 1) * TILE, di * TILE : (di + 1) * TILE] = t[1]
                nxt[(px_, py_)] = down2(cc, kk)
            cur = nxt

    if stage not in ("all", "manifest"):
        print(
            json.dumps({"stage": stage, "part": a.part, "seconds": round(time.time() - t0)}),
            flush=True,
        )
        return
    if stage == "manifest":
        stats_from_disk(st, tiles_root)

    # --- manifest, stats
    levels = []
    for z in range(ZMAX + 1):
        levels.append({
            "z": z, "m_per_px": 0.5 * 2 ** (ZREF - z), "dlat": g.dlat[z], "dlon": g.dlon[z],
            "rows": rows_of(st.tiles[z]),
        })  # fmt: skip
    manifest = {
        "format": 1, "rover": rover, "base": f"v{ver}/{rover}", "built": a.built,
        "tile_px": TILE, "ext": "webp", "lat_ref": g.lat_ref,
        "origin": {"lon": g.olon, "lat": g.olat},
        "coverage": {"min_lon": round(cov[0], 6), "max_lon": round(cov[1], 6),
                     "min_lat": round(cov[2], 6), "max_lat": round(cov[3], 6)},
        "levels": levels, "credit": CREDIT[rover],
    }  # fmt: skip
    text = json.dumps(manifest, separators=(",", ":"), ensure_ascii=False) + "\n"
    if a.no_current:
        mdir = f"/out/tiles/v{ver}/.manifests"
        os.makedirs(mdir, exist_ok=True)
        Path(f"{mdir}/{rover}.json").write_text(text, encoding="utf-8")
    else:
        Path(f"/out/tiles/{rover}.json").write_text(text, encoding="utf-8")
    stats = {
        "rover": rover, "quality": a.quality, "feather_px": feather, "seconds": round(time.time() - t0),
        "levels": {
            z: {"tiles": len(st.tiles[z]), "bytes": st.bytes[z],
                "bytes_per_tile_px": st.bytes[z] / max(1, len(st.tiles[z]) * TILE * TILE),
                "bytes_per_opaque_px": st.bytes[z] / max(1, st.opaque_px[z]),
                "opaque_mpx": st.opaque_px[z] / 1e6}
            for z in range(ZMAX + 1)
        },
        "total_bytes": sum(st.bytes.values()), "total_files": sum(len(t) for t in st.tiles.values()),
    }  # fmt: skip
    Path(f"/work/{rover}-stats-v{ver}.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps({k: stats[k] for k in ("total_bytes", "total_files", "seconds")}), flush=True)


# ----------------------------------------------------------------------------- sums / verify
def do_sums(a) -> None:
    root = Path(f"/out/tiles/v{a.version}")
    lines = []
    for p in sorted(root.rglob("*.webp")):
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{h}  {p.relative_to(root).as_posix()}")
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"SHA256SUMS: {len(lines)} files")


VERSION = 1  # set from --version; a version built with --no-current keeps its descriptions in v<N>/.manifests/


def manifest_of(rover: str) -> dict:
    saved = Path(f"/out/tiles/v{VERSION}/.manifests/{rover}.json")
    path = saved if saved.is_file() else Path(f"/out/tiles/{rover}.json")
    return json.loads(path.read_text(encoding="utf-8"))


def iter_tiles(m: dict):
    for lv in m["levels"]:
        for ys, ranges in lv["rows"].items():
            for x0, x1 in ranges:
                for x in range(x0, x1 + 1):
                    yield lv["z"], x, int(ys)


def do_verify(a) -> None:
    ok = True
    sums_path = Path(f"/out/tiles/v{a.version}/SHA256SUMS")
    sums = {}
    for line in sums_path.read_text().splitlines():
        h, p = line.split("  ", 1)
        sums[p] = h
    report = {}
    for rover in a.rovers:
        m = manifest_of(rover)
        errs = []
        if m["format"] != 1 or m["tile_px"] != 512 or m["ext"] != "webp" or m["rover"] != rover:
            errs.append("manifest header")
        if m["base"] != f"v{a.version}/{rover}":
            errs.append(f"base {m['base']}")
        zs = [lv["z"] for lv in m["levels"]]
        if zs != list(range(ZMAX + 1)):
            errs.append(f"levels {zs}")
        base = Path(f"/out/tiles/{m['base']}")
        listed = set()
        per_level: dict[int, dict] = {}
        for z, x, y in iter_tiles(m):
            p = base / str(z) / str(x) / f"{y}.webp"
            listed.add(p.as_posix())
            lv = per_level.setdefault(z, {"tiles": 0, "bytes": 0, "opaque_px": 0})
            if not p.exists():
                errs.append(f"missing {p}")
                continue
            ds = gdal.Open(str(p))
            if (ds.RasterXSize, ds.RasterYSize) != (512, 512) or ds.GetDriver().ShortName != "WEBP":
                errs.append(f"bad file {p}")
            _, al = read_webp(str(p))
            if al.max() == 0:
                errs.append(f"empty tile {p}")
            lv["tiles"] += 1
            lv["bytes"] += p.stat().st_size
            lv["opaque_px"] += int((al > 0).sum())
            rel = p.relative_to(Path(f"/out/tiles/v{a.version}")).as_posix()
            if sums.get(rel) != hashlib.sha256(p.read_bytes()).hexdigest():
                errs.append(f"sha mismatch {rel}")
        on_disk = {p.as_posix() for p in base.rglob("*.webp")}
        extra = on_disk - listed
        if extra:
            errs.append(f"{len(extra)} files on disk not in the description")
        # parents: every tile above z0 has a parent tile (informational)
        have = {(z, x, y) for z, x, y in iter_tiles(m)}
        orphans = sum(1 for z, x, y in have if z > 0 and (z - 1, x // 2, y // 2) not in have)
        report[rover] = {
            "errors": errs[:20], "n_errors": len(errs), "files": len(listed), "orphan_tiles": orphans,
            "bytes": sum(v["bytes"] for v in per_level.values()),
            "levels": {
                z: {**v, "bytes_per_tile_px": v["bytes"] / (v["tiles"] * 512 * 512),
                    "bytes_per_opaque_px": v["bytes"] / v["opaque_px"]}
                for z, v in sorted(per_level.items())
            },
        }  # fmt: skip
        ok &= not errs
    print(json.dumps(report, indent=1))
    sys.exit(0 if ok else 1)


# ----------------------------------------------------------------------------- AC-2
class TileCache:
    def __init__(self, rover: str):
        self.m = manifest_of(rover)
        self.g_base = Path(f"/out/tiles/{self.m['base']}")
        lv = self.m["levels"][7]
        self.have = set(
            (x, int(y)) for y, rs in lv["rows"].items() for a0, b0 in rs for x in range(a0, b0 + 1)
        )
        self.cache: dict = {}
        self.olon, self.olat = self.m["origin"]["lon"], self.m["origin"]["lat"]
        self.dlon, self.dlat = lv["dlon"], lv["dlat"]

    def alpha_at(self, lon: float, lat: float) -> int | None:
        """Alpha at the z7 pixel, or None when the tile does not exist."""
        px = (lon - self.olon) / self.dlon
        py = (self.olat - lat) / self.dlat
        tx, ty = int(px // TILE), int(py // TILE)
        if (tx, ty) not in self.have:
            return None
        key = (tx, ty)
        if key not in self.cache:
            if len(self.cache) > 300:
                self.cache.clear()
            self.cache[key] = read_webp(str(self.g_base / "7" / str(tx) / f"{ty}.webp"))[1]
        return int(self.cache[key][int(py - ty * TILE), int(px - tx * TILE)])


def do_ac2(a) -> None:
    res = {}
    for rover in a.rovers:
        pts = load_vertices(TRAVERSE[rover])
        m = manifest_of(rover)
        cov = m["coverage"]
        tc = TileCache(rover)
        rnd = random.Random(20261212)
        lat_ref = math.cos(math.radians(m["lat_ref"]))
        n = 2000
        stats = {
            "n": n,
            "outside_source_bbox": 0,
            "in_bbox": 0,
            "opaque": 0,
            "no_tile": 0,
            "alpha_lt_255": 0,
        }
        bad = []
        for _ in range(n):
            i = rnd.randrange(len(pts))
            r = CORRIDOR_M * math.sqrt(rnd.random())
            th = rnd.random() * 2 * math.pi
            lon = pts[i, 0] + r * math.cos(th) / M_PER_DEG / lat_ref
            lat = pts[i, 1] + r * math.sin(th) / M_PER_DEG
            if not (
                cov["min_lon"] <= lon <= cov["max_lon"] and cov["min_lat"] <= lat <= cov["max_lat"]
            ):
                stats["outside_source_bbox"] += 1
                bad.append([round(lon, 6), round(lat, 6), round(r), "outside source bbox"])
                continue
            stats["in_bbox"] += 1
            al = tc.alpha_at(lon, lat)
            if al is None:
                stats["no_tile"] += 1
                bad.append([round(lon, 6), round(lat, 6), round(r), "no z7 tile"])
            elif al < 255:
                stats["alpha_lt_255"] += 1
                bad.append([round(lon, 6), round(lat, 6), round(r), f"alpha {al}"])
            else:
                stats["opaque"] += 1
        # vertex-level scan: stretches of the traverse whose own pixel is not covered
        step = max(1, len(pts) // 20000)
        gaps, cur = [], None
        for i in range(0, len(pts), step):
            al = tc.alpha_at(pts[i, 0], pts[i, 1])
            miss = al != 255
            if miss and cur is None:
                cur = [i, i]
            elif miss:
                cur[1] = i
            elif cur is not None:
                gaps.append(cur)
                cur = None
        if cur:
            gaps.append(cur)
        stretches = []
        for s, e in gaps:
            seg = pts[s : e + 1]
            length = float(
                np.sum(
                    np.hypot(
                        np.diff(seg[:, 0]) * M_PER_DEG * lat_ref, np.diff(seg[:, 1]) * M_PER_DEG
                    )
                )
            )
            stretches.append({"vertex_from": s, "vertex_to": e, "lon": [round(float(seg[:, 0].min()), 5), round(float(seg[:, 0].max()), 5)],
                              "lat": [round(float(seg[:, 1].min()), 5), round(float(seg[:, 1].max()), 5)], "length_m": round(length)})  # fmt: skip
        res[rover] = {"points": stats, "failed_examples": bad[:15], "uncovered_vertex_stretches": stretches,
                      "vertices": len(pts), "vertex_step": step}  # fmt: skip
    print(json.dumps(res, indent=1))


# ----------------------------------------------------------------------------- AC-3 crops
def paint(img: np.ndarray, x: np.ndarray, y: np.ndarray, color, size=1):
    h, w = img.shape[:2]
    for dx in range(-size + 1, size):
        for dy in range(-size + 1, size):
            xi = np.clip(np.rint(x).astype(int) + dx, 0, w - 1)
            yi = np.clip(np.rint(y).astype(int) + dy, 0, h - 1)
            img[yi, xi] = color


def save_png(path: str, img: np.ndarray, scale: int = 2) -> None:
    if scale > 1:
        img = np.repeat(np.repeat(img, scale, axis=0), scale, axis=1)
    h, w = img.shape[:2]
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 3, gdal.GDT_Byte)
    for c in range(3):
        mem.GetRasterBand(c + 1).WriteArray(img[:, :, c])
    gdal.GetDriverByName("PNG").CreateCopy(path, mem)
    if os.path.exists(path + ".aux.xml"):
        os.remove(path + ".aux.xml")


def do_ac3(a) -> None:
    half = a.half_px
    out = {}
    for rover in a.rovers:
        pts = load_vertices(TRAVERSE[rover])
        wp = json.loads(Path(WAYPOINTS[rover]).read_text())["features"]
        wp = [f for f in wp if f["geometry"]["type"] == "Point"]
        dist = np.array([f["properties"].get("dist_total_m") or 0.0 for f in wp])
        idx = [0, len(wp) - 1] + [
            int(np.argmin(np.abs(dist - dist.max() * q))) for q in (0.25, 0.5, 0.75)
        ]
        idx = sorted(set(idx))
        tc = TileCache(rover)
        res = []
        stops = [(k, wp[i]["properties"]) for k, i in enumerate(idx)]
        for e, spec in enumerate(a.at):  # extra windows: "rover:lon:lat" (e.g. a seam)
            r_, lo_, la_ = spec.split(":")
            if r_ == rover:
                stops.append((100 + e, {"lon": float(lo_), "lat": float(la_), "sol": f"at{e}"}))
        for k, p in stops:
            lon, lat = p["lon"], p["lat"]
            cx, cy = tc.olon, tc.olat
            gx = (lon - cx) / tc.dlon
            gy = (cy - lat) / tc.dlat
            x0, y0 = int(round(gx)) - half, int(round(gy)) - half
            canvas = np.full((2 * half, 2 * half, 3), 40, np.uint8)
            n_found = 0
            for ty in range(y0 // TILE, (y0 + 2 * half - 1) // TILE + 1):
                for tx in range(x0 // TILE, (x0 + 2 * half - 1) // TILE + 1):
                    if (tx, ty) not in tc.have:
                        continue
                    rgb, al = read_webp(str(tc.g_base / "7" / str(tx) / f"{ty}.webp"))
                    xa, ya = max(tx * TILE, x0), max(ty * TILE, y0)
                    xb, yb = (
                        min((tx + 1) * TILE, x0 + 2 * half),
                        min((ty + 1) * TILE, y0 + 2 * half),
                    )
                    sub = rgb[:, ya - ty * TILE : yb - ty * TILE, xa - tx * TILE : xb - tx * TILE]
                    sa = al[ya - ty * TILE : yb - ty * TILE, xa - tx * TILE : xb - tx * TILE]
                    dst = canvas[ya - y0 : yb - y0, xa - x0 : xb - x0]
                    dst[sa > 0] = np.moveaxis(sub, 0, -1)[sa > 0]
                    n_found += 1
            name = f"{rover}_{k}_sol{p.get('sol')}"
            save_png(f"/check/{name}_plain.png", canvas, 2)
            ov = canvas.copy()
            vx = (pts[:, 0] - cx) / tc.dlon - x0
            vy = (cy - pts[:, 1]) / tc.dlat - y0
            sel = (vx > -5) & (vx < 2 * half + 5) & (vy > -5) & (vy < 2 * half + 5)
            ov = np.repeat(np.repeat(ov, 2, axis=0), 2, axis=1)
            ax, ay = vx * 2 + 1, vy * 2 + 1
            for i in np.nonzero(sel[:-1] | sel[1:])[0]:
                if math.hypot(ax[i + 1] - ax[i], ay[i + 1] - ay[i]) > 60:
                    continue  # jump between drives, not a segment
                t = np.linspace(0.0, 1.0, 40)
                paint(
                    ov,
                    ax[i] + (ax[i + 1] - ax[i]) * t,
                    ay[i] + (ay[i + 1] - ay[i]) * t,
                    (255, 40, 40),
                    2,
                )
            sx, sy = (gx - x0) * 2, (gy - y0) * 2
            for d in range(-14, 15):
                if abs(d) > 4:
                    paint(ov, np.array([sx + d]), np.array([sy]), (255, 255, 0))
                    paint(ov, np.array([sx]), np.array([sy + d]), (255, 255, 0))
            save_png(f"/check/{name}_route.png", ov, 1)
            res.append({"name": name, "sol": p.get("sol"), "lon": lon, "lat": lat, "dist_total_m": p.get("dist_total_m"),
                        "z7_tiles_in_window": n_found, "window_m": 2 * half * 0.5})  # fmt: skip
        out[rover] = res
    print(json.dumps(out, indent=1))


# ----------------------------------------------------------------------------- seam / info
def phase_shift(a1: np.ndarray, a2: np.ndarray) -> tuple[float, float, float]:
    """Sub-pixel shift (dx, dy) of a2 relative to a1 by phase correlation; returns also peak."""
    w = np.outer(np.hanning(a1.shape[0]), np.hanning(a1.shape[1]))
    f1 = np.fft.fft2((a1 - a1.mean()) * w)
    f2 = np.fft.fft2((a2 - a2.mean()) * w)
    cps = f1 * np.conj(f2)
    cps /= np.maximum(np.abs(cps), 1e-9)
    corr = np.fft.fftshift(np.real(np.fft.ifft2(cps)))
    iy, ix = np.unravel_index(np.argmax(corr), corr.shape)
    cy, cx = a1.shape[0] // 2, a1.shape[1] // 2
    return float(ix - cx), float(iy - cy), float(corr[iy, ix])


def do_seam(a) -> None:
    pts = load_vertices(TRAVERSE["perseverance"])
    g = Grid(pts)
    msr, trn = source_paths("perseverance")[0], "/src/jezero_trn_soc006.tif"
    dm, dt = gdal.Open(msr), gdal.Open(trn)
    bm, bt = dataset_bounds(dm), dataset_bounds(dt)
    lo, hi = max(bm[0], bt[0]), min(bm[1], bt[1])
    lat0, lat1 = max(bm[2], bt[2]), min(bm[3], bt[3])
    res = {"msr_bounds": bm, "trn_bounds": bt, "overlap_lon": [lo, hi], "overlap_lat": [lat0, lat1],
           "msr_gt": dm.GetGeoTransform(), "trn_gt": dt.GetGeoTransform(),
           "msr_nodata": dm.GetRasterBand(1).GetNoDataValue(), "trn_nodata": dt.GetRasterBand(1).GetNoDataValue(),
           "msr_size": [dm.RasterXSize, dm.RasterYSize], "patches": []}  # fmt: skip
    if hi > lo:
        # patches 300 m x 300 m (0.5 m/px, 600 px) along the overlap, centred on traverse vertices
        inside = pts[
            (pts[:, 0] > lo + 0.002)
            & (pts[:, 0] < hi - 0.002)
            & (pts[:, 1] > lat0)
            & (pts[:, 1] < lat1)
        ]
        rnd = random.Random(7)
        cand = (
            [inside[i] for i in sorted(rnd.sample(range(len(inside)), min(a.patches, len(inside))))]
            if len(inside)
            else []
        )
        for lon, lat in cand:
            gx = int(round((lon - g.olon) / g.dlon[7])) - 300
            gy = int(round((g.olat - lat) / g.dlat[7])) - 300
            r1, a1 = warp_window(dm, g, 7, gx, gy, 600, 600, "NONE")
            r2, a2 = warp_window(dt, g, 7, gx, gy, 600, 600, "NONE")
            ok = (a1 > 0) & (a2 > 0)
            frac = float(ok.mean())
            entry = {
                "lon": round(float(lon), 5),
                "lat": round(float(lat), 5),
                "both_valid_frac": round(frac, 3),
            }
            if frac > 0.5:
                g1 = r1[0].astype(np.float32)
                g2 = r2[0].astype(np.float32)
                dx, dy, peak = phase_shift(g1, g2)
                entry.update({"shift_px_z7_dx": dx, "shift_px_z7_dy": dy, "shift_m": round(math.hypot(dx, dy) * 0.5, 2),
                              "peak": round(peak, 3), "mean_msr": float(g1[ok].mean()), "mean_trn": float(g2[ok].mean())})  # fmt: skip
            res["patches"].append(entry)
    # which source covers the traverse: sample every 20th vertex in both mosaics
    gm, gt_ = dm.GetGeoTransform(), dt.GetGeoTransform()

    def valid(ds, gtr, lon, lat) -> bool:
        x, y = int((lon * M_PER_DEG - gtr[0]) / gtr[1]), int((lat * M_PER_DEG - gtr[3]) / gtr[5])
        if not (0 <= x < ds.RasterXSize and 0 <= y < ds.RasterYSize):
            return False
        return int(ds.GetRasterBand(1).ReadAsArray(x, y, 1, 1)[0, 0]) != 0

    cls: list[str] = []
    for lon, lat in pts[::20]:
        t, m = valid(dt, gt_, lon, lat), valid(dm, gm, lon, lat)
        cls.append("both" if t and m else "trn" if t else "msr" if m else "none")
    runs, start = [], 0
    for i in range(1, len(cls) + 1):
        if i == len(cls) or cls[i] != cls[start]:
            runs.append({"cover": cls[start], "vertex_from": start * 20, "vertex_to": min(i * 20, len(pts)) - 1,
                         "lon": [round(float(pts[start * 20 : i * 20, 0].min()), 5), round(float(pts[start * 20 : i * 20, 0].max()), 5)]})  # fmt: skip
            start = i
    res["traverse_cover_runs"] = runs
    res["traverse_cover_counts"] = {k: cls.count(k) for k in ("trn", "msr", "both", "none")}
    print(json.dumps(res, indent=1))


def do_info(a) -> None:
    out = {}
    for p in a.paths:
        ds = gdal.Open(p)
        b = ds.GetRasterBand(1)
        out[p] = {"size": [ds.RasterXSize, ds.RasterYSize], "bands": ds.RasterCount, "gt": ds.GetGeoTransform(),
                  "bounds_lonlat": dataset_bounds(ds), "nodata": b.GetNoDataValue(), "block": b.GetBlockSize(),
                  "overviews": b.GetOverviewCount(), "proj4": ds.GetSpatialRef().ExportToProj4() if ds.GetSpatialRef() else None,
                  "metadata": ds.GetMetadata()}  # fmt: skip
    print(json.dumps(out, indent=1, default=str))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    b = sub.add_parser("build")
    b.add_argument("--rover", required=True)
    b.add_argument("--version", type=int, required=True)
    b.add_argument("--quality", type=int, default=70)
    b.add_argument("--built", required=True)
    b.add_argument("--no-current", action="store_true")
    b.add_argument(
        "--feather-px",
        type=float,
        default=0.0,
        help="alpha ramp width at the edge of valid data (0 = v2 behaviour)",
    )
    b.add_argument(
        "--stage", default="all", choices=["all", "clean", "z57", "z8", "z04", "manifest"]
    )
    b.add_argument("--part", default="0/1", help="k/n: k-th block of n of the z5 chunks (z57, z8)")
    for name in ("verify", "ac2", "ac3", "sums"):
        s = sub.add_parser(name)
        s.add_argument("--rovers", nargs="+", default=["curiosity", "perseverance"])
        s.add_argument("--version", type=int, default=1)
        s.add_argument("--half-px", type=int, default=240)
        s.add_argument("--at", nargs="*", default=[])
    s = sub.add_parser("seam")
    s.add_argument("--patches", type=int, default=6)
    s = sub.add_parser("info")
    s.add_argument("paths", nargs="+")
    args = ap.parse_args()
    global VERSION
    VERSION = getattr(args, "version", 1)
    {"build": do_build, "verify": do_verify, "ac2": do_ac2, "ac3": do_ac3, "sums": do_sums,
     "seam": do_seam, "info": do_info}[args.mode](args)  # fmt: skip


if __name__ == "__main__":
    main()
