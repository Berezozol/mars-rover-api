"""In-container part of the basemap probe (runs inside the pinned GDAL image).

Invoked by scripts/basemap_probe.py via ``docker run``; do not run on the host.
Modes:
  info  <url>                       header-only inspection (JSON on stdout)
  crop  <url> <lon> <lat> <nblk>    read nblk x nblk native blocks around lon/lat
                                    one block at a time, >= 1.2 s apart,
                                    save the array to /out/<name>.npy
  encode <npy> <name>               downscale to z7/z6/z5 and encode WebP tiles
                                    at several qualities, report bytes/px
"""

import json
import os
import sys
import time

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()

PAUSE_S = 1.2
OUT = "/out"
TILE = 512
R_MARS = 3396190.0

# vsicurl: no directory listing probes, big chunks (few requests), generic UA, no personal data.
gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
gdal.SetConfigOption("CPL_VSIL_CURL_CHUNK_SIZE", "524288")
gdal.SetConfigOption("GDAL_HTTP_USERAGENT", "Mozilla/5.0 (compatible; mars-data-recon/1.0)")
gdal.SetConfigOption("GDAL_HTTP_MAX_RETRY", "2")
gdal.SetConfigOption("GDAL_HTTP_RETRY_DELAY", "3")
gdal.SetConfigOption("CPL_DEBUG", "ON")  # VSICURL lines on stderr are counted by the host


def vsi(url: str) -> str:
    return "/vsicurl/" + url


def info(url: str) -> None:
    ds = gdal.Open(vsi(url))
    gt = ds.GetGeoTransform()
    srs = ds.GetSpatialRef()
    band = ds.GetRasterBand(1)
    bx, by = band.GetBlockSize()
    out = {
        "size": [ds.RasterXSize, ds.RasterYSize],
        "bands": ds.RasterCount,
        "dtype": gdal.GetDataTypeName(band.DataType),
        "geotransform": gt,
        "block": [bx, by],
        "overviews": [band.GetOverview(i).XSize for i in range(band.GetOverviewCount())],
        "metadata_image_structure": ds.GetMetadata("IMAGE_STRUCTURE"),
        "color_interp": [
            gdal.GetColorInterpretationName(ds.GetRasterBand(i + 1).GetColorInterpretation())
            for i in range(ds.RasterCount)
        ],
        "nodata": band.GetNoDataValue(),
        "srs_proj4": srs.ExportToProj4() if srs else None,
        "srs_wkt": srs.ExportToWkt() if srs else None,
    }
    print(json.dumps(out, indent=1))


