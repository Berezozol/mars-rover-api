# ruff: noqa: E501
"""Checks of the global basemap (stage 24): AC-6 seams, AC-7 CTX/THEMIS seam and hole fill, AC-12 Jezero shift.

GDAL runs in the pinned Docker image (read-only data, no network). Host usage:

    uv run --no-project python scripts/global_basemap_verify.py seams
    uv run --no-project python scripts/global_basemap_verify.py ctx96 MC13        # one quad (run 4 at a time)
    uv run --no-project python scripts/global_basemap_verify.py ac7               # needs ctx96 for all quads
    uv run --no-project python scripts/global_basemap_verify.py themis-sectors [--source coarse|ctx96] [--cell-deg 5] [--fade-deg 6] [--edge-strip-deg 1] [--no-apply]
                                      # stage 25 ADR-4: THEMIS tone per cell -> verify/themis_sectors.json and tone.json
    uv run --no-project python scripts/global_basemap_verify.py jezero
    uv run --no-project python scripts/global_basemap_verify.py tiles-profile     # host: decode final z=6 tiles
    uv run --no-project python scripts/global_basemap_verify.py tiles-ac          # host: AC-21/AC-22 on out4 and out
    uv run --no-project python scripts/global_basemap_verify.py tiles-edges       # host: tone step across hole edges
    uv run --no-project python scripts/global_basemap_verify.py tiles-seams       # host: AC-23, 24 seams, out4 vs out
    uv run --no-project python scripts/global_basemap_verify.py tiles-ramp LAT LON ...   # ramp width from out4 z=8

Results go to data/basemap/global/verify/ (git-ignored). The exception is themis-sectors without --no-apply:
it also rewrites data/basemap/global/tone.json (keeping the previous one as tone-v3.json). Band markers of
global_basemap_build.py depend on the hash of tone.json, so the next tile run cuts the bands again.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "basemap" / "global"
SRC = ROOT / "data" / "basemap" / "src"
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
MDEG = 3396190.0 * math.pi / 180.0
SRS_GEO = "+proj=longlat +R=3396190 +no_defs"
TILE_PX = 512


# ------------------------------------------------------------------ host side
def run_docker(mode_args: list[str]) -> int:
    (DATA / "verify").mkdir(exist_ok=True)
    cmd = ["docker", "run", "--rm", "--network", "none", "-e", "GDAL_CACHEMAX=1024"]
    if os.environ.get("BASEMAP_DOCKER_MEM"):  # e.g. "2g" when a build runs beside this check
        cmd += ["--memory", os.environ["BASEMAP_DOCKER_MEM"]]
    cmd += ["-v", f"{DATA}:/d:ro", "-v", f"{DATA / 'verify'}:/v", "-v", f"{SRC}:/src:ro"]
    cmd += ["-v", f"{ROOT / 'scripts'}:/job:ro", IMAGE, "python3", "/job/global_basemap_verify.py"]
    cmd += ["--in-container", *mode_args]
    return subprocess.run(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")).returncode


def host_tiles_profile() -> int:
    """Median of the final z=6 / z=5 tiles in 1-degree latitude bands around +-30 (host, PIL + numpy)."""
    import global_basemap_grid as grid
    import numpy as np
    from PIL import Image

    out: dict = {}
    for z in (6, 5):
        for sign in (1, -1):
            res = {}
            for lo in range(26, 34):  # band [lo, lo + 1) in |lat|
                res[lo] = []
            rows = sorted({grid.row_for_lat(z, sign * lat) for lat in np.arange(25.5, 34.5, 0.2)})
            for y in rows:
                top = grid.lat_top(z, y)
                x0, x1 = grid.cols_for_lon_range(z, y, 0.0, 360.0)
                for x in range(x0, x1 + 1):
                    p = DATA / "out" / "tiles" / str(z) / str(x) / f"{y}.webp"
                    if not p.exists():
                        continue
                    im = np.asarray(Image.open(p).convert("RGBA"))
                    v = im[:, :, 0]
                    ok = im[:, :, 3] > 0
                    lat = top - (np.arange(TILE_PX) + 0.5) * grid.dlat(z)
                    for lo in res:
                        sel = (np.abs(lat) >= lo) & (np.abs(lat) < lo + 1) & (np.sign(lat) == sign)
                        vv = v[sel][ok[sel]]
                        if vv.size:
                            res[lo].append(np.bincount(vv, minlength=256))
            out[f"z{z}_{'N' if sign > 0 else 'S'}"] = {
                str(lo): _hist_stats(sum(h)) if h else None for lo, h in res.items()
            }
    (DATA / "verify").mkdir(exist_ok=True)
    (DATA / "verify" / "tiles_profile.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(k, {b: (s["median"], s["p95"]) if s else None for b, s in v.items()})
    return 0


def crop_array(
    out_dir: str, z: int, lat_c: float, lon_c: float, w: int, h: int, alpha: bool = False
):  # noqa: ANN201
    """w x h px of the final tiles of data/basemap/global/<out_dir> at level z centred on (lat_c, lon_c), true geographic scale (0 = no data)."""
    import global_basemap_grid as grid
    import numpy as np
    from PIL import Image

    dl = grid.dlat(z)
    ref_lat = grid.lat_ref(z, grid.row_for_lat(z, lat_c))
    dlon_ref = dl / max(math.cos(math.radians(ref_lat)), math.cos(math.radians(80)))
    lon0 = lon_c - w / 2 * dlon_ref
    top = lat_c + h / 2 * dl
    img = np.zeros((h, w), np.uint8)
    lat_rows = np.zeros(h)
    for i in range(h):
        lat = top - (i + 0.5) * dl
        lat_rows[i] = lat
        y = grid.row_for_lat(z, lat)
        dly = grid.dlon(z, y)
        py = ((lon0 + (np.arange(w) + 0.5) * dlon_ref) / dly).astype(
            np.int64
        )  # pixel column in band y
        row_in = int((grid.lat_top(z, y) - lat) / dl)
        for x in np.unique(py // TILE_PX):
            p = DATA / out_dir / "tiles" / str(z) / str(int(x)) / f"{y}.webp"
            if not p.exists():
                continue
            t = np.asarray(Image.open(p).convert("RGBA"))[min(row_in, TILE_PX - 1)]
            sel = py // TILE_PX == x
            v = t[py[sel] % TILE_PX, 0]
            a = t[py[sel] % TILE_PX, 3]
            img[i, sel] = np.where(a > 0, v, 0)
    return img, lat_rows


def host_crop(argv: list[str]) -> int:
    """crop Z LAT LON W H OUT.webp [QUALITY]: crop_array of the tiles in $BASEMAP_OUT (default "out"), saved as an image."""
    from PIL import Image

    z, lat_c, lon_c, w, h = int(argv[0]), float(argv[1]), float(argv[2]), int(argv[3]), int(argv[4])
    img, _ = crop_array(os.environ.get("BASEMAP_OUT", "out"), z, lat_c, lon_c, w, h)
    Image.fromarray(img).save(argv[5], quality=int(argv[6]) if len(argv) > 6 else 78)
    print(argv[5], Path(argv[5]).stat().st_size)
    return 0


def host_ramp_profile(argv: list[str]) -> int:
    """ramp-profile OUT_DIR LAT LON: width (px) of the CTX weight ramp at hole edges in a --debug-ramp run at z = 8.

    The tiles hold 1 + 254 * weight in CTX pixels and 1 in holes. Per row and per column the distance from the
    last hole pixel (value 1) to the first full-weight pixel (255) is measured at every hole edge.
    """
    import numpy as np

    out_dir, lat, lon = argv[0], float(argv[1]), float(argv[2])
    img, _ = crop_array(out_dir, 8, lat, lon, 1400, 1400)
    # WebP is lossy: hole = value <= 9 (1 + noise), full weight = >= 246; the two classes are snapped
    img = np.where(img <= 9, np.where(img > 0, 1, 0), np.where(img >= 246, 255, img)).astype(
        np.uint8
    )
    widths: list[int] = []
    for arr in (img, img.T):
        for row in arr:
            for i in range(1, len(row) - 12):
                if row[i - 1] == 0 or row[i] == 0:
                    continue
                # rising edge: hole pixel (1) followed by a CTX pixel that is not a hole
                if row[i] == 1 and row[i + 1] > 1:
                    j = i + 1
                    while j < len(row) and row[j] < 255 and row[j] > 1:
                        j += 1
                    if j < len(row) and row[j] == 255:
                        widths.append(j - i)
    w = np.array(widths)
    res = {"edges": int(w.size)}
    if w.size:
        res.update(
            median=float(np.median(w)),
            p5=float(np.percentile(w, 5)),
            p95=float(np.percentile(w, 95)),
            min=int(w.min()),
            max=int(w.max()),
        )
    # width across the edge independent of the edge direction: ramp area / edge length (+1 for the hole pixel)
    hole = img == 1
    nb = np.zeros_like(hole)
    ok = img > 1
    nb[1:] |= ok[:-1]
    nb[:-1] |= ok[1:]
    nb[:, 1:] |= ok[:, :-1]
    nb[:, :-1] |= ok[:, 1:]
    edge_px = int((hole & nb).sum())
    ramp_px = int(((img > 1) & (img < 255)).sum())
    if edge_px:
        res["mean_width_px"] = round(1 + ramp_px / edge_px, 2)
    print(json.dumps(res))
    return 0


def host_seam_profile(argv: list[str]) -> int:
    """seam-profile OUT_DIR Z LAT_EDGE LON: medians (8 bit) of the final tiles in 1-degree bands of |lat| around +-30, 2.4 deg wide."""
    import numpy as np

    out_dir, z, edge, lon = argv[0], int(argv[1]), float(argv[2]), float(argv[3])
    sign = 1 if edge > 0 else -1
    res = {}
    for lo in range(26, 34):
        c_lat = sign * (lo + 0.5)
        img, lats = crop_array(out_dir, z, c_lat, lon, 1200, 100)
        v = img[img > 0]
        res[f"|lat| {lo}-{lo + 1}"] = int(np.median(v)) if v.size else None
    print(json.dumps(res))
    return 0


def _hist_stats(h) -> dict:  # noqa: ANN001
    import numpy as np

    h = np.asarray(h, dtype=np.int64).copy()
    h[0] = 0  # 0 = no data
    n = int(h.sum())
    c = np.cumsum(h)

    def q(p: float) -> int:
        return int(np.searchsorted(c, p * n, side="left"))

    return {
        "n": n,
        "median": q(0.5),
        "p5": q(0.05),
        "p95": q(0.95),
        "mean": float((h * np.arange(256)).sum() / max(n, 1)),
    }


# ---- stage 25, part 2.3: checks on the finished tiles (host: PIL + numpy, 4 processes)
def sample_tiles(out_dir: str, z: int, lats, lons):  # noqa: ANN001, ANN201
    """Values of the final tiles at points (lats[i], lons[i]); 0 = no tile or no data. Each tile is decoded once."""
    import global_basemap_grid as grid
    import numpy as np
    from PIL import Image

    lats, lons = np.asarray(lats, np.float64), np.asarray(lons, np.float64) % 360.0
    res = np.zeros(lats.shape, np.uint8)
    ys = ((90.0 - lats) // grid.band_height(z)).astype(np.int64)
    for y in np.unique(ys):
        i = np.nonzero(ys == y)[0]
        px = (lons[i] / grid.dlon(z, int(y))).astype(np.int64)
        row = np.clip(((grid.lat_top(z, int(y)) - lats[i]) / grid.dlat(z)).astype(np.int64), 0, 511)
        xs = px // TILE_PX
        for x in np.unique(xs):
            p = DATA / out_dir / "tiles" / str(z) / str(int(x)) / f"{int(y)}.webp"
            if not p.exists():
                continue
            t = np.asarray(Image.open(p).convert("RGBA"))
            s = xs == x
            r, c = row[s], px[s] % TILE_PX
            res[i[s]] = np.where(t[r, c, 3] > 0, t[r, c, 0], 0)
    return res


def _med(v):  # noqa: ANN001, ANN202
    import numpy as np

    v = v[v > 0]
    return int(_hist_stats(np.bincount(v, minlength=256))["median"]) if v.size else None


def _quad_grid(m: dict, shape):  # noqa: ANN001, ANN202
    import numpy as np

    oh, ow = shape
    lat = m["lat_n"] - (np.arange(oh) + 0.5) * (m["lat_n"] - m["lat_s"]) / oh
    lon = m["lon_w"] + (np.arange(ow) + 0.5) * (m["lon_e"] - m["lon_w"]) / ow
    return lat, lon


def _ac_quad(q: str) -> dict:
    """AC-21 / AC-22 of one quad on the z = 6 tiles (96 m, the ctx96 grid) of out4, v3 beside it."""
    import numpy as np

    m = json.loads((DATA / "meta" / f"{q}.json").read_text())
    ctx = np.load(DATA / "verify" / "ctx96" / f"{q}_ctx.npy", mmap_mode="r")
    th = np.load(DATA / "verify" / "ctx96" / f"{q}_th.npy", mmap_mode="r")
    oh, ow = ctx.shape
    lat, lon = _quad_grid(m, ctx.shape)
    north = m["lat_n"] > 0
    sign = 1 if north else -1
    nb = max(1, round(oh / (m["lat_n"] - m["lat_s"])))
    sl = slice(0, nb) if north else slice(oh - nb, oh)
    c_b, t_b = np.asarray(ctx[sl]), np.asarray(th[sl])
    seam = {"ctx_29_30": _med(c_b[(c_b > 0) & (t_b > 0)])}
    for name, lo in (("28_29", 28), ("29_30", 29), ("30_31", 30)):
        la = sign * (lo + (np.arange(nb) + 0.5) / nb)
        lo_s = lon[::2]
        pl, pn = np.repeat(la[::2], lo_s.size), np.tile(lo_s, la[::2].size)
        for ver, d in (("v4", "out4"), ("v3", "out")):
            seam[f"{ver}_{name}"] = _med(sample_tiles(d, 6, pl, pn))
    # holes: same masks as themis-sectors (ring = 8 px of 96 m around holes)
    R = 8
    mrg_r = round(0.5 * oh / (m["lat_n"] - m["lat_s"]))
    mrg_c = round(0.5 * ow / (m["lon_e"] - m["lon_w"]))
    r_lo, r_hi = (nb, oh - mrg_r) if north else (mrg_r, oh - nb)
    h_ring = np.zeros(256, np.int64)
    pl, pn, rl, rn = [], [], [], []
    hole_px = 0
    for r0 in range(r_lo, r_hi, 512):
        r1 = min(r0 + 512, r_hi)
        p0, p1 = max(r0 - R, 0), min(r1 + R, oh)
        c = np.asarray(ctx[p0:p1, mrg_c : ow - mrg_c])
        t = np.asarray(th[p0:p1, mrg_c : ow - mrg_c])
        hole = (c == 0) & (t > 0)
        if not hole.any():
            continue
        ring = (box_count(hole, R) > 0) & (c > 0) & (t > 0)
        sel = slice(r0 - p0, r1 - p0)
        hole, ring, c = hole[sel], ring[sel], c[sel]
        hole_px += int(hole.sum())
        h_ring += np.bincount(c[ring], minlength=256)
        for mask, a, b in ((hole, pl, pn), (ring, rl, rn)):
            rr, cc = np.nonzero(mask[::2, ::2])
            a.append(lat[r0 + rr * 2])
            b.append(lon[mrg_c + cc * 2])
    holes = {"hole_px": hole_px}
    if hole_px:
        holes["ctx_ring"] = int(_hist_stats(h_ring)["median"])
        for key, a, b in (("hole", pl, pn), ("ring", rl, rn)):
            a_, b_ = np.concatenate(a), np.concatenate(b)
            for ver, d in (("v4", "out4"), ("v3", "out")):
                holes[f"{ver}_{key}"] = _med(sample_tiles(d, 6, a_, b_))
    print(q, json.dumps({"seam": seam, "holes": holes}), flush=True)
    return {"q": q, "seam": seam, "holes": holes}


def host_tiles_ac() -> int:
    from multiprocessing import Pool

    quads = [f"MC{n:02d}" for n in range(8, 24)]
    with Pool(4) as p:
        res = p.map(_ac_quad, quads, chunksize=1)
    (DATA / "verify" / "tiles_ac_v4.json").write_text(json.dumps(res, indent=1))
    for ver in ("v4", "v3"):
        d21 = {r["q"]: abs(r["seam"]["ctx_29_30"] - r["seam"][f"{ver}_30_31"]) for r in res}
        d22 = {r["q"]: abs(r["holes"]["ctx_ring"] - r["holes"][f"{ver}_hole"]) for r in res}
        t21 = {r["q"]: abs(r["seam"][f"{ver}_29_30"] - r["seam"][f"{ver}_30_31"]) for r in res}
        t22 = {r["q"]: abs(r["holes"][f"{ver}_ring"] - r["holes"][f"{ver}_hole"]) for r in res}
        for name, d in (
            ("AC-21", d21),
            ("AC-22", d22),
            ("tiles-only seam", t21),
            ("tiles-only holes", t22),
        ):
            bad = {q: v for q, v in d.items() if v > 8}
            print(f"{ver} {name}: {16 - len(bad)}/16, over 8: {bad}")
    return 0


def _edge_quad(q: str) -> dict:
    """Local tone step at hole edges: mean of the z = 6 tiles 12..28 px (1.2..2.7 km) outside minus inside."""
    import numpy as np

    m = json.loads((DATA / "meta" / f"{q}.json").read_text())
    ctx = np.load(DATA / "verify" / "ctx96" / f"{q}_ctx.npy", mmap_mode="r")
    lat, lon = _quad_grid(m, ctx.shape)
    OFF = np.arange(12, 29, 2)
    pts = []  # (row, edge column, direction into the hole)
    north = m["lat_n"] > 0
    for r in range(8, ctx.shape[0], 64):
        if not (1.0 < abs(lat[r]) < 28.0):
            continue
        h = np.asarray(ctx[r]) == 0
        for i in np.nonzero(h[1:] != h[:-1])[0]:
            d = 1 if h[i + 1] else -1
            e = i if d == 1 else i + 1  # last CTX pixel
            if e - 29 < 0 or e + 29 >= h.size or e - 29 * d < 0 or e - 29 * d >= h.size:
                continue
            if h[e + d * OFF].all() and not h[e - d * OFF].any():
                pts.append((r, e, d))
    res = {"q": q, "north": north, "edges": len(pts)}
    if pts:
        a = np.array(pts)
        la = np.repeat(lat[a[:, 0]], OFF.size)
        for ver, out in (("v4", "out4"), ("v3", "out")):
            side = []
            for sign in (-1, 1):  # CTX side, hole side
                cols = a[:, 1][:, None] + sign * a[:, 2][:, None] * OFF[None, :]
                v = sample_tiles(out, 6, la, lon[cols].ravel()).reshape(len(pts), OFF.size)
                side.append(v.mean(axis=1))
            res[ver] = np.round(side[1] - side[0], 1).tolist()
    return res


def host_tiles_edges() -> int:
    """|step| across hole edges, out4 vs out: the local check behind "no visible rectangles"."""
    from multiprocessing import Pool

    import numpy as np

    with Pool(4) as p:
        res = p.map(_edge_quad, [f"MC{n:02d}" for n in range(8, 24)], chunksize=1)
    out = {}
    for r in [
        *res,
        {
            "q": "all",
            "v4": sum((x.get("v4", []) for x in res), []),
            "v3": sum((x.get("v3", []) for x in res), []),
        },
    ]:
        rec = {}
        for ver in ("v4", "v3"):
            v = np.abs(np.array(r.get(ver, [])))
            if v.size:
                rec[ver] = {"n": int(v.size), "median": round(float(np.median(v)), 1),
                            "gt16": round(float((v > 16).mean()), 3), "gt32": round(float((v > 32).mean()), 3)}  # fmt: skip
        out[r["q"]] = rec
        print(r["q"], json.dumps(rec))
    (DATA / "verify" / "tiles_edges_v4.json").write_text(json.dumps(out, indent=1))
    return 0


def _seam_pair(args) -> dict:  # noqa: ANN001
    """AC-23: one seam, 0.25 deg bands on both sides, z = 8 tiles of v3 and v4, CTX pixels only."""
    import numpy as np

    a, b, kind, meta = args
    step_lat = 24.0 / MDEG
    pts = {}
    for q, edge in (
        (a, "e" if kind == "east-west" else "s"),
        (b, "w" if kind == "east-west" else "n"),
    ):
        m = meta[q]
        ctx = np.load(DATA / "verify" / "ctx96" / f"{q}_ctx.npy", mmap_mode="r")
        oh, ow = ctx.shape
        dla, dlo = (m["lat_n"] - m["lat_s"]) / oh, (m["lon_e"] - m["lon_w"]) / ow
        if kind == "east-west":
            la = np.arange(m["lat_n"] - step_lat / 2, m["lat_s"], -step_lat * 4)
            x0 = m["lon_e"] - 0.25 if edge == "e" else m["lon_w"]
            lo = np.arange(x0 + step_lat / 2, x0 + 0.25, step_lat)
        else:
            y0 = m["lat_n"] if edge == "n" else m["lat_s"] + 0.25
            la = np.arange(y0 - step_lat / 2, y0 - 0.25, -step_lat)
            lo = np.arange(m["lon_w"] + step_lat / 2, m["lon_e"], step_lat * 4)
        pl, pn = np.repeat(la, lo.size), np.tile(lo, la.size)
        r = np.clip(((m["lat_n"] - pl) / dla).astype(np.int64), 0, oh - 1)
        c = np.clip(((pn - m["lon_w"]) / dlo).astype(np.int64), 0, ow - 1)
        # CTX only, 2 px (192 m, the z = 8 ramp) from holes, outside the 29..30 fade
        ok = np.abs(pl) < 29.0
        for dr in (-2, 0, 2):
            for dc in (-2, 0, 2):
                ok &= np.asarray(ctx[np.clip(r + dr, 0, oh - 1), np.clip(c + dc, 0, ow - 1)]) > 0
        pts[q] = (pl[ok], pn[ok])
    rec = {"a": a, "b": b, "kind": kind}
    for ver, d in (("v4", "out4"), ("v3", "out")):
        st = {}
        for q in (a, b):
            v = sample_tiles(d, 8, *pts[q])
            st[q] = _hist_stats(np.bincount(v, minlength=256))
        rec[ver] = {
            "median_diff": abs(st[a]["median"] - st[b]["median"]),
            "p95_diff": abs(st[a]["p95"] - st[b]["p95"]),
            "n": [st[a]["n"], st[b]["n"]],
        }
    print(a, b, kind, rec["v3"]["median_diff"], rec["v3"]["p95_diff"], "->",
          rec["v4"]["median_diff"], rec["v4"]["p95_diff"], rec["v4"]["n"], flush=True)  # fmt: skip
    return rec


def host_tiles_seams() -> int:
    from multiprocessing import Pool

    meta = {p.stem: json.loads(p.read_text()) for p in sorted((DATA / "meta").glob("MC*.json"))}
    pairs = [
        (r["a"], r["b"], r["kind"], meta)
        for r in json.loads((DATA / "verify" / "seams.json").read_text())
    ]
    assert len(pairs) == 24
    with Pool(4) as p:
        res = p.map(_seam_pair, pairs, chunksize=1)
    (DATA / "verify" / "tiles_seams_v4_v3.json").write_text(json.dumps(res, indent=1))
    ok = [r for r in res if all(r["v4"][k] <= r["v3"][k] + 1 for k in ("median_diff", "p95_diff"))]
    print(f"AC-23: {len(ok)}/24 within v3 + 1")
    return 0


# ------------------------------------------------------------------ container side
def retry(fn, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN201
    for attempt in range(1, 4):
        try:
            return fn(*a, **k)
        except RuntimeError as e:
            if attempt == 3:
                raise
            print(f"read error, retry {attempt}: {str(e)[:150]}", file=sys.stderr, flush=True)
            time.sleep(2)


def load_meta() -> dict:
    return {
        q: json.loads(Path(f"/d/meta/{q}.json").read_text())
        for q in sorted(p.stem for p in Path("/d/meta").glob("MC*.json"))
    }


def q8_ds(gdal, q: str):  # noqa: ANN001, ANN201
    return gdal.Open(f"/d/q8/{q}.tif")


def hstats(h) -> dict:  # noqa: ANN001
    return _hist_stats(h)


def mode_seams(gdal) -> None:  # noqa: ANN001
    import numpy as np

    meta = load_meta()
    pairs = []
    for a, ma in meta.items():
        for b, mb in meta.items():
            if a == b:
                continue
            if (
                abs(ma["lat_n"] - mb["lat_n"]) < 1e-2
                and abs((ma["lon_e"] % 360) - (mb["lon_w"] % 360)) < 1e-3
            ):
                pairs.append((a, b, "east-west"))
            if abs(ma["lon_w"] - mb["lon_w"]) < 1e-3 and abs(ma["lat_s"] - mb["lat_n"]) < 1e-3:
                pairs.append((a, b, "north-south"))
    assert len(pairs) == 24, len(pairs)
    cache: dict = {}
    res = []
    for a, b, kind in sorted(pairs):
        side = {}
        raw = {}
        for q, edge in (
            (a, "e" if kind == "east-west" else "s"),
            (b, "w" if kind == "east-west" else "n"),
        ):
            m = meta[q]
            ds = cache.setdefault(q, q8_ds(gdal, q))
            w, h = ds.RasterXSize, ds.RasterYSize
            nb = round(0.25 / ((m["lon_e"] - m["lon_w"]) / w))
            nr = round(0.25 / ((m["lat_n"] - m["lat_s"]) / h))
            band = ds.GetRasterBand(1)
            if edge == "e":
                arr = retry(band.ReadAsArray, w - nb, 0, nb, h)
            elif edge == "w":
                arr = retry(band.ReadAsArray, 0, 0, nb, h)
            elif edge == "s":
                arr = retry(band.ReadAsArray, 0, h - nr, w, nr)
            else:
                arr = retry(band.ReadAsArray, 0, 0, w, nr)
            side[q] = {**hstats(np.bincount(arr.ravel(), minlength=256)), "px": int(arr.size)}
            raw[q] = arr
        sa, sb = side[a], side[b]
        # profile along the seam: chunk medians (2048 px along the seam, about 0.8 degrees), valid pixels only
        ax = 0 if kind == "east-west" else 1
        diffs = []
        for i0 in range(0, raw[a].shape[ax], 2048):
            ca = raw[a][i0 : i0 + 2048] if ax == 0 else raw[a][:, i0 : i0 + 2048]
            cb = raw[b][i0 : i0 + 2048] if ax == 0 else raw[b][:, i0 : i0 + 2048]
            ca, cb = ca[ca > 0], cb[cb > 0]
            if ca.size > 100000 and cb.size > 100000:
                diffs.append(float(np.median(ca)) - float(np.median(cb)))
        dd = np.array(diffs)
        prof = {"chunks": len(dd), "signed_median": float(np.median(dd)), "abs_median": float(np.median(np.abs(dd))),
                "abs_max": float(np.abs(dd).max()), "frac_abs_gt6": float((np.abs(dd) > 6).mean())}  # fmt: skip
        res.append({
            "a": a, "b": b, "kind": kind, "a_stats": sa, "b_stats": sb,
            "median_diff": abs(sa["median"] - sb["median"]), "p95_diff": abs(sa["p95"] - sb["p95"]),
            "profile": prof, "valid_frac_a": sa["n"] / sa["px"], "valid_frac_b": sb["n"] / sb["px"],
        })  # fmt: skip
        print(a, b, kind, res[-1]["median_diff"], res[-1]["p95_diff"], flush=True)
    Path("/v/seams.json").write_text(json.dumps(res, indent=1))


def themis_vrt(gdal):  # noqa: ANN001, ANN201
    files = sorted(Path("/d/themis").glob("t*.tif"))
    raw = gdal.BuildVRT("", [str(p) for p in files], srcNodata=0, VRTNodata=0)
    gt = raw.GetGeoTransform()
    lon_w = 180.0 + gt[0] / MDEG
    bounds = [
        lon_w,
        gt[3] / MDEG,
        lon_w + raw.RasterXSize * gt[1] / MDEG,
        (gt[3] + raw.RasterYSize * gt[5]) / MDEG,
    ]
    return gdal.Translate("", raw, format="VRT", outputSRS=SRS_GEO, outputBounds=bounds)


def warp_themis(gdal, vrt, bounds, w, h):  # noqa: ANN001, ANN201
    return retry(
        lambda: gdal.Warp("", vrt, format="MEM", outputBounds=bounds, width=w, height=h, resampleAlg="average",
                          outputType=gdal.GDT_Byte, srcNodata=0, dstNodata=0, multithread=False).ReadAsArray()
    )  # fmt: skip


def mode_ctx96(gdal, q: str) -> None:  # noqa: ANN001
    """24 m q8 -> 96 m (4x4 mean of valid pixels, 0 = all 16 no-data) and THEMIS on the same grid."""
    import numpy as np

    m = load_meta()[q]
    ds = q8_ds(gdal, q)
    w, h = ds.RasterXSize, ds.RasterYSize
    ow, oh = w // 4, h // 4
    dx, dy = (m["lon_e"] - m["lon_w"]) / w, (m["lat_n"] - m["lat_s"]) / h
    Path("/v/ctx96").mkdir(exist_ok=True)
    ctx = np.lib.format.open_memmap(
        f"/v/ctx96/{q}_ctx.npy", mode="w+", dtype=np.uint8, shape=(oh, ow)
    )
    th = np.lib.format.open_memmap(
        f"/v/ctx96/{q}_th.npy", mode="w+", dtype=np.uint8, shape=(oh, ow)
    )
    vrt = themis_vrt(gdal)
    band = ds.GetRasterBand(1)
    step = 128  # output rows per chunk
    t0 = time.time()
    for r0 in range(0, oh, step):
        n = min(step, oh - r0)
        a = retry(band.ReadAsArray, 0, r0 * 4, ow * 4, n * 4).reshape(n, 4, ow, 4)
        valid = a > 0
        cnt = valid.sum(axis=(1, 3), dtype=np.int32)
        s = np.add.reduce(
            np.add.reduce(a.astype(np.uint16), axis=3, dtype=np.uint32), axis=1, dtype=np.uint32
        )
        mean = np.where(cnt > 0, np.clip((s + cnt // 2) // np.maximum(cnt, 1), 1, 255), 0)
        ctx[r0 : r0 + n] = mean.astype(np.uint8)
        top = m["lat_n"] - r0 * 4 * dy
        th[r0 : r0 + n] = warp_themis(
            gdal, vrt, [m["lon_w"], top - n * 4 * dy, m["lon_w"] + ow * 4 * dx, top], ow, n
        )
    ctx.flush()
    th.flush()
    print(f"{q}: ctx96 {ow}x{oh} in {time.time() - t0:.0f} s", flush=True)


def box_count(mask, r: int):  # noqa: ANN001, ANN201
    """Number of True pixels in (2r+1)^2 windows (zero padded), via cumulative sums."""
    import numpy as np

    p = np.pad(mask.astype(np.int32), ((r + 1, r), (r + 1, r)))
    c = p.cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    n = 2 * r + 1
    return c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]


def mode_ac7(gdal) -> None:  # noqa: ANN001
    import numpy as np

    meta = load_meta()
    vrt = themis_vrt(gdal)
    out: dict = {"quads": {}, "pooled": {}}
    pool = {
        k: np.zeros(256, np.int64)
        for k in (
            "ctx_N",
            "th_N",
            "beyond_N",
            "ctx_S",
            "th_S",
            "beyond_S",
            "ctx_ring",
            "th_ring",
            "th_hole",
        )
    }
    R = 8  # ring half-width in 96 m px (about 0.8 km)
    for q, m in meta.items():
        ctx = np.load(f"/v/ctx96/{q}_ctx.npy", mmap_mode="r")
        th = np.load(f"/v/ctx96/{q}_th.npy", mmap_mode="r")
        oh, ow = ctx.shape
        north = m["lat_n"] > 0
        d = 1.0 / ((m["lat_n"] - m["lat_s"]) / (oh * 4) * 4)  # px per degree of latitude at 96 m
        nb = round(d)
        sl = slice(0, nb) if north else slice(oh - nb, oh)
        hemi = "N" if north else "S"
        c_b, t_b = np.asarray(ctx[sl]), np.asarray(th[sl])
        okb = (c_b > 0) & (t_b > 0)
        pool[f"ctx_{hemi}"] += np.bincount(c_b[okb], minlength=256)
        pool[f"th_{hemi}"] += np.bincount(t_b[okb], minlength=256)
        lon_w, lon_e = m["lon_w"], m["lon_e"]
        dlon = (lon_e - lon_w) / ow
        dlat = (m["lat_n"] - m["lat_s"]) / (oh * 4) * 4
        edge = 30.0 if north else -30.0
        bnds = [lon_w, edge, lon_e, edge + 1.0] if north else [lon_w, edge - 1.0, lon_e, edge]
        bey = warp_themis(gdal, vrt, bnds, ow, nb)
        pool[f"beyond_{hemi}"] += np.bincount(bey[bey > 0], minlength=256)
        rec = {"ctx_edge_band": hstats(np.bincount(c_b[okb], minlength=256)), "th_same_place": hstats(np.bincount(t_b[okb], minlength=256)),
               "th_beyond": hstats(np.bincount(bey[bey > 0], minlength=256))}  # fmt: skip
        # holes: rows more than 1 deg from the +-30 edge, margins of 0.5 deg from the quad edges
        mrg_r, mrg_c = round(0.5 / dlat), round(0.5 / dlon)
        r_lo, r_hi = (nb, oh - mrg_r) if north else (mrg_r, oh - nb)
        hole_px = ring_px = 0
        blocks = []
        h_ctx, h_th, h_th_hole = (
            np.zeros(256, np.int64),
            np.zeros(256, np.int64),
            np.zeros(256, np.int64),
        )
        step = 1024
        for r0 in range(r_lo, r_hi, step):
            r1 = min(r0 + step, r_hi)
            p0, p1 = max(r0 - R, 0), min(r1 + R, oh)
            c = np.asarray(ctx[p0:p1, mrg_c : ow - mrg_c])
            t = np.asarray(th[p0:p1, mrg_c : ow - mrg_c])
            hole = (c == 0) & (t > 0)
            if not hole.any():
                continue
            near = box_count(hole, R) > 0
            ring = near & (c > 0) & (t > 0)
            sel = slice(r0 - p0, r1 - p0)
            hole, ring, c, t = hole[sel], ring[sel], c[sel], t[sel]
            hole_px += int(hole.sum())
            ring_px += int(ring.sum())
            h_ctx += np.bincount(c[ring], minlength=256)
            h_th += np.bincount(t[ring], minlength=256)
            h_th_hole += np.bincount(t[hole], minlength=256)
            B = 256
            if hole.shape[0] < B:
                continue
            hh = (
                hole[: hole.shape[0] // B * B, : hole.shape[1] // B * B]
                .reshape(hole.shape[0] // B, B, -1, B)
                .sum(axis=(1, 3))
            )
            for iy, ix in zip(*np.nonzero(hh > 2000), strict=False):
                blocks.append(
                    [
                        int(hh[iy, ix]),
                        m["lat_n"] - (r0 + iy * B + B / 2) * dlat,
                        lon_w + (mrg_c + ix * B + B / 2) * dlon,
                    ]
                )
        blocks.sort(reverse=True)
        pool["ctx_ring"] += h_ctx
        pool["th_ring"] += h_th
        pool["th_hole"] += h_th_hole
        rec["holes"] = {"hole_px": hole_px, "ring_px": ring_px, "interior_px": int((r_hi - r_lo) * (ow - 2 * mrg_c)),
                        "ctx_ring": hstats(h_ctx), "th_ring": hstats(h_th), "th_hole": hstats(h_th_hole), "big_blocks_top5": blocks[:5]}  # fmt: skip
        out["quads"][q] = rec
        print(
            q,
            rec["ctx_edge_band"]["median"],
            rec["th_same_place"]["median"],
            rec["th_beyond"]["median"],
            hole_px,
            flush=True,
        )
    out["pooled"] = {k: hstats(v) for k, v in pool.items()}
    Path("/v/ac7.json").write_text(json.dumps(out, indent=1))


# ---- stage 25, ADR-4: THEMIS tone per cell of the CTX belt
SECTOR_GAIN = (0.25, 2.0)  # clamp of the contrast ratio


class Src:
    """CTX and THEMIS of one quad on one grid (v8 values, 0 = no data): from ctx96 .npy or from coarse/ overview."""

    def __init__(self, gdal, vrt, q: str, m: dict, source: str, tone: dict) -> None:  # noqa: ANN001
        import numpy as np

        self.q, self.m = q, m
        if source == "ctx96":
            self.ctx = np.load(f"/v/ctx96/{q}_ctx.npy", mmap_mode="r")
            self.th = np.load(f"/v/ctx96/{q}_th.npy", mmap_mode="r")
        else:
            z = np.load(f"/d/coarse/{q}.npz")
            a = z["a"].astype(np.float64)
            phys = m["offset"] + m["scale"] * a
            v = np.clip(np.rint(1 + 254 * (phys - tone["lo"]) / (tone["hi"] - tone["lo"])), 1, 255)
            if m["nodata"] is not None:
                v[a == m["nodata"]] = 0
            self.ctx = v.astype(np.uint8)
            oh, ow = self.ctx.shape
            self.th = warp_themis(
                gdal, vrt, [m["lon_w"], m["lat_s"], m["lon_e"], m["lat_n"]], ow, oh
            )
        self.oh, self.ow = self.ctx.shape
        self.dlon = (m["lon_e"] - m["lon_w"]) / self.ow
        self.dlat = (m["lat_n"] - m["lat_s"]) / self.oh

    def lat(self, r0: int, r1: int):  # noqa: ANN201
        import numpy as np

        return self.m["lat_n"] - (np.arange(r0, r1) + 0.5) * self.dlat

    def lon(self, c0: int, c1: int):  # noqa: ANN201
        import numpy as np

        return self.m["lon_w"] + (np.arange(c0, c1) + 0.5) * self.dlon


def _quantiles(hist, ps):  # noqa: ANN001, ANN202
    """Quantiles of histograms (rows, 256): bin index where the cdf first reaches p of the row total."""
    import numpy as np

    n = hist.sum(axis=1)
    c = np.cumsum(hist, axis=1)
    return [(c < p * n[:, None]).sum(axis=1).astype(np.float64) for p in ps], n


def sector_edges(cell: float, strip: float) -> list[float]:
    """Row edges north to south: +-30, a strip of `strip` degrees at each belt edge, cells of `cell` between."""
    inner = [
        v * cell
        for v in range(int(29 // cell) + 1, -int(29 // cell) - 2, -1)
        if abs(v * cell) < 30 - strip
    ]
    return [
        30.0,
        *([30.0 - strip] if strip else []),
        *inner,
        *([-30.0 + strip] if strip else []),
        -30.0,
    ]


def _smooth3(vals, wts, group):  # noqa: ANN001, ANN202
    """Weighted 3x3 mean over cells (wraps in longitude, clamps at the belt edge rows); NaN where all weights are 0.

    Rows of different `group` (edge strip vs interior cells) do not mix in latitude."""
    import numpy as np

    rows = vals.shape[0]
    num = np.zeros_like(vals)
    den = np.zeros_like(vals)
    vw = np.where(wts > 0, vals, 0.0) * wts
    for dr in (-1, 0, 1):
        src = np.arange(rows) + dr
        ok = (src >= 0) & (src < rows)
        src = np.clip(src, 0, rows - 1)
        ok &= group[src] == group
        for dc in (-1, 0, 1):
            num += np.roll(vw[src], -dc, axis=1) * ok[:, None]
            den += np.roll(wts[src], -dc, axis=1) * ok[:, None]
    return np.where(den > 0, num / np.maximum(den, 1e-12), np.nan)


def _fill(a):  # noqa: ANN001, ANN202
    """NaN cells: mean of the row, else of the whole grid."""
    import numpy as np

    out = a.copy()
    gm = np.nanmean(a) if np.isfinite(a).any() else np.nan
    for r in range(a.shape[0]):
        bad = ~np.isfinite(out[r])
        if bad.any():
            rm = np.nanmean(a[r]) if np.isfinite(a[r]).any() else gm
            out[r, bad] = rm
    return out


def fit_sectors(hc, ht, cols: int, group, exp_px) -> dict:  # noqa: ANN001
    """Gain/offset grids from per-cell joint histograms (CTX, THEMIS on the same pixels)."""
    import numpy as np

    rows = len(group)
    (c25, c50, c75), n = _quantiles(hc, (0.25, 0.5, 0.75))
    (t25, t50, t75), _ = _quantiles(ht, (0.25, 0.5, 0.75))
    shape = (rows, cols)
    w = np.where(n.reshape(shape) >= 0.02 * exp_px[:, None], n.reshape(shape), 0).astype(np.float64)
    mc, mt = c50.reshape(shape), t50.reshape(shape)
    ic, it = (c75 - c25).reshape(shape), (t75 - t25).reshape(shape)
    smc, smt = _fill(_smooth3(mc, w, group)), _fill(_smooth3(mt, w, group))
    sic, sit = _fill(_smooth3(ic, w, group)), _fill(_smooth3(it, w, group))
    gain = np.clip(sic / np.maximum(sit, 1.0), *SECTOR_GAIN)
    offs = smc - gain * smt
    return {
        "gain": np.round(gain, 4), "offset": np.round(offs, 3),
        "stats": {"n": n.reshape(shape), "ctx_median": mc, "themis_median": mt, "ctx_iqr": ic, "themis_iqr": it},
    }  # fmt: skip


def mode_themis_sectors(gdal, argv: list[str]) -> None:  # noqa: ANN001
    import numpy as np

    sys.path.insert(0, "/job")
    import global_basemap_build as gb

    opts = {"source": "coarse", "cell-deg": "5", "fade-deg": "6", "edge-strip-deg": "1"}
    for i in range(0, len(argv), 2):
        opts[argv[i].lstrip("-")] = argv[i + 1]
    source, cell, fade = opts["source"], float(opts["cell-deg"]), float(opts["fade-deg"])
    strip = float(opts["edge-strip-deg"])
    edges = sector_edges(cell, strip)
    rows, cols = len(edges) - 1, round(360.0 / cell)
    group = np.array([0 if strip and r in (0, rows - 1) else 1 for r in range(rows)])
    row_h = np.array([edges[r] - edges[r + 1] for r in range(rows)])
    tone = json.loads(Path("/d/tone.json").read_text())
    meta = load_meta()
    vrt = themis_vrt(gdal)
    srcs = (
        {q: Src(gdal, vrt, q, m, source, tone) for q, m in meta.items()}
        if source == "coarse"
        else {}
    )

    def get(q: str) -> Src:
        return srcs.get(q) or Src(gdal, vrt, q, meta[q], source, tone)

    # pass 1: joint histograms per cell
    hc = np.zeros((rows * cols, 256), np.int64)
    ht = np.zeros((rows * cols, 256), np.int64)
    exp_px = np.zeros(rows)
    step = 512
    for q in meta:
        s = get(q)
        exp_px = (row_h / s.dlat) * (cell / s.dlon)
        ccell = (np.floor((s.lon(0, s.ow) % 360.0) / cell).astype(np.int64)) % cols
        for r0 in range(0, s.oh, step):
            r1 = min(r0 + step, s.oh)
            rcell = np.clip(
                np.searchsorted(-np.array(edges), -s.lat(r0, r1), side="right") - 1, 0, rows - 1
            )
            c, t = np.asarray(s.ctx[r0:r1]), np.asarray(s.th[r0:r1])
            ok = (c > 0) & (t > 0)
            idx = (rcell[:, None] * cols + ccell[None, :])[ok]
            hc += np.bincount(idx * 256 + c[ok], minlength=rows * cols * 256).reshape(-1, 256)
            ht += np.bincount(idx * 256 + t[ok], minlength=rows * cols * 256).reshape(-1, 256)
        print(f"{q}: histograms done ({source})", flush=True)
    fit = fit_sectors(hc, ht, cols, group, exp_px)
    sec = {
        "cell_deg": cell, "fade_deg": fade, "edge_strip_deg": strip, "rows": rows, "cols": cols, "source": source,
        "row_edges": edges, "row_order": "north to south between row_edges; columns from 0 E eastwards",
        "gain": fit["gain"].tolist(), "offset": fit["offset"].tolist(),
    }  # fmt: skip

    def adj(th, lat, lon):  # noqa: ANN001, ANN202
        g, b = gb.sector_fields(sec, lat, lon)
        out = np.clip(np.rint(g * th.astype(np.float32) + b), 1, 255)
        return np.where(th > 0, out, 0).astype(np.uint8)

    # pass 2: AC-21 (seam +-30) and AC-22 (hole rings) per quad, before and after
    res: dict = {}
    R = 8 if source == "ctx96" else 1
    for q, m in meta.items():
        s = get(q)
        north = m["lat_n"] > 0
        nb = max(1, round(1.0 / s.dlat))
        sl = slice(0, nb) if north else slice(s.oh - nb, s.oh)
        c_b, t_b = np.asarray(s.ctx[sl]), np.asarray(s.th[sl])
        okb = (c_b > 0) & (t_b > 0)
        edge = 30.0 if north else -30.0
        bnds = (
            [m["lon_w"], edge, m["lon_e"], edge + 1.0]
            if north
            else [m["lon_w"], edge - 1.0, m["lon_e"], edge]
        )
        bey = warp_themis(gdal, vrt, bnds, s.ow, nb)
        lat_b = (
            (edge + 1.0 - (np.arange(nb) + 0.5) / nb)
            if north
            else (edge - (np.arange(nb) + 0.5) / nb)
        )
        bey_adj = adj(bey, lat_b, s.lon(0, s.ow))
        hc_edge = np.bincount(c_b[okb], minlength=256)
        seam = {
            "ctx_29_30": hstats(hc_edge)["median"],
            "themis_30_31_before": hstats(np.bincount(bey[bey > 0], minlength=256))["median"],
            "themis_30_31_after": hstats(np.bincount(bey_adj[bey_adj > 0], minlength=256))[
                "median"
            ],
        }
        mrg_r, mrg_c = round(0.5 / s.dlat), round(0.5 / s.dlon)
        r_lo, r_hi = (nb, s.oh - mrg_r) if north else (mrg_r, s.oh - nb)
        h_ctx = np.zeros(256, np.int64)
        h_hole0 = np.zeros(256, np.int64)
        h_hole1 = np.zeros(256, np.int64)
        hole_px = 0
        lon_c = s.lon(mrg_c, s.ow - mrg_c)
        for r0 in range(r_lo, r_hi, step):
            r1 = min(r0 + step, r_hi)
            p0, p1 = max(r0 - R, 0), min(r1 + R, s.oh)
            c = np.asarray(s.ctx[p0:p1, mrg_c : s.ow - mrg_c])
            t = np.asarray(s.th[p0:p1, mrg_c : s.ow - mrg_c])
            hole = (c == 0) & (t > 0)
            if not hole.any():
                continue
            ring = (box_count(hole, R) > 0) & (c > 0) & (t > 0)
            sel = slice(r0 - p0, r1 - p0)
            hole, ring, c, t = hole[sel], ring[sel], c[sel], t[sel]
            hole_px += int(hole.sum())
            h_ctx += np.bincount(c[ring], minlength=256)
            h_hole0 += np.bincount(t[hole], minlength=256)
            ta = adj(t, s.lat(r0, r1), lon_c)
            h_hole1 += np.bincount(ta[hole], minlength=256)
        holes = {
            "hole_px": hole_px, "ctx_ring": hstats(h_ctx)["median"],
            "themis_hole_before": hstats(h_hole0)["median"], "themis_hole_after": hstats(h_hole1)["median"],
        }  # fmt: skip
        res[q] = {"seam": seam, "holes": holes}
        print(q, json.dumps(res[q]), flush=True)
    out = {"source": source, "sectors": sec, "eval": res}
    out["stats"] = {k: np.round(v, 2).tolist() for k, v in fit["stats"].items()}
    Path("/v/themis_sectors.json").write_text(json.dumps(out))
    ok21 = sum(
        abs(r["seam"]["ctx_29_30"] - r["seam"]["themis_30_31_after"]) <= 8 for r in res.values()
    )
    ok22 = sum(
        abs(r["holes"]["ctx_ring"] - r["holes"]["themis_hole_after"]) <= 8
        for r in res.values()
        if r["holes"]["hole_px"]
    )
    b21 = sum(
        abs(r["seam"]["ctx_29_30"] - r["seam"]["themis_30_31_before"]) <= 8 for r in res.values()
    )
    b22 = sum(
        abs(r["holes"]["ctx_ring"] - r["holes"]["themis_hole_before"]) <= 8
        for r in res.values()
        if r["holes"]["hole_px"]
    )
    print(
        f"AC-21 seam |d|<=8: before {b21}/16, after {ok21}/16; AC-22 holes: before {b22}, after {ok22} of {len(res)}"
    )


def host_apply_sectors() -> int:
    """verify/themis_sectors.json -> tone.json themis_sectors; tone.json of v3 is kept as tone-v3.json first."""
    import shutil

    src = DATA / "verify" / "themis_sectors.json"
    tone_p, v3_p = DATA / "tone.json", DATA / "tone-v3.json"
    tone = json.loads(tone_p.read_text())
    if not v3_p.exists():
        if "themis_sectors" in tone:
            raise SystemExit(
                "tone-v3.json is missing but tone.json already has themis_sectors: check by hand"
            )
        shutil.copy2(tone_p, v3_p)
    tone["themis_sectors"] = json.loads(src.read_text())["sectors"]
    tone_p.write_text(json.dumps(tone, indent=1) + "\n")
    print(f"tone.json: themis_sectors written ({v3_p.name} kept)")
    print(
        "WARNING: band markers depend on the tone.json hash, the next tile run cuts the bands again"
    )
    return 0


# ---- AC-12
def hp(a, k: int):  # noqa: ANN001, ANN201
    import numpy as np

    pa = np.pad(a, ((k, k), (k, k)), mode="reflect")
    c = np.zeros((pa.shape[0] + 1, pa.shape[1] + 1))
    c[1:, 1:] = np.cumsum(np.cumsum(pa, 0), 1)
    n = 2 * k + 1
    return a - (c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / (n * n)


def xcorr_shift(ref, mov, maxs: int):  # noqa: ANN001, ANN201
    """Same function as scripts/basemap_pilot_job.py: mov(y, x) ~ ref(y + dy, x + dx), parabola sub-pixel, peak NCC."""
    import numpy as np

    ref = ref - ref.mean()
    mov = mov - mov.mean()
    n = ref.shape[0]
    win = np.outer(np.hanning(n), np.hanning(n))
    F = np.fft.fft2(ref * win) * np.conj(np.fft.fft2(mov * win))
    cc = np.fft.fftshift(np.fft.ifft2(F).real)
    norm = math.sqrt(((ref * win) ** 2).sum() * ((mov * win) ** 2).sum())
    c = n // 2
    sub = cc[c - maxs : c + maxs + 1, c - maxs : c + maxs + 1]
    iy, ix = np.unravel_index(np.argmax(sub), sub.shape)
    peak = float(sub[iy, ix] / norm)
    y, x = iy + c - maxs, ix + c - maxs

    def par(m1, m0, p1):  # noqa: ANN001, ANN202
        dd = m1 - 2 * m0 + p1
        return 0.0 if dd == 0 else 0.5 * (m1 - p1) / dd

    return (
        float(y - c + par(cc[y - 1, x], cc[y, x], cc[y + 1, x])),
        float(x - c + par(cc[y, x - 1], cc[y, x], cc[y, x + 1])),
        peak,
    )


def mode_jezero(gdal) -> None:  # noqa: ANN001
    import numpy as np

    m = load_meta()["MC13"]
    ds = q8_ds(gdal, "MC13")
    w, h = ds.RasterXSize, ds.RasterYSize
    dx, dy = (m["lon_e"] - m["lon_w"]) / w, (m["lat_n"] - m["lat_s"]) / h
    sources = {
        "TRN soc006": "/src/jezero_trn_soc006.tif",
        "MSR soc003": "/src/msr/MSR_TRN_HiRISE_soc_003_USGS_release_aug2024/mosaics/MSR_hirise_soc_003_Orthomosaic_0.25m_Eqc_latTs0_lon0_First_NoBlend.tif",
    }
    out = {}
    S = 96
    for name, path in sources.items():
        hi = gdal.Open(path)
        gt = hi.GetGeoTransform()
        x0, y0 = gt[0], gt[3]
        x1, y1 = x0 + hi.RasterXSize * gt[1], y0 + hi.RasterYSize * gt[5]
        west, east = x0 / MDEG, x1 / MDEG
        north, south = y0 / MDEG, y1 / MDEG
        c0, c1 = int((west - m["lon_w"]) / dx) - 8, int((east - m["lon_w"]) / dx) + 8
        r0, r1 = int((m["lat_n"] - north) / dy) - 8, int((m["lat_n"] - south) / dy) + 8
        cw, rh = c1 - c0, r1 - r0
        ctx = retry(ds.GetRasterBand(1).ReadAsArray, c0, r0, cw, rh).astype(np.float64)
        bnd = [
            m["lon_w"] + c0 * dx,
            m["lat_n"] - r1 * dy,
            m["lon_w"] + c1 * dx,
            m["lat_n"] - r0 * dy,
        ]
        g = gdal.Warp("", hi, format="MEM", dstSRS=SRS_GEO, outputBounds=bnd, width=cw, height=rh, resampleAlg="average",
                      outputType=gdal.GDT_Float32, srcNodata=0, dstNodata=-1)  # fmt: skip
        himg = g.GetRasterBand(1).ReadAsArray().astype(np.float64)
        cover = himg > 0
        valid = cover & (ctx > 0)
        ctx = np.where(valid, ctx, np.nan)
        himg = np.where(valid, himg, np.nan)
        # candidate windows S x S, stride S/2, fully covered; the most textured, >= 150 px apart
        gr = np.hypot(*np.gradient(np.nan_to_num(himg)))
        cands = []
        for yy in range(0, rh - S, S // 2):
            for xx in range(0, cw - S, S // 2):
                if valid[yy : yy + S, xx : xx + S].all():
                    cands.append((float(gr[yy : yy + S, xx : xx + S].mean()), yy, xx))
        cands.sort(reverse=True)
        picks = []
        for c in cands:
            if all(abs(c[1] - p[1]) > 150 or abs(c[2] - p[2]) > 150 for p in picks):
                picks.append(c)
            if len(picks) == 3:
                break
        shifts = []
        for _, yy, xx in picks:
            r = hp(ctx[yy : yy + S, xx : xx + S], 4)
            mv = hp(himg[yy : yy + S, xx : xx + S], 4)
            dyp, dxp, pk = xcorr_shift(r, mv, 10)
            lat = m["lat_n"] - (r0 + yy + S / 2) * dy
            shifts.append({"window_rowcol_24m": [yy, xx], "lat": lat, "lon": m["lon_w"] + (c0 + xx + S / 2) * dx,
                           "dy_px": dyp, "dx_px": dxp, "east_m": dxp * 24.0, "south_m": dyp * 24.0, "ncc_peak": pk})  # fmt: skip
        out[name] = {"valid_px": int(valid.sum()), "candidates": len(cands), "shifts_24m": shifts}
        # window-size sensitivity: same centres, 128 px where it fits
        alt = []
        for _, yy, xx in picks:
            S2 = 128
            y2, x2 = yy - (S2 - S) // 2, xx - (S2 - S) // 2
            if (
                y2 < 0
                or x2 < 0
                or y2 + S2 > rh
                or x2 + S2 > cw
                or not valid[y2 : y2 + S2, x2 : x2 + S2].all()
            ):
                continue
            dyp, dxp, pk = xcorr_shift(
                hp(ctx[y2 : y2 + S2, x2 : x2 + S2], 4), hp(himg[y2 : y2 + S2, x2 : x2 + S2], 4), 10
            )
            alt.append({"east_m": dxp * 24.0, "south_m": dyp * 24.0, "ncc_peak": pk})
        out[name]["shifts_24m_win128"] = alt
        print(name, json.dumps(out[name], indent=1), flush=True)
    Path("/v/jezero.json").write_text(json.dumps(out, indent=1))


def mode_tiles_ramp(gdal, argv: list[str]) -> None:  # noqa: ANN001
    """tiles-ramp LAT LON [LAT LON ...]: CTX weight by distance from hole edges, recovered from the z = 8 tiles.

    Per hole CTX (C) and tone-matched THEMIS (B) are warped on the tile grid exactly as the build does it;
    the weight of a distance class is the least-squares w of tile = B + w * (C - B)."""
    import numpy as np

    sys.path.insert(0, "/job")
    import global_basemap_build as gb
    import global_basemap_grid as grid

    z, M, D = 8, 16, 12
    vrt_ctx = gdal.BuildVRT(
        "", [str(p) for p in sorted(Path("/d/q8").glob("MC*.tif"))], srcNodata=0, VRTNodata=0
    )
    vrt_th = gb.themis_vrt(gdal, Path("/d"), sorted(Path("/d/themis").glob("t*.tif")))
    sec = json.loads(Path("/d/tone.json").read_text())["themis_sectors"]
    res = []
    for k in range(0, len(argv), 2):
        lat0, lon0 = float(argv[k]), float(argv[k + 1])
        acc = {v: np.zeros((2, D + 2)) for v in ("out4", "out")}
        count = np.zeros(D + 2, np.int64)
        y0 = grid.row_for_lat(z, lat0)
        for y in (y0 - 1, y0, y0 + 1):
            top, bot, tw = (
                grid.lat_top(z, y),
                grid.lat_top(z, y) - grid.band_height(z),
                grid.tile_width_deg(z, y),
            )
            c0 = int(lon0 / tw) - 1
            n = 3
            pxw, pxh = tw / TILE_PX, grid.dlat(z)
            kw = {"format": "MEM", "outputBounds": [c0 * tw, bot, (c0 + n) * tw, top], "width": n * TILE_PX,
                  "height": TILE_PX, "resampleAlg": "average", "outputType": gdal.GDT_Byte, "srcNodata": 0,
                  "dstNodata": 0, "warpMemoryLimit": 512, "multithread": False}  # fmt: skip
            kwm = {**kw, "outputBounds": [c0 * tw - M * pxw, bot - M * pxh, (c0 + n) * tw + M * pxw, top + M * pxh],
                   "width": n * TILE_PX + 2 * M, "height": TILE_PX + 2 * M}  # fmt: skip
            ctx_m = gb.retry_read(gdal, vrt_ctx, kwm)
            th = gb.retry_read(gdal, vrt_th, {**kw, "resampleAlg": "bilinear"})
            lat = top - (np.arange(TILE_PX) + 0.5) * pxh
            lon = c0 * tw + (np.arange(n * TILE_PX) + 0.5) * pxw
            gg, bb = gb.sector_fields(sec, lat, lon)
            base = np.where(th > 0, np.clip(np.rint(gg * th.astype(np.float32) + bb), 1, 255), 0)
            # octagonal distance from hole pixels, as hole_ramp()
            cover = ctx_m == 0
            dist = np.where(cover, 0, D + 1)
            for i in range(1, D + 1):
                nxt = gb._dilate(cover, box=bool((i - 1) > 0 and (i - 1) % 2 == 0))
                dist[nxt & ~cover] = i
                cover = nxt
            dist = dist[M:-M, M:-M]
            ctx = ctx_m[M:-M, M:-M].astype(np.float64)
            ok = (ctx > 0) & (base > 0) & (dist >= 1) & (np.abs(lat)[:, None] < 29.0)
            count += np.bincount(dist[ok], minlength=D + 2)
            for ver in acc:
                t = np.zeros((TILE_PX, n * TILE_PX))
                for i in range(n):
                    p = f"/d/{ver}/tiles/{z}/{c0 + i}/{y}.webp"
                    if Path(p).exists():
                        ds = gdal.Open(p)  # keep the dataset alive while its band is read
                        t[:, i * TILE_PX : (i + 1) * TILE_PX] = ds.GetRasterBand(1).ReadAsArray()
                use = ok & (t > 0) & (np.abs(ctx - base) >= 8)
                diff = ctx - base
                acc[ver][0] += np.bincount(
                    dist[use], weights=((t - base) * diff)[use], minlength=D + 2
                )
                acc[ver][1] += np.bincount(dist[use], weights=(diff * diff)[use], minlength=D + 2)
        rec = {"lat": lat0, "lon": lon0, "px_per_distance": count[1:9].tolist()}
        for ver, (num, den) in acc.items():
            rec["v4" if ver == "out4" else "v3"] = [
                round(float(num[i] / den[i]), 2) if den[i] else None for i in range(1, D + 1)
            ]
        res.append(rec)
        print(json.dumps(rec), flush=True)
    Path("/v/tiles_ramp_v4.json").write_text(json.dumps(res, indent=1))


def container_main(argv: list[str]) -> int:
    from osgeo import gdal

    gdal.UseExceptions()
    mode = argv[0]
    if mode == "seams":
        mode_seams(gdal)
    elif mode == "ctx96":
        mode_ctx96(gdal, argv[1])
    elif mode == "ac7":
        mode_ac7(gdal)
    elif mode == "tiles-ramp":
        mode_tiles_ramp(gdal, argv[1:])
    elif mode == "themis-sectors":
        mode_themis_sectors(gdal, argv[1:])
    elif mode == "jezero":
        mode_jezero(gdal)
    else:
        raise SystemExit(f"unknown mode {mode}")
    return 0


def main() -> int:
    if "--in-container" in sys.argv:
        return container_main([x for x in sys.argv[1:] if x != "--in-container"])
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if sys.argv[1] == "crop":
        return host_crop(sys.argv[2:])
    if sys.argv[1] == "ramp-profile":
        return host_ramp_profile(sys.argv[2:])
    if sys.argv[1] == "seam-profile":
        return host_seam_profile(sys.argv[2:])
    if sys.argv[1] == "tiles-profile":
        return host_tiles_profile()
    if sys.argv[1] == "tiles-ac":
        return host_tiles_ac()
    if sys.argv[1] == "tiles-edges":
        return host_tiles_edges()
    if sys.argv[1] == "tiles-seams":
        return host_tiles_seams()
    if sys.argv[1] == "themis-sectors":
        args = [x for x in sys.argv[2:] if x != "--no-apply"]
        rc = run_docker(["themis-sectors", *args])
        return rc or (0 if "--no-apply" in sys.argv else host_apply_sectors())
    return run_docker(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
