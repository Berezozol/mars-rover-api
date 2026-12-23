# ruff: noqa: E501
"""Build, verify and archive the HiRISE basemap tile pyramid (run 2).

Run with: uv run --no-project python scripts/basemap_build.py <action> [options]

Actions
  build     (--profile v1|v2, --feather-px N, --stage all|clean|z57|z8|z04|manifest, --part k/n) warp + cut tiles for --rover (curiosity | perseverance | all), write
            tiles/{rover}.json and tiles/v<N>/SHA256SUMS (paths relative to v<N>/)
  verify    description vs files vs SHA256SUMS (AC-1, AC-4 numbers)
  ac2       2000 random points within 1 km of traverse vertices (AC-2) + uncovered stretches
  ac3       crops of the z7 tiles around 5 stops per rover with and without the route (AC-3)
  seam      TRN/MSR overlap: bounds and phase-correlation shifts of patches (Jezero)
  info      gdal facts of the source files
  archive   data/basemap/out/tiles-v<N>.tar (tiles/v<N>/..., tiles/<rover>.json)
  repro     AC-5: rebuild into a second directory and compare SHA256SUMS and descriptions

GDAL runs only inside the pinned image: ``docker run --rm --network none``; the sources are
mounted read-only. Output goes to data/basemap/out (override with --out).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data" / "basemap"
IMAGE = "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
ROVERS = ["curiosity", "perseverance"]


def _container_user() -> str:
    """Non-root uid:gid for the container: the host user on POSIX, 1000:1000 on Docker Desktop."""
    if hasattr(os, "getuid"):
        return f"{os.getuid()}:{os.getgid()}"
    return "1000:1000"


def docker_job(
    args: list[str], out: Path, env: dict[str, str] | None = None, job: str = "basemap_gdal_job.py"
) -> int:
    for d in (BASE / "work", out, BASE / "check"):
        d.mkdir(parents=True, exist_ok=True)
    cmd = [
        "docker", "run", "--rm", "--network", "none",
        "--user", _container_user(), "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "512", "--memory", "12g",
    ]  # fmt: skip
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [
        "-v", f"{BASE / 'src'}:/src:ro",
        "-v", f"{ROOT / 'data' / 'locations'}:/loc:ro",
        "-v", f"{ROOT / 'scripts'}:/job:ro",
        "-v", f"{BASE / 'work'}:/work",
        "-v", f"{out}:/out",
        "-v", f"{BASE / 'check'}:/check",
        IMAGE, "python3", f"/job/{job}", *args,
    ]  # fmt: skip
    return subprocess.run(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1"), check=False).returncode


def _manifest_for(out: Path, version: int, rover: str) -> Path:
    """Description of ``rover`` for v<N>: tiles/<rover>.json or, for --no-current, v<N>/.manifests/."""
    for cand in (
        out / "tiles" / f"{rover}.json",
        out / "tiles" / f"v{version}" / ".manifests" / f"{rover}.json",
    ):
        if cand.is_file() and not cand.is_symlink():
            try:
                base = json.loads(cand.read_text(encoding="utf-8")).get("base")
            except ValueError:
                raise SystemExit(f"{cand}: not valid JSON") from None
            if base == f"v{version}/{rover}":
                return cand
    raise SystemExit(
        f"rover {rover} is in v{version}/ but has no description with base v{version}/{rover}"
    )


def write_archive(out: Path, version: int) -> Path:
    """Deterministic tar: sorted names, mtime 0, owner 0; layout tiles/v<N>/... + tiles/<rover>.json.

    Only regular files and directories; anything else fails. A description goes in only when its
    ``base`` is v<N>/<rover>; every rover directory in v<N>/ must have one.
    """
    root = out / "tiles" / f"v{version}"
    target = out / f"tiles-v{version}.tar"
    if not root.is_dir() or root.is_symlink():
        raise SystemExit(f"{root}: no such directory")
    entries: dict[str, Path | None] = {}  # archive name -> source file (None = directory)
    rovers = []
    for p in sorted(root.rglob("*")):
        rel_v = p.relative_to(root)
        if ".manifests" in rel_v.parts:
            continue
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise SystemExit(f"not a regular file or directory in output: {p}")
        if len(rel_v.parts) == 1 and p.is_dir():
            rovers.append(p.name)
        entries[p.relative_to(out).as_posix()] = p if p.is_file() else None
    entries[f"tiles/v{version}"] = None
    if not rovers:
        raise SystemExit(f"{root}: no rover directories")
    for rover in rovers:
        entries[f"tiles/{rover}.json"] = _manifest_for(out, version, rover)
    with tarfile.open(target, "w", format=tarfile.GNU_FORMAT) as tf:
        for rel in sorted(entries, key=lambda r: PurePosixPath(r).parts):
            src = entries[rel]
            ti = tarfile.TarInfo(rel)
            ti.mtime = 0
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            if src is None:
                ti.type = tarfile.DIRTYPE
                ti.mode = 0o755
                tf.addfile(ti)
            else:
                data = src.read_bytes()
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))
    return target


def tree_sums(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        "action",
        choices=["build", "verify", "ac2", "ac3", "seam", "info", "archive", "repro", "msrcheck"],
    )
    ap.add_argument("--rover", default="all", choices=[*ROVERS, "all"])
    ap.add_argument("--version", type=int, default=1)
    ap.add_argument("--quality", type=int, default=70)
    ap.add_argument("--built", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    ap.add_argument("--out", type=Path, default=BASE / "out")
    ap.add_argument("--no-current", action="store_true", help="do not touch tiles/<rover>.json")
    ap.add_argument(
        "--profile",
        default="v1",
        choices=["v1", "v2"],
        help="v1: z0-z7, corridor +-1 km (default, reproduces v1); v2: full footprint z0-z7 + z8 in the corridor",
    )
    ap.add_argument(
        "--stage",
        default="all",
        choices=["all", "clean", "z57", "z8", "z04", "manifest"],
        help="build in pieces (each docker run stays under 10 minutes): clean, z57, z8, z04, manifest",
    )
    ap.add_argument(
        "--feather-px",
        type=float,
        default=None,
        help="alpha ramp (px of the level) inward from the edge of valid source data; default 8 for --version 5, else 0 (v2 behaviour)",
    )
    ap.add_argument("--part", default="0/1", help="k/n: k-th block of n chunks (z57, z8)")
    ap.add_argument("--use-msr", default="1", choices=["0", "1"])
    ap.add_argument("--vrt-order", default="msr_then_trn", choices=["msr_then_trn", "trn_then_msr"])
    ap.add_argument("--half-px", type=int, default=240)
    ap.add_argument("--at", nargs="*", default=[], help="extra ac3 windows rover:lon:lat")
    args = ap.parse_args()
    rovers = ROVERS if args.rover == "all" else [args.rover]
    out: Path = args.out.resolve()
    feather = (
        args.feather_px if args.feather_px is not None else (8.0 if args.version == 5 else 0.0)
    )
    if args.action in ("build", "repro") and feather > 0 and args.profile != "v2":
        raise SystemExit("--feather-px needs --profile v2")
    env = {"USE_MSR": args.use_msr, "VRT_ORDER": args.vrt_order, "BASEMAP_PROFILE": args.profile}
    v = str(args.version)

    if args.action == "build":
        for r in rovers:
            cmd = [
                "build",
                "--rover",
                r,
                "--version",
                v,
                "--quality",
                str(args.quality),
                "--built",
                args.built,
                "--stage",
                args.stage,
                "--part",
                args.part,
                "--feather-px",
                str(feather),
            ]
            if args.no_current:
                cmd.append("--no-current")
            rc = docker_job(cmd, out, env)
            if rc:
                return rc
        if args.stage not in ("all", "manifest"):
            return 0
        return docker_job(["sums", "--version", v], out, env)
    if args.action in ("verify", "ac2", "ac3"):
        extra = ["--half-px", str(args.half_px), "--at", *args.at] if args.action == "ac3" else []
        return docker_job([args.action, "--rovers", *rovers, "--version", v, *extra], out, env)
    if args.action == "seam":
        return docker_job(["seam"], out, env)
    if args.action == "info":
        return docker_job(
            ["info", "/src/gale_color_cog.tif", "/src/jezero_trn_soc006.tif"] + sorted(
                p.replace(str(BASE / "src"), "/src").replace("\\", "/")
                for p in map(str, (BASE / "src" / "msr").rglob("*.tif"))
            ),
            out, env,
        )  # fmt: skip
    if args.action == "msrcheck":
        return docker_job(args.at, out, env, job="basemap_msr_check.py")  # --at = sols
    if args.action == "archive":
        t = write_archive(out, args.version)
        print(f"{t} ({t.stat().st_size / 1e6:.1f} MB)")
        return 0
    if args.action == "repro":
        second = BASE / "out-repro"
        shutil.rmtree(second, ignore_errors=True)
        for r in rovers:
            rc = docker_job(
                [
                    "build",
                    "--rover",
                    r,
                    "--version",
                    v,
                    "--quality",
                    str(args.quality),
                    "--built",
                    args.built,
                    "--feather-px",
                    str(feather),
                ],
                second,
                env,
            )
            if rc:
                return rc
        docker_job(["sums", "--version", v], second, env)
        a, b = tree_sums(out / "tiles"), tree_sums(second / "tiles")

        def mine(k: str) -> bool:
            return any(k.startswith(f"v{v}/{r}/") or k == f"{r}.json" for r in rovers)

        keys = {k for k in a if mine(k)}
        same = keys == {k for k in b if mine(k)} and all(a[k] == b[k] for k in keys)
        # SHA256SUMS lists both rovers in the main tree: compare the lines of the rebuilt rovers
        sa = {x for x in (out / "tiles" / f"v{v}" / "SHA256SUMS").read_text().splitlines()}
        sb = {x for x in (second / "tiles" / f"v{v}" / "SHA256SUMS").read_text().splitlines()}
        same = same and sb <= sa
        print(f"files compared: {len(keys)}; identical: {same}")
        shutil.rmtree(second, ignore_errors=True)
        return 0 if same else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
