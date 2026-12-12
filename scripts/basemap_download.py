"""Download the HiRISE source mosaics for the basemap (run 2), resumable.

Run with: uv run --no-project --with httpx python scripts/basemap_download.py [--max-seconds N]

One file at a time, sequential, one connection: 1 HEAD, then GET with ``Range: bytes=<have>-``
into ``<name>.part``; the part file is renamed only when its length equals the HEAD length.
Re-run until every file reports "complete". ``--max-seconds`` stops a run cleanly (default 540,
to fit a 10-minute command timeout); the next run resumes where it stopped.
When all files are complete: SHA256SUMS is written to data/basemap/src/ and the MSR zip is
unpacked into data/basemap/src/msr/ (member names are validated: no absolute paths, no "..", no
backslashes; every member is extracted as a regular file).
Requests and bytes are appended to data/basemap/src/requests.log (no personal data, generic UA).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "basemap" / "src"
UA = "Mozilla/5.0 (compatible; mars-data-recon/1.0)"

S3 = "https://asc-pds-services.s3.us-west-2.amazonaws.com"
FILES = [
    (
        "gale_color_cog.tif",
        f"{S3}/mosaic/Mars/MSL/MSL_Gale_HiRISE-LRGB_78quads_sharp_cog.tif",
        1_030_625_379,
    ),
    (
        "jezero_trn_soc006.tif",
        "https://planetarymaps.usgs.gov/mosaic/mars2020_trn/HiRISE/"
        "JEZ_hirise_soc_006_orthoMosaic_25cm_Eqc_latTs0_lon0_first.tif",
        7_358_523_457,
    ),
    (
        "msr_soc003_mosaics.zip",
        f"{S3}/mosaic/Mars/MSR_TRN_HiRISE_soc_003_USGS_release_aug2024/"
        "MSR_TRN_HiRISE_soc_003_USGS_release_aug2024_mosaics.zip",
        5_468_062_403,
    ),
]
CHUNK = 1 << 20


def log(msg: str) -> None:
    line = f"{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}"
    print(line, flush=True)
    with (SRC / "requests.log").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def fetch(client: httpx.Client, name: str, url: str, expect: int, deadline: float) -> bool:
    """Return True when the file is complete."""
    final = SRC / name
    part = SRC / (name + ".part")
    if final.exists():
        if final.stat().st_size == expect:
            return True
        raise SystemExit(
            f"{name}: existing file has size {final.stat().st_size}, expected {expect}"
        )
    head = client.head(url, follow_redirects=True)
    size = int(head.headers.get("content-length", -1))
    log(f"HEAD {url} -> {head.status_code} length={size} host={head.url.host}")
    if head.status_code != 200 or size != expect:
        raise SystemExit(
            f"{name}: HEAD status {head.status_code}, length {size}, expected {expect}"
        )
    if head.headers.get("accept-ranges", "").lower() != "bytes":
        log(f"{name}: no Accept-Ranges, resume may not work")
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        raise SystemExit(f"{name}: part file longer than source")
    if have < size:
        # Resolve the redirect once through HEAD's final URL (S3 for USGS).
        target = str(head.url)
        t0 = time.monotonic()
        got = 0
        with client.stream("GET", target, headers={"Range": f"bytes={have}-"}) as r:
            log(f"GET {target} Range: bytes={have}- -> {r.status_code} host={r.url.host}")
            if have and r.status_code != 206:
                raise SystemExit(f"{name}: server ignored Range ({r.status_code})")
            if r.status_code not in (200, 206):
                raise SystemExit(f"{name}: GET status {r.status_code}")
            if r.status_code == 206:
                cr = r.headers.get("content-range", "")
                if not cr.startswith(f"bytes {have}-") or not cr.endswith(f"/{size}"):
                    raise SystemExit(
                        f"{name}: Content-Range {cr!r} does not match offset {have}/{size}"
                    )
            mode = "ab" if r.status_code == 206 else "wb"
            with part.open(mode) as fh:
                for chunk in r.iter_bytes(CHUNK):
                    fh.write(chunk)
                    got += len(chunk)
                    if time.monotonic() > deadline:
                        break
        dt = max(time.monotonic() - t0, 0.001)
        log(f"{name}: +{got / 1e6:.1f} MB in {dt:.0f} s ({got / 1e6 / dt:.1f} MB/s)")
    have = part.stat().st_size
    log(f"{name}: {have}/{size} bytes ({have / size:.1%})")
    if have == size:
        part.rename(final)
        return True
    return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK * 8):
            h.update(chunk)
    return h.hexdigest()


def unpack_msr() -> None:
    zpath = SRC / "msr_soc003_mosaics.zip"
    out = SRC / "msr"
    out.mkdir(exist_ok=True)
    with zipfile.ZipFile(zpath) as zf:
        for info in zf.infolist():
            n = info.filename
            if n.startswith("/") or ".." in Path(n).parts or "\\" in n:
                raise SystemExit(f"unsafe zip member: {n}")
            if info.is_dir():
                continue
            target = out / n
            if target.exists() and target.stat().st_size == info.file_size:
                continue
            log(f"unzip {n} ({info.file_size} B)")
            zf.extract(info, out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-seconds", type=int, default=540)
    args = ap.parse_args()
    SRC.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.max_seconds
    done = True
    timeout = httpx.Timeout(30.0, read=60.0)
    with httpx.Client(headers={"User-Agent": UA}, timeout=timeout) as client:
        for name, url, expect in FILES:
            try:
                ok = fetch(client, name, url, expect, deadline)
            except httpx.HTTPError as exc:
                log(f"{name}: network error {exc!r}; re-run to resume")
                sys.exit(2)
            if not ok:
                done = False
                break  # one file at a time; this run's time is spent
    if not done:
        print("INCOMPLETE: run again")
        sys.exit(1)
    unpack_msr()
    sums = []
    for p in sorted(SRC.rglob("*")):
        if p.is_file() and p.suffix in (".tif", ".zip", ".txt", ".lbl", ".xml", ".md", ".pdf"):
            sums.append(f"{sha256_file(p)}  {p.relative_to(SRC).as_posix()}")
    (SRC / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    print("COMPLETE: SHA256SUMS written")


if __name__ == "__main__":
    main()
