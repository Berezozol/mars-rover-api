# ruff: noqa: E501
"""Resumable download for the global basemap (stage 24): Robbins CTX 24 m overview + THEMIS Day IR.

Runs on the host; GDAL is started in Docker (pinned image). Everything goes under
data/basemap/global/ (git-ignored):
    meta/MCxx.json  header facts + 24 m byte count per quad     (stats)
    coarse/MCxx.npz ~1.5 km overview used for the tone curve    (stats)
    tone.json       one tone curve for all quads                 (stats)
    strips/MCxx/sNNN.tif     16-bit strips of the 24 m level, ZSTD (fetch; deleted by build to8)
    themis/tNNN.tif          8-bit bands of THEMIS Day IR          (themis)
    journal/requests.jsonl   every strip: events, HTTP requests, bytes, connections (AC-5)

    uv run python scripts/global_basemap_fetch.py stats                  # pre-pass, <= 0.2 GB
    uv run python scripts/global_basemap_fetch.py fetch --dry-run        # plan only, no data requests
    uv run python scripts/global_basemap_fetch.py fetch --quads MC23 MC13 --max-conn 2 --to8
    uv run python scripts/global_basemap_fetch.py themis --max-conn 2
    uv run python scripts/global_basemap_fetch.py summary                # journal totals

A strip is written as <name>.partial and renamed when gdal_translate succeeds and the file passes a
size check; a rerun skips finished strips and redownloads .partial ones. Create data/basemap/global/STOP
to stop starting new strips. Never more than 3 connections, User-Agent mars-data-check/1.0, no
personal data. Inside the container (--in-container) the file runs the GDAL (python) parts.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "basemap" / "global"
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
USER_AGENT = "mars-data-check/1.0"
HOST = "https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/Mars/"
QUADS = [f"MC{n:02d}" for n in range(8, 24)]
PRIORITY = ["MC23", "MC13"]  # rover quads first (spec 6.3)
URL_CTX = HOST + "Mars_MRO_CTX_Equi_Mosaics_Robbins/6mpp/{q}_6mpp.16bit.tif"
URL_THEMIS = HOST.removesuffix("Mars/") + "Mars_MO_THEMIS-IR-Day_mosaic_global_100m_v12.tif"
W24, H24 = 111140, 74093  # OVERVIEW_LEVEL=1 (24 m) of every quad, +-1 (AC-4)
MAX_LEVEL_BYTES = 13.5e9  # AC-4
MAX_REQ_PER_QUAD = 1600  # AC-5
STRIP_ROWS = 2048
THEMIS_ROWS = 4096
THEMIS_BYTES = 22.77e9
# pilot MC23: 26-37 requests per 2048-row strip (merged ranges), ~15 header requests per quad
REQ_PER_STRIP_EST = 32
REQ_HEADER_EST = 15
M_PER_DEG = 59274.7
R_MARS = 3396190.0
MDEG = R_MARS * math.pi / 180.0
LOG_RE = re.compile(r"VSICURL: Downloading (\d+)-(\d+)")
STATS_QUAD_MAX_REQ = 12  # header + tile index per quad (pre-pass budget is 200 for all)

_journal_lock = threading.Lock()


# ------------------------------------------------------------------------------ host helpers
def utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def journal(data: Path, rec: dict) -> None:
    p = data / "journal" / "requests.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"t": utc(), **rec}
    with _journal_lock, p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def docker_base(data: Path, name: str | None, net: bool) -> list[str]:
    cmd = ["docker", "run", "--rm"]
    if name:
        cmd += ["--name", name]
    if not net:
        cmd += ["--network", "none"]
    cmd += [
        "-e", f"GDAL_HTTP_USERAGENT={USER_AGENT}",
        "-e", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS=.tif",
        "-e", "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES=YES",
        "-e", "CPL_VSIL_CURL_CHUNK_SIZE=1048576",
        "-e", "GDAL_HTTP_MULTIRANGE=SERIAL",  # one connection per process (AC-5)
        "-e", "GDAL_HTTP_TIMEOUT=120", "-e", "GDAL_HTTP_MAX_RETRY=3", "-e", "GDAL_HTTP_RETRY_DELAY=5",
        "-e", "GDAL_CACHEMAX=512", "-e", "CPL_DEBUG=ON",
        "-v", f"{data}:/d", "-v", f"{ROOT / 'scripts'}:/job:ro",
    ]  # fmt: skip
    return cmd


def run_docker(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1"), capture_output=True, text=True
    )


def parse_requests(log: str) -> tuple[int, int]:
    n = b = 0
    for m in LOG_RE.finditer(log):
        n += 1
        b += int(m.group(2)) - int(m.group(1)) + 1
    return n, b


def load_meta(data: Path, q: str) -> dict | None:
    p = data / "meta" / f"{q}.json"
    return json.loads(p.read_text()) if p.exists() else None


def ensure_checked(data: Path, quads: list[str]) -> dict[str, dict]:
    """AC-4: level and size check before any data download. Uses meta/ or runs the pre-pass."""
    missing = [q for q in quads if load_meta(data, q) is None]
    if missing:
        print("pre-check (headers only):", ", ".join(missing), flush=True)
        cmd = docker_base(data, None, True) + [IMAGE, "python3", "/job/global_basemap_fetch.py"]
        cmd += ["--in-container", "stats", "--quads", *missing]
        r = run_docker(cmd)
        n, b = parse_requests(r.stderr)
        journal(
            data, {"ev": "stats", "quads": missing, "requests": n, "bytes": b, "rc": r.returncode}
        )
        if r.returncode != 0:
            raise SystemExit(f"pre-check failed rc={r.returncode}: {r.stderr[-600:]}")
    out = {}
    for q in quads:
        m = load_meta(data, q)
        assert m is not None
        out[q] = m
    return out


def check_ok(meta: dict) -> str | None:
    """Return a reason when AC-4 fails, else None."""
    if abs(meta["w24"] - W24) > 1 or abs(meta["h24"] - H24) > 1:
        return f"24 m level is {meta['w24']}x{meta['h24']}, expected {W24}x{H24} +-1"
    if meta["bytes24"] > MAX_LEVEL_BYTES:
        return f"24 m level is {meta['bytes24'] / 1e9:.2f} GB > 13.5 GB"
    return None


def strip_plan(rows: int, height: int) -> list[tuple[int, int]]:
    return [(y0, min(rows, height - y0)) for y0 in range(0, height, rows)]


# ------------------------------------------------------------------------------ download
class Runner:
    """Runs strip jobs, <= max_conn at once; supports STOP file and a test-only interrupt."""

    def __init__(self, data: Path, max_conn: int, interrupt_after_s: float | None) -> None:
        self.data, self.max_conn = data, max_conn
        self.names: set[str] = set()
        self.lock = threading.Lock()
        self.stop = False
        self.interrupted = False
        self.t0 = time.time()
        self.interrupt_after_s = interrupt_after_s
        self.done = 0
        self.skipped = 0
        self.failed = 0
        self.failed_labels: list[str] = []

    def should_stop(self) -> bool:
        if self.stop or (self.data / "STOP").exists():
            return True
        if self.interrupt_after_s and time.time() - self.t0 > self.interrupt_after_s:
            self.interrupt()
            return True
        return False

    def interrupt(self) -> None:
        self.stop = self.interrupted = True
        with self.lock:
            names = list(self.names)
        for n in names:
            subprocess.run(["docker", "kill", n], capture_output=True)

    def watchdog(self) -> None:
        while not self.stop and self.interrupt_after_s:
            if time.time() - self.t0 > self.interrupt_after_s:
                self.interrupt()
                return
            time.sleep(0.5)

    def run_job(self, job: dict) -> None:
        """job: label, final(Path), url, srcwin(x,y,w,h), ot, extra_co, oo. Size is checked later by `verify`."""
        final: Path = job["final"]
        if final.exists():
            self.skipped += 1
            journal(self.data, {"ev": "skip", "label": job["label"]})
            return
        if self.should_stop():
            return
        part = final.with_name(final.name + ".partial")
        if part.exists():
            journal(
                self.data,
                {"ev": "redo_partial", "label": job["label"], "bytes_partial": part.stat().st_size},
            )
            part.unlink()
        name = "gbm-" + re.sub(r"[^A-Za-z0-9_.-]", "-", job["label"])
        x, y, w, h = job["srcwin"]
        cmd = docker_base(self.data, name, True)
        rel = part.relative_to(self.data).as_posix()
        cmd += [
            IMAGE,
            "gdal_translate",
            "-q",
            *job["oo"],
            "-srcwin",
            str(x),
            str(y),
            str(w),
            str(h),
        ]
        cmd += ["-ot", job["ot"], "-of", "GTiff", "-co", "TILED=YES", "-co", "BLOCKXSIZE=512"]
        cmd += [
            "-co",
            "BLOCKYSIZE=512",
            "-co",
            "COMPRESS=ZSTD",
            "-co",
            "ZSTD_LEVEL=3",
            "-co",
            "BIGTIFF=YES",
        ]
        cmd += job["extra_co"] + [job["url"], f"/d/{rel}"]
        final.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.names.add(name)
        journal(self.data, {"ev": "start", "label": job["label"], "conn": self.max_conn})
        t0 = time.time()
        for attempt in (1, 2, 3):
            r = run_docker(cmd)
            if r.returncode == 0 or self.interrupted:
                break
            n, b = parse_requests(r.stderr)
            journal(self.data, {"ev": "retry", "label": job["label"], "attempt": attempt, "rc": r.returncode,
                                "requests": n, "bytes": b, "err": r.stderr[-300:]})  # fmt: skip
            part.unlink(missing_ok=True)
            if attempt < 3:
                time.sleep(30 * attempt)
        with self.lock:
            self.names.discard(name)
        dt = time.time() - t0
        n, b = parse_requests(r.stderr)
        if r.returncode != 0:
            part.unlink(missing_ok=True)
            self.failed += 1
            self.failed_labels.append(job["label"])
            journal(self.data, {"ev": "abort" if self.interrupted else "fail", "label": job["label"],
                                "rc": r.returncode, "s": round(dt, 1), "requests": n, "bytes": b})  # fmt: skip
            return
        size = part.stat().st_size
        part.rename(final)
        self.done += 1
        journal(self.data, {"ev": "done", "label": job["label"], "s": round(dt, 1), "requests": n,
                            "bytes": b, "out_bytes": size, "conn": self.max_conn})  # fmt: skip
        print(
            f"  {job['label']}: {dt:.0f}s, {n} req, {b / 1e6:.0f} MB in, {size / 1e6:.0f} MB out",
            flush=True,
        )

    def run(self, jobs: list[dict]) -> None:
        if self.interrupt_after_s:
            threading.Thread(target=self.watchdog, daemon=True).start()
        with ThreadPoolExecutor(max_workers=self.max_conn) as ex:
            list(ex.map(self.run_job, jobs))
        self.stop = True


def ctx_jobs(
    data: Path, q: str, rows: int, root_strips: Path, max_strips: int | None
) -> list[dict]:
    url = "/vsicurl/" + URL_CTX.format(q=q)
    d = root_strips / q
    jobs = []
    for i, (y0, h) in enumerate(strip_plan(rows, H24)):
        jobs.append({
            "label": f"{q}/s{i:03d}", "final": d / f"s{i:03d}.tif", "url": url,
            "srcwin": (0, y0, W24, h), "ot": "Int16", "extra_co": ["-co", "PREDICTOR=2"],
            "oo": ["-oo", "OVERVIEW_LEVEL=1"],
        })  # fmt: skip
    return jobs[:max_strips] if max_strips else jobs


def check_strips(data: Path, q: str, rows: int, strips_dir: Path) -> dict:
    """In-container check of finished strips: size and a read of first/last block rows."""
    cmd = docker_base(data, None, False) + [IMAGE, "python3", "/job/global_basemap_fetch.py"]
    cmd += ["--in-container", "verify", "--quad", q, "--rows", str(rows)]
    cmd += ["--strips", "/d/" + strips_dir.relative_to(data).as_posix()]
    r = run_docker(cmd)
    return {"rc": r.returncode, "out": r.stdout.strip()[-800:], "err": r.stderr.strip()[-300:]}


def cmd_fetch(a: argparse.Namespace) -> int:
    data: Path = a.root
    quads = a.quads or (PRIORITY + [q for q in QUADS if q not in PRIORITY])
    quads = sorted(set(quads), key=lambda q: quads.index(q))
    metas = ensure_checked(data, quads)
    bad = {q: check_ok(m) for q, m in metas.items() if check_ok(m)}
    for q, why in bad.items():
        journal(data, {"ev": "refuse", "quad": q, "why": why})
        print(f"REFUSED {q}: {why}")
    quads = [q for q in quads if q not in bad]
    rows = a.rows
    if rows % 512:
        raise SystemExit(
            "--rows must be a multiple of 512 (the COG tile height), else tiles are read twice"
        )
    root_strips = data / "strips"
    total_req = total_bytes = 0
    print(f"{'quad':5} {'strips':>6} {'todo':>5} {'est req':>8} {'level GB':>9}")
    plans = {}
    incomplete: list[str] = []
    for q in quads:
        jobs = ctx_jobs(data, q, rows, root_strips, a.max_strips)
        todo = [j for j in jobs if not j["final"].exists()]
        est_req = len(todo) * REQ_PER_STRIP_EST + (REQ_HEADER_EST if todo else 0)
        est_b = metas[q]["bytes24"] * len(todo) / max(len(jobs), 1) if not a.max_strips else None
        plans[q] = (jobs, todo)
        total_req += est_req
        total_bytes += est_b or 0
        print(f"{q:5} {len(jobs):6} {len(todo):5} {est_req:8} {metas[q]['bytes24'] / 1e9:9.2f}")
    print(
        f"TOTAL estimated: {total_req} requests, {total_bytes / 1e9:.1f} GB (24 m level, by TileByteCounts)"
    )
    if a.dry_run:
        return 0
    runner = Runner(data, min(a.max_conn, 3), a.interrupt_after_s)
    for q in quads:
        jobs, todo = plans[q]
        if not todo:
            print(q, "all strips present")
        else:
            free = shutil.disk_usage(data).free
            if free < 40e9 and not a.max_strips:
                print("less than 40 GB free, stopping")
                return 2
            print(f"{q}: {len(todo)} strips, {runner.max_conn} connection(s)", flush=True)
            runner.run(jobs)
            runner.stop = False
            if runner.interrupted:
                return 3
            if runner.failed:
                print(f"FAILED strips ({runner.failed}): {', '.join(runner.failed_labels)}")
                return 6
        if (data / "STOP").exists():
            print("STOP file found")
            return 0
        if a.max_strips:
            continue
        missing = [j["label"] for j in jobs if not j["final"].exists()]
        if missing:
            journal(data, {"ev": "incomplete", "quad": q, "missing": missing})
            print(
                f"{q} INCOMPLETE, not verified: {len(missing)} strips missing: {', '.join(missing)}"
            )
            incomplete.append(q)
        else:
            v = check_strips(data, q, rows, root_strips / q)
            journal(data, {"ev": "verify", "quad": q, **v})
            print(f"{q} verify rc={v['rc']} {v['out']}")
            if v["rc"] != 0:
                return 4
            if a.to8:
                r = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / "global_basemap_build.py"), "to8",
                     "--quad", q, "--root", str(data), "--delete-16bit"],
                    check=False,
                )  # fmt: skip
                if r.returncode != 0:
                    return 5
    if incomplete:
        print(f"incomplete quads: {', '.join(incomplete)}")
        return 6
    return 0


def cmd_themis(a: argparse.Namespace) -> int:
    data: Path = a.root
    meta = data / "meta" / "themis.json"
    if not meta.exists():
        raise SystemExit("run `stats` first (THEMIS header and layout are checked there)")
    m = json.loads(meta.read_text())
    w, h = m["w"], m["h"]
    url = "/vsicurl/" + m["url"]
    jobs = []
    for i, (y0, hh) in enumerate(strip_plan(a.rows, h)):
        jobs.append({
            "label": f"themis/t{i:03d}", "final": data / "themis" / f"t{i:03d}.tif", "url": url,
            "srcwin": (0, y0, w, hh), "ot": "Byte", "extra_co": ["-co", "PREDICTOR=1"], "oo": [],
        })  # fmt: skip
    if a.max_strips:
        jobs = jobs[: a.max_strips]
    todo = [j for j in jobs if not j["final"].exists()]
    est = len(todo) * max(1, round(w * a.rows / 10e6)) + 5
    print(f"THEMIS {w}x{h}, {len(jobs)} bands of {a.rows} rows, todo {len(todo)}, est. {est} requests "
          f"(~10 MB/request, from the CTX pilot; layout: {m.get('layout')})")  # fmt: skip
    if a.dry_run:
        return 0
    runner = Runner(data, min(a.max_conn, 3), a.interrupt_after_s)
    runner.run(jobs)
    if runner.failed:
        print(f"FAILED strips ({runner.failed}): {', '.join(runner.failed_labels)}")
    return 3 if runner.interrupted else (0 if runner.failed == 0 else 1)


def cmd_summary(a: argparse.Namespace) -> int:
    p = a.root / "journal" / "requests.jsonl"
    if not p.exists():
        print("no journal")
        return 0
    per: dict[str, dict] = {}
    for ln in p.read_text().splitlines():
        r = json.loads(ln)
        if r["ev"] in {"done", "retry", "fail", "abort", "stats"}:
            k = r.get("label", "stats").split("/")[0]
            s = per.setdefault(k, {"requests": 0, "bytes": 0, "strips": 0, "s": 0.0})
            s["requests"] += r.get("requests", 0)
            s["bytes"] += r.get("bytes", 0)
            s["strips"] += r["ev"] == "done"
            s["s"] += r.get("s", 0)
    for k, s in sorted(per.items()):
        print(
            f"{k:8} strips={s['strips']:3} requests={s['requests']:5} {s['bytes'] / 1e9:7.3f} GB {s['s']:.0f}s"
        )
    print("TOTAL", sum(s["requests"] for s in per.values()), "requests,",
          round(sum(s["bytes"] for s in per.values()) / 1e9, 3), "GB")  # fmt: skip
    return 0


def cmd_stats(a: argparse.Namespace) -> int:
    data: Path = a.root
    quads = a.quads or QUADS
    (data / "meta").mkdir(parents=True, exist_ok=True)
    cmd = docker_base(data, None, True) + [IMAGE, "python3", "/job/global_basemap_fetch.py"]
    cmd += ["--in-container", "stats", "--quads", *quads, "--themis" if a.themis else "--no-themis"]
    r = run_docker(cmd)
    n, b = parse_requests(r.stderr)
    journal(data, {"ev": "stats", "quads": quads, "requests": n, "bytes": b, "rc": r.returncode})
    print(r.stdout)
    if r.returncode != 0:
        print(r.stderr[-1500:], file=sys.stderr)
        return r.returncode
    print(f"requests: {n}, bytes in ranges: {b / 1e6:.1f} MB")
    return 0


# ------------------------------------------------------------------------------ in container
def in_container(a: argparse.Namespace) -> int:
    sys.path.insert(0, "/job")
    from osgeo import gdal  # noqa: PLC0415

    gdal.UseExceptions()
    d = Path("/d")
    if a.mode == "verify":
        return c_verify(gdal, d, a)
    return c_stats(gdal, d, a)


def c_verify(gdal, d: Path, a: argparse.Namespace) -> int:  # noqa: ANN001
    sdir = Path(a.strips)
    plan = strip_plan(a.rows, H24)
    tot_h = 0
    for i, (_, h) in enumerate(plan):
        ds = gdal.Open(str(sdir / f"s{i:03d}.tif"))
        if (ds.RasterXSize, ds.RasterYSize) != (W24, h):
            print(f"strip {i}: size {ds.RasterXSize}x{ds.RasterYSize}, expected {W24}x{h}")
            return 1
        b = ds.GetRasterBand(1)
        b.ReadAsArray(0, 0, 512, 8)
        b.ReadAsArray(W24 - 512, h - 8, 512, 8)
        tot_h += ds.RasterYSize
    ok = abs(tot_h - H24) <= 1
    print(f"{a.quad}: {len(plan)} strips, raster {W24}x{tot_h} {'OK' if ok else 'BAD'}")
    return 0 if ok else 1


def c_stats(gdal, d: Path, a: argparse.Namespace) -> int:  # noqa: ANN001
    import numpy as np  # noqa: PLC0415

    gdal.SetConfigOption("GDAL_HTTP_USERAGENT", USER_AGENT)
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
    (d / "meta").mkdir(exist_ok=True)
    (d / "coarse").mkdir(exist_ok=True)
    for q in a.quads:
        url = "/vsicurl/" + URL_CTX.format(q=q)
        ds = gdal.Open(url)
        band = ds.GetRasterBand(1)
        gt = ds.GetGeoTransform()
        srs = ds.GetSpatialRef()
        lon0 = srs.GetProjParm("central_meridian", -999)
        n_ov = band.GetOverviewCount()
        sizes = [(band.GetOverview(i).XSize, band.GetOverview(i).YSize) for i in range(n_ov)]
        ov = band.GetOverview(1)
        bx, by = ov.GetBlockSize()
        nx, ny = math.ceil(ov.XSize / bx), math.ceil(ov.YSize / by)
        tot = empty = 0
        for j in range(ny):
            for i in range(nx):
                s = ov.GetMetadataItem(f"BLOCK_SIZE_{i}_{j}", "TIFF")
                n = int(s) if s else 0
                tot += n
                empty += n == 0
        # coarse overview closest to ~1.5 km (width ~ file width / 256)
        target = ds.RasterXSize / 256
        ci = min(range(n_ov), key=lambda i: abs(math.log(sizes[i][0] / target)))
        co = band.GetOverview(ci)
        arr = co.ReadAsArray()
        nd = band.GetNoDataValue()
        lon_w = lon0 + gt[0] / MDEG
        meta = {
            "quad": q, "url": URL_CTX.format(q=q), "w6": ds.RasterXSize, "h6": ds.RasterYSize,
            "gt": list(gt), "central_meridian": lon0, "dtype": gdal.GetDataTypeName(band.DataType),
            "nodata": nd, "offset": band.GetOffset(), "scale": band.GetScale(),
            "w24": ov.XSize, "h24": ov.YSize, "block24": [bx, by], "tiles24": nx * ny,
            "empty_tiles24": empty, "bytes24": tot,
            "lon_w": lon_w, "lon_e": lon_w + ds.RasterXSize * gt[1] / MDEG,
            "lat_n": gt[3] / MDEG, "lat_s": (gt[3] + ds.RasterYSize * gt[5]) / MDEG,
            "overview_sizes": sizes, "coarse_index": ci, "coarse_size": list(sizes[ci]),
            "compression": ds.GetMetadataItem("COMPRESSION", "IMAGE_STRUCTURE"),
        }  # fmt: skip
        np.savez_compressed(d / "coarse" / f"{q}.npz", a=arr, nodata=nd)
        (d / "meta" / f"{q}.json").write_text(json.dumps(meta, indent=1))
        print(
            q,
            {k: meta[k] for k in ("w24", "h24", "bytes24", "offset", "scale", "lon_w", "lat_n")},
            flush=True,
        )
    if all((d / "meta" / f"{q}.json").exists() for q in QUADS):
        c_tone(d)
    if a.themis:
        c_themis(gdal, d)
    return 0


def c_tone(d: Path) -> None:
    """One tone curve for all quads (ADR-3b): physical p0.5 / p99.5 over the coarse overviews."""
    import numpy as np  # noqa: PLC0415

    samples, per, arrs = [], {}, {}
    for q in QUADS:
        m = json.loads((d / "meta" / f"{q}.json").read_text())
        z = np.load(d / "coarse" / f"{q}.npz")
        a = z["a"].astype(np.float64)
        valid = a != m["nodata"] if m["nodata"] is not None else np.ones(a.shape, bool)
        phys = np.where(valid, m["offset"] + m["scale"] * a, np.nan)
        arrs[q] = phys
        v = phys[valid]
        samples.append(v[::2])
        p = np.percentile(v, [0.5, 5, 50, 95, 99.5])
        per[q] = {"offset": m["offset"], "scale": m["scale"], "valid_frac": float(v.size / a.size),
                  "p0.5": p[0], "p5": p[1], "p50": p[2], "p95": p[3], "p99.5": p[4]}  # fmt: skip
    allv = np.concatenate(samples)
    lo, hi = (float(x) for x in np.percentile(allv, [0.5, 99.5]))
    k = 254.0 / (hi - lo)
    metas = {q: json.loads((d / "meta" / f"{q}.json").read_text()) for q in QUADS}
    seams = []

    def edge(q: str, side: str, px: int) -> np.ndarray:
        a = arrs[q]
        return {"w": a[:, :px], "e": a[:, -px:], "n": a[:px, :], "s": a[-px:, :]}[side]

    for q, m in metas.items():
        w_deg = (m["lon_e"] - m["lon_w"]) / arrs[q].shape[1]
        px = max(2, round(0.25 / w_deg))
        for q2, m2 in metas.items():
            if q2 == q:
                continue
            same_lat = abs(m["lat_n"] - m2["lat_n"]) < 0.01
            if same_lat and abs((m["lon_e"] - m2["lon_w"]) % 360) < 0.01:
                kind, A, B = "east-west", edge(q, "e", px), edge(q2, "w", px)
            elif abs(m["lat_s"] - m2["lat_n"]) < 0.01 and abs(m["lon_w"] - m2["lon_w"]) < 0.01:
                kind, A, B = "north-south", edge(q, "s", px), edge(q2, "n", px)
            else:
                continue
            ma, mb = float(np.nanmedian(A)), float(np.nanmedian(B))
            dd = np.abs(np.nanpercentile(A, 95) - np.nanpercentile(B, 95))
            seams.append({"a": q, "b": q2, "kind": kind, "median_a": ma, "median_b": mb,
                          "median_diff_phys": ma - mb, "median_diff_8bit": abs(ma - mb) * k,
                          "p95_diff_8bit": float(dd) * k})  # fmt: skip
    tone = {
        "version": 1,
        "curve": "v8 = clip(rint(1 + 254*(phys - lo)/(hi - lo)), 1, 255); 0 = no data; phys = offset + scale*raw",
        "lo": lo, "hi": hi, "k_8bit_per_phys": k, "samples": int(allv.size),
        "global": dict(zip(("p0.5", "p5", "p50", "p95", "p99.5"), (float(x) for x in np.percentile(allv, [0.5, 5, 50, 95, 99.5])), strict=True)),
        "per_quad": per, "seams_coarse": seams,
    }  # fmt: skip
    (d / "tone.json").write_text(json.dumps(tone, indent=1, default=float))
    print(f"tone.json: lo={lo:.3f} hi={hi:.3f} seams={len(seams)}")


def c_themis(gdal, d: Path) -> None:  # noqa: ANN001
    try:
        ds = gdal.Open("/vsicurl/" + URL_THEMIS)
    except RuntimeError as e:
        raise SystemExit(f"THEMIS not reachable: {e}") from e
    srs = ds.GetSpatialRef()
    b = ds.GetRasterBand(1)
    bx, by = b.GetBlockSize()
    meta = {
        "url": URL_THEMIS, "w": ds.RasterXSize, "h": ds.RasterYSize, "gt": list(ds.GetGeoTransform()),
        "dtype": gdal.GetDataTypeName(b.DataType), "block": [bx, by], "nodata": b.GetNoDataValue(),
        "compression": ds.GetMetadataItem("COMPRESSION", "IMAGE_STRUCTURE"),
        "interleave": ds.GetMetadataItem("INTERLEAVE", "IMAGE_STRUCTURE"),
        "layout": "tiles" if bx < ds.RasterXSize else "strips", "overviews": b.GetOverviewCount(),
        "srs_proj4": srs.ExportToProj4() if srs is not None else None,
        "central_meridian": srs.GetProjParm("central_meridian", -999.0) if srs is not None else None,
    }  # fmt: skip
    if meta["central_meridian"] != 180.0:
        print(
            "WARNING: THEMIS central meridian is not 180: the build will refuse to tile", flush=True
        )
    (d / "meta" / "themis.json").write_text(json.dumps(meta, indent=1))
    print("THEMIS", meta, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--in-container", dest="mode", nargs="?", const="stats", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")
    for name in ("stats", "fetch", "themis", "summary"):
        p = sub.add_parser(name)
        p.add_argument("--root", type=Path, default=DEFAULT_DATA)
        p.add_argument("--quads", nargs="*")
        p.add_argument("--max-conn", type=int, default=2, choices=[1, 2, 3])
        p.add_argument("--rows", type=int, default=THEMIS_ROWS if name == "themis" else STRIP_ROWS)
        p.add_argument("--max-strips", type=int, default=None)
        p.add_argument("--dry-run", action="store_true")
        p.add_argument(
            "--to8", action="store_true", help="after each quad: convert to 8 bit, delete 16 bit"
        )
        p.add_argument(
            "--interrupt-after-s", type=float, default=None, help="test: kill running strips"
        )
        p.add_argument("--themis", dest="themis", action="store_true", default=True)
        p.add_argument("--no-themis", dest="themis", action="store_false")
    # container-side arguments (second parser keeps the host CLI clean)
    if "--in-container" in sys.argv:
        cp = argparse.ArgumentParser()
        cp.add_argument("--in-container", dest="mode", nargs="?", const="stats")
        cp.add_argument("mode2", nargs="?")
        cp.add_argument("--quads", nargs="*", default=[])
        cp.add_argument("--quad")
        cp.add_argument("--rows", type=int, default=STRIP_ROWS)
        cp.add_argument("--strips")
        cp.add_argument("--themis", dest="themis", action="store_true", default=False)
        cp.add_argument("--no-themis", dest="themis", action="store_false")
        c = cp.parse_args(sys.argv[1:])
        c.mode = c.mode2 or c.mode or "stats"
        return in_container(c)
    a = ap.parse_args()
    if not a.cmd:
        ap.print_help()
        return 1
    a.root = Path(a.root).resolve()
    a.root.mkdir(parents=True, exist_ok=True)
    return {"stats": cmd_stats, "fetch": cmd_fetch, "themis": cmd_themis, "summary": cmd_summary}[
        a.cmd
    ](a)


if __name__ == "__main__":
    raise SystemExit(main())
