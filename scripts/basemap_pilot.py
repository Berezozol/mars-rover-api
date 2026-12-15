"""Host wrapper for the global-basemap pilot job (GDAL in Docker).

    uv run --no-project python scripts/basemap_pilot.py <mode> [args]

Modes that need the network: nbytes, window6 (everything else runs with --network none).
See scripts/basemap_pilot_job.py for the mode list.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE = (
    "ghcr.io/osgeo/gdal:ubuntu-small-3.12.1"
    "@sha256:398748c845f3bbdc44080818ef044b6067875c0b308cc2666acc7732b86284b9"
)
NET = {"nbytes", "window6"}


def main() -> int:
    mode = sys.argv[1]
    cmd = ["docker", "run", "--rm"]
    if mode not in NET:
        cmd += ["--network", "none"]
    cmd += [
        "-v", f"{ROOT / 'data' / 'basemap' / 'pilot'}:/p",
        "-v", f"{ROOT / 'data' / 'basemap' / 'src'}:/src:ro",
        "-v", f"{ROOT / 'scripts'}:/job:ro",
        "-v", f"{ROOT / 'docs' / 'reports' / 'img'}:/img",
        IMAGE, "python3", "/job/basemap_pilot_job.py", *sys.argv[1:],
    ]  # fmt: skip
    return subprocess.run(cmd, env=dict(os.environ, MSYS_NO_PATHCONV="1")).returncode


if __name__ == "__main__":
    raise SystemExit(main())
