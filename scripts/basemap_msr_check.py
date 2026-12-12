# ruff: noqa: E501
"""In-container helper: crops of the MSR 2024 mosaic (0.25 m/px) around Perseverance stops (AC-3 note).

Started by ``scripts/basemap_build.py msrcheck`` through ``docker run --network none``.
Reads /src (ro) and /loc (ro), writes PNG crops and profile numbers to /check/msr/.
"""

from __future__ import annotations

import glob
import json
import math
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal

R = 3396190.0
HALF_M = 50.0  # crop half-size in metres
RES = 0.25


def png(path: str, img: np.ndarray, scale: int = 1) -> None:
    if scale > 1:
        img = np.repeat(np.repeat(img, scale, axis=0), scale, axis=1)
    h, w = img.shape[:2]
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 3, gdal.GDT_Byte)
    for c in range(3):
        mem.GetRasterBand(c + 1).WriteArray(img[:, :, c])
    gdal.GetDriverByName("PNG").CreateCopy(path, mem)


def main() -> None:
    gdal.UseExceptions()
    sols = [int(s) for s in sys.argv[1:]]
    src = sorted(glob.glob("/src/msr/**/*Orthomosaic*NoBlend*.tif", recursive=True))[0]
    wp = [
        f["properties"]
        for f in json.loads(Path("/loc/M20_waypoints.json").read_text())["features"]
        if f["geometry"]["type"] == "Point"
    ]
    tr = json.loads(Path("/loc/M20_traverse.json").read_text())["features"]
    pts = []
    for f in tr:
        g = f["geometry"]
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for line in lines:
            pts += [(c[0], c[1]) for c in line]
    pts = np.array(pts)
    Path("/check/msr").mkdir(parents=True, exist_ok=True)
    report = []
    for sol in sols:
        p = min(wp, key=lambda q: abs((q["sol"] or 0) - sol))
        sol = int(p["sol"])
        lon0, lat0 = p["lon"], p["lat"]
        proj = f"+proj=eqc +lat_ts={lat0} +lat_0={lat0} +lon_0={lon0} +R={R} +units=m +no_defs"
        n = int(2 * HALF_M / RES)
        ds = gdal.Warp(
            "",
            src,
            format="MEM",
            dstSRS=proj,
            outputBounds=(-HALF_M, -HALF_M, HALF_M, HALF_M),
            xRes=RES,
            yRes=RES,
            resampleAlg="bilinear",
        )
        arr = ds.ReadAsArray()
        if arr.ndim == 2:
            arr = arr[None]
        if arr.shape[0] == 1:
            arr = np.repeat(arr, 3, axis=0)
        rgb = np.moveaxis(arr[:3], 0, -1)
        gray = rgb.astype(np.float64).mean(-1)
        # route vertices in local metres (x east, y north)
        k = R * math.pi / 180.0
        x = (pts[:, 0] - lon0) * k * math.cos(math.radians(lat0))
        y = (pts[:, 1] - lat0) * k
        near = (abs(x) < HALF_M * 1.5) & (abs(y) < HALF_M * 1.5)
        name = f"/check/msr/sol{sol}"
        png(name + "_plain.png", rgb.astype(np.uint8), 2)
        ov = rgb.astype(np.uint8).copy()
        px = np.round((x + HALF_M) / RES).astype(int)
        py = np.round((HALF_M - y) / RES).astype(int)
        for i in np.where(near)[0]:
            if 0 <= px[i] < n and 0 <= py[i] < n:
                ov[max(py[i] - 1, 0) : py[i] + 1, max(px[i] - 1, 0) : px[i] + 1] = (255, 0, 0)
        png(name + "_route.png", ov, 2)
        report.append(
            {
                "sol": sol,
                "lon": lon0,
                "lat": lat0,
                "valid_frac": float((gray > 0).mean()),
                "vertices_in_window": int(near.sum()),
                "mean": float(gray.mean()),
                "std": float(gray.std()),
            }
        )
        print(json.dumps(report[-1]), flush=True)
    Path("/check/msr/summary.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
