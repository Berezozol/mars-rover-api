# ruff: noqa: E501
"""In-container part of the global-basemap pilot (one Robbins CTX quad, MC23, 24 m overview).

Started by scripts/basemap_pilot.py through ``docker run``; do not run on the host.
Mounts: /p = data/basemap/pilot (rw), /src = data/basemap/src (ro), /job = scripts (ro).

Modes
  vrt                 build /p/quad24.vrt (strips) and /p/quad24_deg.vrt (same pixels, geographic degrees)
  hist                histogram of the 24 m raster (decimated) -> /p/hist.json, tone stretch
  nbytes              byte counts of the 24 m overview blocks in the source COG (net) -> /p/src_bytes.json
  window6 [n24]       range-read a 6 m window around Gale (net) -> /p/win6.tif and the same window of the 24 m raster
  method              compare 24 m overview with averaged / nearest 6 m window -> /p/method.json
  tile LEVEL B0 B1 S  warp+encode band rows B0..B1-1 of level LEVEL (24|48|96), time budget S sec
  overlay             HiRISE Gale vs CTX: offsets, brightness, PNG crops
"""

from __future__ import annotations

import json
import math
import os
import sys
import time

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
gdal.SetConfigOption("GDAL_CACHEMAX", "3000")
R = 3396190.0
MDEG = R * math.pi / 180.0  # 59277.4 m per degree
SRS_GEO = f"+proj=longlat +R={int(R)} +no_defs"
URL6 = "/vsicurl/https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/Mars/Mars_MRO_CTX_Equi_Mosaics_Robbins/6mpp/MC23_6mpp.16bit.tif"
OFFSET, SCALE = 198.99940612366, 0.0060746898088377
W24, H24 = 111140, 74093
X0 = -2667365.554195119999349  # metres, lon_0 = 180
LON0 = 180.0 + X0 / MDEG  # west edge of the quad (deg)
P = "/p"
NODATA = -32768
GALE = (137.4, -4.6)


def load_json(name: str, default=None):
    try:
        with open(f"{P}/{name}") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(name: str, obj) -> None:
    with open(f"{P}/{name}", "w") as f:
        json.dump(obj, f, indent=1)


def lonlat_to_px24(lon: float, lat: float) -> tuple[float, float]:
    return (lon - LON0) * MDEG / 24.0, -lat * MDEG / 24.0


# ------------------------------------------------------------------------------------------ vrt
def mode_vrt() -> None:
    strips = sorted(
        f"{P}/strips/{f}"
        for f in os.listdir(f"{P}/strips")
        if f.endswith(".tif") and not f.endswith(".partial")
    )
    gdal.BuildVRT(f"{P}/quad24.vrt", strips, srcNodata=NODATA, VRTNodata=NODATA)
    # same pixels, geographic georeferencing in degrees (eqc lat_ts=0 on this sphere is linear in lon/lat)
    ds = gdal.Open(f"{P}/quad24.vrt")
    print("size", ds.RasterXSize, ds.RasterYSize, "strips", len(strips))
    d = 24.0 / MDEG
    gdal.Translate(
        f"{P}/quad24_deg.vrt",
        ds,
        format="VRT",
        outputSRS=SRS_GEO,
        outputBounds=[LON0, 0.0, LON0 + ds.RasterXSize * d, -ds.RasterYSize * d],
    )
    print("lon0", LON0, "d", d)


# ------------------------------------------------------------------------------------------ hist
def mode_hist() -> None:
    ds = gdal.Open(f"{P}/quad24.vrt")
    step = 16
    a = ds.GetRasterBand(1).ReadAsArray(
        buf_xsize=ds.RasterXSize // step,
        buf_ysize=ds.RasterYSize // step,
        resample_alg=gdal.GRIORA_NearestNeighbour,
    )
    v = a[a != NODATA]
    phys = OFFSET + SCALE * v.astype(np.float64)
    pct = [0.1, 0.5, 1, 5, 25, 50, 75, 95, 99, 99.5, 99.9]
    out = {
        "valid_frac": float(v.size / a.size),
        "raw_min": int(v.min()),
        "raw_max": int(v.max()),
        "pct": dict(zip(map(str, pct), np.percentile(phys, pct).tolist(), strict=True)),
        "mean": float(phys.mean()),
        "std": float(phys.std()),
    }
    save_json("hist.json", out)
    print(json.dumps(out, indent=1))


