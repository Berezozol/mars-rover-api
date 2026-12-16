# ruff: noqa: E501
"""Checks of the global basemap (stage 24): AC-6 seams, AC-7 CTX/THEMIS seam and hole fill, AC-12 Jezero shift.

GDAL runs in the pinned Docker image (read-only data, no network). Host usage:

    uv run --no-project python scripts/global_basemap_verify.py seams
    uv run --no-project python scripts/global_basemap_verify.py ctx96 MC13        # one quad (run 4 at a time)
    uv run --no-project python scripts/global_basemap_verify.py ac7               # needs ctx96 for all quads
    uv run --no-project python scripts/global_basemap_verify.py jezero
    uv run --no-project python scripts/global_basemap_verify.py tiles-profile     # host: decode final z=6 tiles

Results go to data/basemap/global/verify/ (git-ignored); nothing else on disk is written.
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


def host_crop(argv: list[str]) -> int:
    """crop Z LAT LON W H OUT.webp: W x H px of the final tiles at level Z centred on (LAT, LON), true geographic scale."""
    import global_basemap_grid as grid
    import numpy as np
    from PIL import Image

    z, lat_c, lon_c, w, h = int(argv[0]), float(argv[1]), float(argv[2]), int(argv[3]), int(argv[4])
    dl = grid.dlat(z)
    ref_lat = grid.lat_ref(z, grid.row_for_lat(z, lat_c))
    dlon_ref = dl / max(math.cos(math.radians(ref_lat)), math.cos(math.radians(80)))
    lon0 = lon_c - w / 2 * dlon_ref
    top = lat_c + h / 2 * dl
    img = np.zeros((h, w), np.uint8)
    for i in range(h):
        lat = top - (i + 0.5) * dl
        y = grid.row_for_lat(z, lat)
        dly = grid.dlon(z, y)
        py = ((lon0 + (np.arange(w) + 0.5) * dlon_ref) / dly).astype(
            np.int64
        )  # pixel column in band y
        row_in = int((grid.lat_top(z, y) - lat) / dl)
        for x in np.unique(py // TILE_PX):
            p = DATA / "out" / "tiles" / str(z) / str(int(x)) / f"{y}.webp"
            if not p.exists():
                continue
            t = np.asarray(Image.open(p).convert("RGBA"))[min(row_in, TILE_PX - 1)]
            sel = py // TILE_PX == x
            v = t[py[sel] % TILE_PX, 0]
            a = t[py[sel] % TILE_PX, 3]
            img[i, sel] = np.where(a > 0, v, 0)
    Image.fromarray(img).save(argv[5], quality=int(argv[6]) if len(argv) > 6 else 78)
    print(argv[5], Path(argv[5]).stat().st_size)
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
    if sys.argv[1] == "tiles-profile":
        return host_tiles_profile()
    return run_docker(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
