"""Runs the deploy shell scripts under bash with stub commands in front of PATH.

Works on the CI runner (Linux) and on Windows with Git Bash. The stubs are shell scripts written
into a temporary directory; the PATH is extended inside bash, so that the Windows path format
never has to be converted by hand.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY_VPS = Path(__file__).resolve().parents[1] / "deploy" / "vps"


def _find_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    # Never the bare name "bash": on Windows it can resolve to the WSL launcher in System32.
    git = shutil.which("git")
    if git is None:
        return None
    for root in Path(git).resolve().parents:
        candidate = root / "usr" / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


BASH = _find_bash()

requires_bash = pytest.mark.skipif(BASH is None, reason="bash (Git Bash on Windows) not found")


def write_script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("#!/usr/bin/env bash\n" + body.strip() + "\n").encode())
    path.chmod(0o755)


def _command(script: Path, args: list[str]) -> list[str]:
    assert BASH is not None
    wrapper = (
        'd="$STUB_DIR"; '
        'if command -v cygpath >/dev/null 2>&1; then d="$(cygpath -u "$d")"; fi; '
        'export PATH="$d:/usr/bin:/bin:$PATH"; exec "$BASH" "$@"'
    )
    return [BASH, "-c", wrapper, "wrapper", script.as_posix(), *args]


def run_script(
    script: Path, args: list[str], *, stubs: Path, env: dict[str, str], timeout: float = 90
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _command(script, args),
        env={**os.environ, **env, "STUB_DIR": stubs.as_posix()},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def start_script(
    script: Path, args: list[str], *, stubs: Path, env: dict[str, str], output: Path
) -> subprocess.Popen[bytes]:
    """The script in its own session (to be signalled while it runs); output goes to a file."""
    with output.open("wb") as handle:
        return subprocess.Popen(
            _command(script, args),
            env={**os.environ, **env, "STUB_DIR": stubs.as_posix()},
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