# ------------------------------------------------------------------------------------------ nbytes
def mode_nbytes() -> None:
    gdal.SetConfigOption("GDAL_HTTP_USERAGENT", "mars-data-check/1.0")
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
    ds = gdal.Open(URL6)
    ov = ds.GetRasterBand(1).GetOverview(1)
    assert (ov.XSize, ov.YSize) == (W24, H24), (ov.XSize, ov.YSize)
    bx, by = ov.GetBlockSize()
    nx, ny = math.ceil(W24 / bx), math.ceil(H24 / by)
    tot = 0
    empty = 0
    for j in range(ny):
        for i in range(nx):
            s = ov.GetMetadataItem(f"BLOCK_SIZE_{i}_{j}", "TIFF")
            n = int(s) if s else 0
            tot += n
            empty += n == 0
    out = {"blocks": nx * ny, "empty_blocks": empty, "bytes": tot}
    save_json("src_bytes.json", out)
    print(out)


# ------------------------------------------------------------------------------------------ window6
def mode_window6(n24: int = 1536) -> None:
    gdal.SetConfigOption("GDAL_HTTP_USERAGENT", "mars-data-check/1.0")
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
    gdal.SetConfigOption("GDAL_HTTP_MERGE_CONSECUTIVE_RANGES", "YES")
    gdal.SetConfigOption("CPL_VSIL_CURL_CHUNK_SIZE", "1048576")
    cx, cy = lonlat_to_px24(*GALE)
    # window aligned to 512 px blocks of the 24 m level, i.e. 2048 px blocks of the 6 m level
    x24 = int(cx // 128 * 128 - n24 // 2)
    y24 = int(cy // 128 * 128 - n24 // 2)
    x24 -= x24 % 4
    y24 -= y24 % 4
    ds = gdal.Open(URL6)
    t0 = time.time()
    a6 = ds.GetRasterBand(1).ReadAsArray(x24 * 4, y24 * 4, n24 * 4, n24 * 4)
    dt = time.time() - t0
    ov = gdal.Open(f"{P}/quad24.vrt")
    a24 = ov.GetRasterBand(1).ReadAsArray(x24, y24, n24, n24)
    np.save(f"{P}/win6.npy", a6)
    np.save(f"{P}/win24.npy", a24)
    save_json(
        "window.json",
        {"x24": x24, "y24": y24, "n24": n24, "seconds": dt, "raw_bytes_6m_int16": a6.nbytes},
    )
    print("read 6 m window", a6.shape, "in", round(dt, 1), "s; own overview window", a24.shape)


# ------------------------------------------------------------------------------------------ method
def mode_method() -> None:
    w = load_json("window.json")
    a6 = np.load(f"{P}/win6.npy").astype(np.float64)
    a24 = np.load(f"{P}/win24.npy").astype(np.float64)
    n = w["n24"]
    valid6 = a6 != NODATA
    a6[~valid6] = np.nan
    a24[a24 == NODATA] = np.nan
    res = {}
    b = a6.reshape(n, 4, n, 4)
    cands = {"average_4x4": np.nanmean(b, axis=(1, 3))}
    for dy in range(4):
        for dx in range(4):
            if (dy, dx) in ((0, 0), (1, 1), (2, 2), (3, 3), (1, 2)):
                cands[f"nearest_off{dy}{dx}"] = b[:, dy, :, dx]
    # 2x2 average of the 12 m level is the same as 4x4 average; also gaussian-ish 2-step average
    c12 = np.nanmean(a6.reshape(2 * n, 2, 2 * n, 2), axis=(1, 3))
    cands["avg2x2_then_avg2x2"] = np.nanmean(c12.reshape(n, 2, n, 2), axis=(1, 3))
    cands["avg2x2_then_nearest"] = c12[0::2, 0::2]
    ok0 = np.isfinite(a24)
    for k, c in cands.items():
        ok = ok0 & np.isfinite(c)
        d = a24[ok] - c[ok]
        res[k] = {
            "n": int(ok.sum()),
            "rmse_raw": float(np.sqrt((d**2).mean())),
            "mean_diff_raw": float(d.mean()),
            "max_abs_raw": float(np.abs(d).max()),
            "exact_frac": float((d == 0).mean()),
            "within1_frac": float((np.abs(d) <= 1).mean()),
            "corr": float(np.corrcoef(a24[ok], c[ok])[0, 1]),
        }

    # aliasing: high-frequency energy ratio (fraction of power above half Nyquist) of 24 m vs averaged
    def hf(a: np.ndarray) -> float:
        z = np.nan_to_num(a - np.nanmean(a))
        f = np.abs(np.fft.fftshift(np.fft.fft2(z))) ** 2
        yy, xx = np.indices(f.shape)
        r = np.hypot(yy - f.shape[0] / 2, xx - f.shape[1] / 2) / (f.shape[0] / 2)
        return float(f[r > 0.5].sum() / f.sum())

    res["_hf_power_frac_above_half_nyquist"] = {
        "overview24": hf(a24),
        "average_4x4": hf(cands["average_4x4"]),
        "nearest_off00": hf(cands["nearest_off00"]),
    }
    res["_raw_std_window"] = float(np.nanstd(a24))
    res["_valid_frac_window"] = float(ok0.mean())
    save_json("method.json", res)
    print(json.dumps(res, indent=1))
    # save crops for the report (stretch p1..p99 of the overview)
    lo, hi = np.nanpercentile(a24, [1, 99])
    sl = (slice(500, 756), slice(500, 756))

    def to8(a):
        return np.nan_to_num((a - lo) / (hi - lo) * 255, nan=0).clip(0, 255).astype(np.uint8)

    ov = to8(a24[sl])
    av = to8(cands["average_4x4"][sl])
    ne = to8(cands["nearest_off00"][sl])
    write_png(f"{P}/method_crop.png", np.hstack([ov, av, ne]))


def write_png(path: str, a: np.ndarray) -> None:
    h, w = a.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Byte)
    mem.GetRasterBand(1).WriteArray(a)
    gdal.GetDriverByName("PNG").CreateCopy(path, mem, options=["ZLEVEL=9"])


# ------------------------------------------------------------------------------------------ tiling
TILE = 512
Q_LIST = (60, 70, 75)


def webp_bytes(a: np.ndarray, q: int, keep_path: str | None = None) -> int:
    h, w = a.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 3, gdal.GDT_Byte)
    for b in range(3):
        mem.GetRasterBand(b + 1).WriteArray(a)
    tmp = f"/vsimem/t_{os.getpid()}.webp"
    gdal.GetDriverByName("WEBP").CreateCopy(tmp, mem, options=[f"QUALITY={q}"])
    f = gdal.VSIFOpenL(tmp, "rb")
    gdal.VSIFSeekL(f, 0, 2)
    n = gdal.VSIFTellL(f)
    if keep_path:
        gdal.VSIFSeekL(f, 0, 0)
        with open(keep_path, "wb") as fh:
            fh.write(gdal.VSIFReadL(1, n, f))
    gdal.VSIFCloseL(f)
    gdal.Unlink(tmp)
    return n


