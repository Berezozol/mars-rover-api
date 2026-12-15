"""Pilot: fetch the 24 m overview of one Robbins CTX quadrangle in resumable strips.

Run on the host (it starts GDAL in Docker with network):
    uv run --no-project python scripts/basemap_pilot_fetch.py [--budget-s 520] [--rows 2048]

Each strip is a gdal_translate of the overview level (OVERVIEW_LEVEL=1 -> 24 m for MC23) into
data/basemap/pilot/strips/sNNN.tif (written as .partial, renamed when finished). Re-running
skips finished strips and stops starting new ones when the time budget is used up.
Sequential, single connection, generic User-Agent. Stats go to data/basemap/pilot/fetch.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PILOT = ROOT / "data" / "basemap" / "pilot"
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
URL = (
    "/vsicurl/https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/Mars/"
    "Mars_MRO_CTX_Equi_Mosaics_Robbins/6mpp/MC23_6mpp.16bit.tif"
)
W, H = 111140, 74093  # overview level 1 (24 m)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-s", type=int, default=520)
    ap.add_argument("--rows", type=int, default=2048)
    ap.add_argument("--max-strips", type=int, default=999)
    a = ap.parse_args()
    out = PILOT / "strips"
    out.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    n = (H + a.rows - 1) // a.rows
    done_now = 0
    for i in range(n):
        final = out / f"s{i:03d}.tif"
        if final.exists():
            continue
        if done_now >= a.max_strips or time.time() - t_start > a.budget_s:
            break
        y0 = i * a.rows
        h = min(a.rows, H - y0)
        part = f"s{i:03d}.tif.partial"
        (out / part).unlink(missing_ok=True)
        cmd = [
            "docker", "run", "--rm",
            "-e", "GDAL_HTTP_USERAGENT=mars-data-check/1.0",
            "-e", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS=.tif",
            "-e", "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES=YES",
            "-e", "CPL_VSIL_CURL_CHUNK_SIZE=1048576",
            "-e", "GDAL_CACHEMAX=512",
            "-e", "CPL_DEBUG=ON", "-e", "CPL_CURL_VERBOSE=NO",
            "-v", f"{out}:/o",
            IMAGE, "gdal_translate", "-q", "-oo", "OVERVIEW_LEVEL=1",
            "-srcwin", "0", str(y0), str(W), str(h),
            "-ot", "Int16", "-of", "GTiff",
            "-co", "TILED=YES", "-co", "BLOCKXSIZE=512", "-co", "BLOCKYSIZE=512",
            "-co", "COMPRESS=ZSTD", "-co", "ZSTD_LEVEL=3", "-co", "PREDICTOR=2",
            "-co", "BIGTIFF=YES", URL, f"/o/{part}",
        ]  # fmt: skip
        env = dict(os.environ, MSYS_NO_PATHCONV="1")
        t0 = time.time()
        r = subprocess.run(cmd, env=env, capture_output=True, text=True)
        dt = time.time() - t0
        log = r.stderr
        reqs = sum(1 for ln in log.splitlines() if "VSICURL: Downloading" in ln)
        if r.returncode != 0:
            print(f"strip {i} failed rc={r.returncode}: {log[-500:]}")
            break
        (out / part).rename(final)
        rec = {"strip": i, "y0": y0, "h": h, "s": round(dt, 1), "requests": reqs,
               "out_bytes": final.stat().st_size}  # fmt: skip
        with (PILOT / "fetch.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        print(rec, flush=True)
        done_now += 1
    print(
        "strips done:",
        len(list(out.glob("s*.tif"))),
        "of",
        n,
        "elapsed",
        round(time.time() - t_start),
    )


if __name__ == "__main__":
    main()