def crop(url: str, lon: float, lat: float, nblk: int, name: str) -> None:
    ds = gdal.Open(vsi(url))
    gt = ds.GetGeoTransform()
    srs = ds.GetSpatialRef()
    geo = osr.SpatialReference()
    geo.ImportFromProj4(f"+proj=longlat +R={R_MARS} +no_defs")
    geo.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    x, y, _ = osr.CoordinateTransformation(geo, srs).TransformPoint(lon, lat)
    px = (x - gt[0]) / gt[1]
    py = (y - gt[3]) / gt[5]
    bx, by = ds.GetRasterBand(1).GetBlockSize()
    x0 = int(px // bx - nblk // 2) * bx
    y0 = int(py // by - nblk // 2) * by
    w, h = nblk * bx, nblk * by
    assert x0 >= 0 and y0 >= 0 and x0 + w <= ds.RasterXSize and y0 + h <= ds.RasterYSize, (
        "crop outside raster"
    )
    print(
        json.dumps(
            {"window": [x0, y0, w, h], "pixel_m": gt[1], "extent_m": [w * gt[1], h * abs(gt[5])]}
        ),
        flush=True,
    )
    arr = np.zeros((ds.RasterCount, h, w), dtype=np.uint8)
    for j in range(nblk):
        for i in range(nblk):
            blk = ds.ReadAsArray(x0 + i * bx, y0 + j * by, bx, by)
            arr[:, j * by : (j + 1) * by, i * bx : (i + 1) * bx] = blk.reshape(
                ds.RasterCount, by, bx
            )
            time.sleep(PAUSE_S)
    np.save(f"{OUT}/{name}.npy", arr)
    print(json.dumps({"saved": f"{name}.npy", "shape": list(arr.shape)}), flush=True)


def down2(a: np.ndarray) -> np.ndarray:
    c, h, w = a.shape
    a = a[:, : h // 2 * 2, : w // 2 * 2].astype(np.float32)
    return (
        (a[:, 0::2, 0::2] + a[:, 1::2, 0::2] + a[:, 0::2, 1::2] + a[:, 1::2, 1::2])
        .__truediv__(4)
        .round()
        .astype(np.uint8)
    )


def encode_tile(rgba: np.ndarray, q: int, path: str | None) -> int:
    """rgba: (4, h, w) uint8 -> bytes of a lossy WebP (GDAL WEBP driver)."""
    _, h, w = rgba.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 4, gdal.GDT_Byte)
    for b in range(4):
        mem.GetRasterBand(b + 1).WriteArray(rgba[b])
    mem.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
    tmp = f"/vsimem/t_{os.getpid()}.webp"
    gdal.GetDriverByName("WEBP").CreateCopy(tmp, mem, options=[f"QUALITY={q}"])
    f = gdal.VSIFOpenL(tmp, "rb")
    gdal.VSIFSeekL(f, 0, 2)
    n = gdal.VSIFTellL(f)
    if path:
        gdal.VSIFSeekL(f, 0, 0)
        data = gdal.VSIFReadL(1, n, f)
        with open(path, "wb") as fh:
            fh.write(data)
    gdal.VSIFCloseL(f)
    gdal.Unlink(tmp)
    return n


def tiles_of(a: np.ndarray):
    """Yield (ix, iy, rgba tile) for a (3, h, w) array; edge tiles may be smaller."""
    _, h, w = a.shape
    for iy in range(0, h, TILE):
        for ix in range(0, w, TILE):
            t = a[:, iy : iy + TILE, ix : ix + TILE]
            alpha = np.full((1, t.shape[1], t.shape[2]), 255, dtype=np.uint8)
            yield ix // TILE, iy // TILE, np.concatenate([t, alpha], axis=0)


def encode(npy: str, name: str, grey_from_luma: bool, qualities: list[int]) -> None:
    a = np.load(npy)
    if a.shape[0] == 4:
        a = a[:3]
    if a.shape[0] == 1:
        a = np.repeat(a, 3, axis=0)
    if grey_from_luma:
        y = (0.299 * a[0] + 0.587 * a[1] + 0.114 * a[2]).round().astype(np.uint8)
        a = np.repeat(y[None], 3, axis=0)
    # native -> 0.5 m/px requires native 0.25 m/px: factor 2
    levels = {}
    z7 = down2(a)
    levels[7] = z7
    levels[6] = down2(z7)
    levels[5] = down2(levels[6])
    os.makedirs(f"{OUT}/samples", exist_ok=True)
    res = {}
    for z, arr in levels.items():
        for q in qualities:
            total = 0
            px = 0
            for ix, iy, t in tiles_of(arr):
                keep = z == 7 and q in (60, 70, 80) and ix == 0 and iy == 0
                path = f"{OUT}/samples/{name}_z{z}_q{q}_{ix}_{iy}.webp" if keep else None
                total += encode_tile(t, q, path)
                px += t.shape[1] * t.shape[2]
            res[f"z{z}_q{q}"] = {"bytes": total, "px": px, "bytes_per_px": round(total / px, 4)}
    print(json.dumps({"name": name, "grey": grey_from_luma, "result": res}, indent=1))
    # also save a PNG-free preview of z7 tile (0,0) region as raw for the visual judgement
    np.save(f"{OUT}/{name}_z7.npy", z7)


def main() -> None:
    mode = sys.argv[1]
    if mode == "info":
        info(sys.argv[2])
    elif mode == "crop":
        crop(sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5]), sys.argv[6])
    elif mode == "encode":
        encode(
            sys.argv[2],
            sys.argv[3],
            sys.argv[4] == "grey",
            [int(q) for q in sys.argv[5].split(",")],
        )
    else:
        raise SystemExit(f"unknown mode {mode}")


if __name__ == "__main__":
    main()