def stretch_params() -> tuple[float, float]:
    h = load_json("hist.json")
    return h["pct"]["0.5"], h["pct"]["99.5"]


def band_geometry(mres: float, row: int) -> dict:
    dlat = mres / MDEG
    lat_top = -row * TILE * dlat
    lat_ref = lat_top - TILE * dlat / 2
    dlon = dlat / math.cos(math.radians(lat_ref))
    return {"dlat": dlat, "dlon": dlon, "lat_top": lat_top, "lat_ref": lat_ref}


def mode_tile(level: int, b0: int, b1: int, budget: float) -> None:
    t_start = time.time()
    lo, hi = stretch_params()
    src = gdal.Open(f"{P}/quad24_deg.vrt")
    logf = f"{P}/tile_L{level}.jsonl"
    done = set()
    if os.path.exists(logf):
        with open(logf) as f:
            done = {json.loads(ln)["row"] for ln in f}
    keep_dir = f"{P}/tiles/L{level}"
    keep_q = 70 if level == 24 else 70
    lon_min, lon_max = LON0, LON0 + src.RasterXSize * 24.0 / MDEG
    nrows = math.ceil(30.0 / (TILE * level / MDEG))
    b1 = min(b1, nrows)
    for row in range(b0, b1):
        if row in done:
            continue
        if time.time() - t_start > budget:
            print("budget reached at row", row)
            break
        g = band_geometry(level, row)
        tw = TILE * g["dlon"]  # tile width in degrees
        ix0 = math.floor(lon_min / tw)
        ix1 = math.ceil(lon_max / tw)
        ncols = ix1 - ix0
        t0 = time.time()
        ds = gdal.Warp(
            "",
            src,
            format="MEM",
            outputBounds=[ix0 * tw, g["lat_top"] - TILE * g["dlat"], ix1 * tw, g["lat_top"]],
            width=ncols * TILE,
            height=TILE,
            resampleAlg="average",
            outputType=gdal.GDT_Float32,
            srcNodata=NODATA,
            dstNodata=-1,
            warpMemoryLimit=1024,
            multithread=False,
        )
        arr = ds.GetRasterBand(1).ReadAsArray()
        t_warp = time.time() - t0
        valid = arr != -1
        phys = OFFSET + SCALE * arr
        g8 = np.clip((phys - lo) / (hi - lo) * 254.0 + 1.0, 1, 255)
        g8 = np.where(valid, np.rint(g8), 0).astype(np.uint8)
        rec = {
            "row": row,
            "level": level,
            "lat_ref": g["lat_ref"],
            "dlon": g["dlon"],
            "ncols": ncols,
            "tiles": 0,
            "empty": 0,
            "partial": 0,
            "px": 0,
            "bytes": {str(q): 0 for q in Q_LIST},
            "t_warp": round(t_warp, 1),
        }
        t1 = time.time()
        for i in range(ncols):
            tile = g8[:, i * TILE : (i + 1) * TILE]
            nz = int((tile > 0).sum())
            if nz == 0:
                rec["empty"] += 1
                continue
            rec["tiles"] += 1
            rec["partial"] += nz < tile.size
            rec["px"] += nz
            for q in Q_LIST:
                keep = None
                if q == keep_q and level in (24, 48, 96):
                    os.makedirs(keep_dir, exist_ok=True)
                    keep = f"{keep_dir}/{row}_{ix0 + i}.webp"
                rec["bytes"][str(q)] += webp_bytes(tile, q, keep)
        rec["t_enc"] = round(time.time() - t1, 1)
        with open(logf, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(
            f"L{level} row {row}/{nrows}: tiles {rec['tiles']} warp {rec['t_warp']}s enc {rec['t_enc']}s",
            flush=True,
        )
    print("elapsed", round(time.time() - t_start))


# ------------------------------------------------------------------------------------------ overlay
def box_mean(a: np.ndarray, k: int) -> np.ndarray:
    pa = np.pad(a, ((k, k), (k, k)), mode="reflect")
    c = np.zeros((pa.shape[0] + 1, pa.shape[1] + 1))
    c[1:, 1:] = np.cumsum(np.cumsum(pa, 0), 1)
    n = 2 * k + 1
    return (c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / (n * n)


def hp(a: np.ndarray, k: int) -> np.ndarray:
    return a - box_mean(a, k)


def xcorr_shift(ref: np.ndarray, mov: np.ndarray, maxs: int) -> tuple[float, float, float]:
    """Shift (dy, dx) in px such that mov(y, x) ~ ref(y + dy, x + dx); sub-pixel via parabola; also peak NCC."""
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

    def par(m1, m0, p1):
        d = m1 - 2 * m0 + p1
        return 0.0 if d == 0 else 0.5 * (m1 - p1) / d

    fy = par(cc[y - 1, x], cc[y, x], cc[y + 1, x])
    fx = par(cc[y, x - 1], cc[y, x], cc[y, x + 1])
    return float(y - c + fy), float(x - c + fx), peak


def mode_overlay() -> None:
    w = load_json("window.json")
    lo, hi = stretch_params()
    n24 = w["n24"]
    n6 = n24 * 4
    x6, y6 = w["x24"] * 4, w["y24"] * 4
    d6 = 6.0 / MDEG
    west, north = LON0 + x6 * d6, -y6 * d6
    a6 = np.load(f"{P}/win6.npy")
    ctx6 = np.where(a6 == NODATA, np.nan, OFFSET + SCALE * a6.astype(np.float64))
    # HiRISE (luma of RGB) on the CTX 6 m grid
    src = gdal.Open("/src/gale_color_cog.tif")
    out = gdal.Warp(
        "",
        src,
        format="MEM",
        dstSRS=SRS_GEO,
        outputBounds=[west, north - n6 * d6, west + n6 * d6, north],
        width=n6,
        height=n6,
        resampleAlg="average",
        outputType=gdal.GDT_Float32,
        dstNodata=-1,
        srcNodata=None,
        dstAlpha=False,
    )
    # note: bands 1..3 are R,G,B; the dataset mask is ignored by Warp -> read the mask from the source mask band instead
    rgb = np.stack([out.GetRasterBand(b).ReadAsArray() for b in (1, 2, 3)]).astype(np.float64)
    hi6 = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    cover = (rgb[0] >= 0) & (hi6 > 0)
    hi6 = np.where(cover, hi6, np.nan)
    ys, xs = np.where(cover)
    bb = (ys.min(), ys.max(), xs.min(), xs.max())
    print("HiRISE footprint on 6 m grid (rows, cols):", bb)

    def down(a, k):
        m, nn = a.shape[0] // k * k, a.shape[1] // k * k
        return np.nanmean(a[:m, :nn].reshape(m // k, k, nn // k, k), axis=(1, 3))

    import warnings

    warnings.filterwarnings("ignore")
    ctx24, hi24 = down(ctx6, 4), down(hi6, 4)
    res = {"footprint_rows_cols_6m": [int(v) for v in bb]}
    # three feature windows: the most textured 256 px (6 m) windows, spread >= 400 px apart, fully inside both
    g = np.hypot(*np.gradient(np.nan_to_num(hi6)))
    cands = []
    S = 256
    for yy in range(bb[0] + 50, bb[1] - S - 50, 128):
        for xx in range(bb[2] + 50, bb[3] - S - 50, 128):
            wc = cover[yy : yy + S, xx : xx + S]
            wx = np.isfinite(ctx6[yy : yy + S, xx : xx + S])
            if wc.all() and wx.all():
                cands.append((float(g[yy : yy + S, xx : xx + S].mean()), yy, xx))
    cands.sort(reverse=True)
    picks: list[tuple[float, int, int]] = []
    for c in cands:
        if all(abs(c[1] - p[1]) > 600 or abs(c[2] - p[2]) > 600 for p in picks):
            picks.append(c)
        if len(picks) == 3:
            break
    shifts = []
    for _, yy, xx in picks:
        r = hp(ctx6[yy : yy + S, xx : xx + S], 12)
        m = hp(hi6[yy : yy + S, xx : xx + S], 12)
        dy, dx, pk = xcorr_shift(
            r, m, 40
        )  # ctx(y+dy,x+dx) ~ hirise(y,x): HiRISE feature appears at +d in CTX
        dyn, dxn = dy * 6.0, dx * 6.0
        lat = -(y6 + yy + S / 2) * d6
        shifts.append(
            {
                "window_rowcol_6m": [yy, xx],
                "lat": lat,
                "lon": west + (xx + S / 2) * d6,
                "dy_px": dy,
                "dx_px": dx,
                "ctx_minus_hirise_east_m": dxn
                * math.cos(math.radians(lat))
                / math.cos(math.radians(lat)),
                "ctx_minus_hirise_south_m": dyn,
                "ncc_peak": pk,
            }
        )
    res["shifts_6m"] = shifts
    # same at 24 m (what the product will have): 128 px windows
    shifts24 = []
    S2 = 96
    for _, yy, xx in picks:
        y2, x2 = yy // 4 - (S2 - S // 4) // 2, xx // 4 - (S2 - S // 4) // 2
        r = hp(ctx24[y2 : y2 + S2, x2 : x2 + S2], 4)
        m = hp(hi24[y2 : y2 + S2, x2 : x2 + S2], 4)
        if not (np.isfinite(r).all() and np.isfinite(m).all()):
            continue
        dy, dx, pk = xcorr_shift(r, m, 10)
        shifts24.append(
            {
                "window_rowcol_24m": [y2, x2],
                "dy_px": dy,
                "dx_px": dx,
                "east_m": dx * 24,
                "south_m": dy * 24,
                "ncc_peak": pk,
            }
        )
    res["shifts_24m"] = shifts24
    # brightness / contrast in the overlap, CTX tone-mapped to 8 bit exactly as in tiles
    ok = cover & np.isfinite(ctx6)
    ctx8 = np.clip((ctx6 - lo) / (hi - lo) * 254 + 1, 1, 255)
    res["overlap_px_6m"] = int(ok.sum())
    for name, a in (("ctx_8bit", ctx8), ("hirise_luma", hi6)):
        v = a[ok]
        res[name] = {
            "mean": float(v.mean()),
            "std": float(v.std()),
            "p5": float(np.percentile(v, 5)),
            "p50": float(np.percentile(v, 50)),
            "p95": float(np.percentile(v, 95)),
        }
    res["corr_6m_after_highpass"] = float(
        np.corrcoef(hp(np.nan_to_num(ctx6), 12)[ok], hp(np.nan_to_num(hi6), 12)[ok])[0, 1]
    )
    save_json("overlay.json", res)
    print(json.dumps(res, indent=1))

    # PNG crops
    def to8(a, vmin=lo, vmax=hi):
        return np.nan_to_num((a - vmin) / (vmax - vmin) * 255, nan=0).clip(0, 255).astype(np.uint8)

    def stretch_self(a):
        v = a[np.isfinite(a)]
        vmin, vmax = np.percentile(v, [1, 99])
        return to8(a, vmin, vmax)

    _, yy, xx = picks[0]
    # A: 24 m side by side (CTX | HiRISE degraded) on the strongest window, 3x nearest upscale
    y2, x2 = yy // 4 - 16, xx // 4 - 16
    a_ctx = ctx24[y2 : y2 + 96, x2 : x2 + 96]
    a_hi = hi24[y2 : y2 + 96, x2 : x2 + 96]

    def up(a):
        return np.kron(a, np.ones((3, 3), dtype=a.dtype))

    # use the same display stretch for both (own percentiles) so only structure is compared
    write_png(
        "/img/pilot-gale-24m-side-by-side.png",
        np.hstack(
            [up(stretch_self(a_ctx)), np.full((288, 6), 255, np.uint8), up(stretch_self(a_hi))]
        ),
    )
    # B: 6 m side by side, 256 px window
    c6, h6 = ctx6[yy : yy + S, xx : xx + S], hi6[yy : yy + S, xx : xx + S]
    write_png(
        "/img/pilot-gale-6m-side-by-side.png",
        np.hstack([stretch_self(c6), np.full((S, 6), 255, np.uint8), stretch_self(h6)]),
    )
    # C: checkerboard 32 px cells at 6 m on the same window, shows continuity of features (offset = broken lines)
    cb = np.indices((S, S)) // 32
    mask = ((cb[0] + cb[1]) % 2).astype(bool)
    chk = np.where(mask, stretch_self(c6), stretch_self(h6))
    write_png("/img/pilot-gale-6m-checkerboard.png", chk)
    # D: coarse overview of the whole window at 24 m with HiRISE footprint (mid-grey box) for orientation
    ov = stretch_self(ctx24)
    y0, y1, x0, x1 = (v // 4 for v in (bb[0], bb[1], bb[2], bb[3]))
    ov = ov.copy()
    ov[y0 : y1 + 1, [x0, x1]] = 255
    ov[[y0, y1], x0 : x1 + 1] = 255
    write_png("/img/pilot-gale-footprint-24m.png", ov[::2, ::2] if ov.shape[0] > 900 else ov)


def main() -> None:
    m = sys.argv[1]
    a = sys.argv[2:]
    if m == "vrt":
        mode_vrt()
    elif m == "hist":
        mode_hist()
    elif m == "nbytes":
        mode_nbytes()
    elif m == "window6":
        mode_window6(*(int(x) for x in a))
    elif m == "method":
        mode_method()
    elif m == "tile":
        mode_tile(int(a[0]), int(a[1]), int(a[2]), float(a[3]))
    elif m == "overlay":
        mode_overlay()
    else:
        raise SystemExit(f"unknown mode {m}")


if __name__ == "__main__":
    main()
