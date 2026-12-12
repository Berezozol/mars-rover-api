"""Probe for the HiRISE basemap (run 1): measure WebP bytes/px and recompute the storage budget.

Run with: uv run --no-project python scripts/basemap_probe.py <command>

Commands
  image                 print the pinned GDAL image facts (WebP driver, numpy)
  info-gale             header-only inspection of the Gale colour COG (external)
  crop-gale             range-read ~768 m x 768 m of Gale around the traverse centre (external)
  info-jezero           header-only inspection of the Jezero TRN mosaic (external)
  crop-jezero           small crop of Jezero TRN, only if it is internally tiled (external)
  encode <name> [grey]  downscale a saved crop to z7/z6/z5 and encode WebP q60/70/80 (offline)
  budget                recompute the storage budget from measured bytes/px (offline)

All external reads are range requests through GDAL /vsicurl/ inside the container, one block
at a time, >= 1.2 s apart, generic User-Agent, no personal data. Requests are counted from
the GDAL debug log and written to data/basemap/probe/requests-<command>.log.
Downloaded data is untrusted: it is only read inside the container (read-only script mount).
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "data" / "basemap" / "probe"
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)

GALE_URL = "https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/Mars/MSL/MSL_Gale_HiRISE-LRGB_78quads_sharp_cog.tif"
JEZERO_URL = "https://planetarymaps.usgs.gov/mosaic/mars2020_trn/HiRISE/JEZ_hirise_soc_006_orthoMosaic_25cm_Eqc_latTs0_lon0_first.tif"

M_PER_DEG = 59277.4  # R = 3 396 190 m, as in the source mosaics
TILE = 512
# Gale colour COG coverage (report 2.1) and Jezero TRN coverage (report 2.2.1)
COVERAGE = {
    "curiosity": (137.31, 137.47, -4.875, -4.555),
    "perseverance": (77.2229, 77.5840, 18.3068, 18.6693),
}
TRAVERSE = {"curiosity": "MSL_traverse.json", "perseverance": "M20_traverse.json"}


def docker(args: list[str], net: bool, tag: str) -> int:
    PROBE.mkdir(parents=True, exist_ok=True)
    cmd = ["docker", "run", "--rm"]
    if not net:
        cmd += ["--network", "none"]
    cmd += [
        "-v", f"{PROBE}:/out",
        "-v", f"{ROOT / 'scripts'}:/job:ro",
        IMAGE, "python3", "/job/basemap_probe_job.py", *args,
    ]  # fmt: skip
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    sys.stdout.write(p.stdout)
    log = p.stderr
    (PROBE / f"requests-{tag}.log").write_text(log, encoding="utf-8")
    dl = re.findall(r"VSICURL: Downloading (\d+)-(\d+) \((\S+?)\)", log)
    total = sum(int(b) - int(a) + 1 for a, b, _ in dl)
    hosts = sorted({re.sub(r"^https?://([^/]+)/.*", r"\1", u) for _, _, u in dl})
    print(f"[requests] {len(dl)} range GET, {total / 1e6:.2f} MB, hosts {hosts}")
    if p.returncode:
        print(log[-2000:])
    return p.returncode


def cmd_image() -> None:
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    for c in (
        ["gdalinfo", "--version"],
        ["gdalinfo", "--format", "WEBP"],
        ["python3", "-c", "import numpy;print('numpy',numpy.__version__)"],
    ):
        r = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", IMAGE, *c],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        print((r.stdout or r.stderr)[:600])


def load_vertices(rover: str) -> list[tuple[float, float]]:
    data = json.loads((ROOT / "data" / "locations" / TRAVERSE[rover]).read_text(encoding="utf-8"))
    pts = []
    for f in data["features"]:
        g = f["geometry"]
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for line in lines:
            pts += [(c[0], c[1]) for c in line]
    return pts


def tile_sets(rover: str) -> dict:
    """Tile counts per level for the ADR-2/4/5 scheme; both full-tile and corridor-area costs."""
    import numpy as np

    pts = np.array(sorted(set(load_vertices(rover))))
    lon, lat = pts[:, 0], pts[:, 1]
    lat_ref = round((lat.min() + lat.max()) / 2, 2)
    cl = math.cos(math.radians(lat_ref))
    cov = COVERAGE[rover]
    # z<=4 box: traverse bbox + 3 km, clipped to the source coverage
    m3_lat = 3000 / M_PER_DEG
    m3_lon = m3_lat / cl
    box = [
        max(lon.min() - m3_lon, cov[0]), min(lon.max() + m3_lon, cov[1]),
        max(lat.min() - m3_lat, cov[2]), min(lat.max() + m3_lat, cov[3]),
    ]  # fmt: skip
    origin_lon = round(lon.min() - m3_lon - 0.005, 2)
    origin_lat = round(lat.max() + m3_lat + 0.005, 2)
    out = {
        "lat_ref": float(lat_ref),
        "origin": [float(origin_lon), float(origin_lat)],
        "box": [float(v) for v in box],
        "levels": {},
    }
    for z in range(8):
        mpp = 0.5 * 2 ** (7 - z)
        dlat = mpp / M_PER_DEG
        dlon = dlat / cl
        px = (lon - origin_lon) / dlon
        py = (origin_lat - lat) / dlat
        if z <= 4:
            x0, x1 = (box[0] - origin_lon) / dlon, (box[1] - origin_lon) / dlon
            y0, y1 = (origin_lat - box[3]) / dlat, (origin_lat - box[2]) / dlat
            tx = range(int(x0 // TILE), int(x1 // TILE) + 1)
            ty = range(int(y0 // TILE), int(y1 // TILE) + 1)
            tiles = {(x, y) for x in tx for y in ty}
            area_px = (x1 - x0) * (y1 - y0)
        else:
            r = 1000 / mpp
            tiles: set[tuple[int, int]] = set()
            n = int(r // TILE) + 2
            bx = np.floor(px / TILE).astype(int)
            by = np.floor(py / TILE).astype(int)
            for dx in range(-n, n + 1):
                for dy in range(-n, n + 1):
                    tx_, ty_ = bx + dx, by + dy
                    rx0, rx1 = tx_ * TILE, (tx_ + 1) * TILE
                    ry0, ry1 = ty_ * TILE, (ty_ + 1) * TILE
                    ddx = np.maximum(np.maximum(rx0 - px, px - rx1), 0)
                    ddy = np.maximum(np.maximum(ry0 - py, py - ry1), 0)
                    hit = ddx * ddx + ddy * ddy <= r * r
                    tiles.update(zip(tx_[hit].tolist(), ty_[hit].tolist(), strict=True))
            # corridor area in px (50 m grid disc union, same method as the earlier report)
            step = 50.0
            gx = np.floor(lon / (step / M_PER_DEG / cl)).astype(int)
            gy = np.floor(lat / (step / M_PER_DEG)).astype(int)
            cells = set(zip(gx.tolist(), gy.tolist(), strict=True))
            rr = int(1000 / step) + 1
            cover = set()
            for cx, cy in cells:
                for ax in range(-rr, rr + 1):
                    for ay in range(-rr, rr + 1):
                        if ax * ax + ay * ay <= (1000 / step) ** 2:
                            cover.add((cx + ax, cy + ay))
            area_px = len(cover) * (step / mpp) ** 2
        out["levels"][z] = {"mpp": mpp, "tiles": len(tiles), "area_px": area_px}
    return out


def cmd_budget(bpp_args: list[str]) -> None:
    """bpp_args: curiosity=<per-level z7..z0 or single> ... e.g. curiosity=0.2 perseverance=0.12"""
    bpp = {a.split("=")[0]: float(a.split("=")[1]) for a in bpp_args}
    rows = []
    for rover in ("curiosity", "perseverance"):
        ts = tile_sets(rover)
        full = area = 0.0
        files = 0
        box = [round(v, 4) for v in ts["box"]]
        print(f"\n{rover}: lat_ref {ts['lat_ref']}, origin {ts['origin']}, box {box}")
        print("  z  m/px    tiles   full-tile MB  corridor-area MB")
        for z, lv in ts["levels"].items():
            f_mb = lv["tiles"] * TILE * TILE * bpp[rover] / 1e6
            a_mb = min(lv["area_px"], lv["tiles"] * TILE * TILE) * bpp[rover] / 1e6
            print(f"  {z}  {lv['mpp']:<6} {lv['tiles']:>6}  {f_mb:>10.1f}  {a_mb:>12.1f}")
            full += f_mb
            area += a_mb
            files += lv["tiles"]
        rows.append((rover, files, full, area))
    print("\nTOTAL (bytes/px flat across levels)")
    for rover, files, full, area in rows:
        print(f"  {rover}: {files} files, {full:.0f} MB upper bound, {area:.0f} MB area estimate")
    print(f"  sum: {sum(r[2] for r in rows):.0f} MB upper / {sum(r[3] for r in rows):.0f} MB area")


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    c = sys.argv[1]
    if c == "image":
        cmd_image()
    elif c == "info-gale":
        docker(["info", GALE_URL], True, c)
    elif c == "crop-gale":
        # centre of the traverse; 6 x 6 native 512 px blocks = 3072 px = 768 m at 0.25 m/px
        docker(["crop", GALE_URL, "137.40", "-4.70", "6", "gale"], True, c)
    elif c == "info-jezero":
        docker(["info", JEZERO_URL], True, c)
    elif c == "crop-jezero":
        docker(
            [
                "crop",
                JEZERO_URL,
                "77.36",
                "18.44",
                sys.argv[2] if len(sys.argv) > 2 else "6",
                "jezero",
            ],
            True,
            c,
        )
    elif c == "encode":
        grey = "grey" if len(sys.argv) > 3 and sys.argv[3] == "grey" else "color"
        docker(
            ["encode", f"/out/{sys.argv[2]}.npy", f"{sys.argv[2]}_{grey}", grey, "60,70,80"],
            False,
            f"encode-{sys.argv[2]}-{grey}",
        )
    elif c == "budget":
        cmd_budget(sys.argv[2:])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
