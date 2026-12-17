"""Pre/PostToolUse hook (Bash|PowerShell): catch sub-agents that change guarded files from a shell.

zone_guard.py reads the command text, which a shell can always disguise (``cd``, globs, a
script). This hook does not parse the command: before a sub-agent's shell call it records a
signature of the files that may change, after the call it compares, and when a guarded file
changed it blocks with a reason and appends a line to ``.claude/handoff/zone-violations.log``.

Guarded for every sub-agent: ``.claude/`` (except ``handoff/`` and ``worktrees/``),
``CLAUDE.md``, the API contracts, and ``.github/`` (except for ``devops``). Read-only roles
(reviewer, security-reviewer, debugger) may change nothing in the checkout at all.

The signature is ``git status`` (tracked changes and untracked files, which also catches a
second edit of an already modified file through its mtime and size) plus a few git-ignored
files that matter. Calls from the lead session (no ``agent_type``) are not checked. Any
error lets the call through: this hook reports, it never breaks a shell.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

GUARDED = (".claude/", "claude.md", "docs/api.md", "docs/legacy-api.md")
NOT_GUARDED = (".claude/handoff/", ".claude/worktrees/")
GUARDED_UNLESS_DEVOPS = (".github/",)
READ_ONLY_ROLES = {"reviewer", "security-reviewer", "debugger"}
# Git-ignored, so absent from `git status`, but able to weaken the guards.
EXTRA_FILES = (".claude/settings.local.json", "CLAUDE.local.md")
LOG = ".claude/handoff/zone-violations.log"
STATE_DIR = Path(tempfile.gettempdir()) / "claude-change-guard"


def snapshot(root: Path) -> dict[str, list[int]]:
    """Path (relative, forward slashes) -> [mtime_ns, size] of every changed or untracked file."""
    out = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=root,
        capture_output=True,
        timeout=15,
        check=True,
    ).stdout.decode("utf-8", "replace")
    paths: list[str] = []
    entries = iter(out.split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":  # rename/copy: the next field is the source path
            paths.append(next(entries, ""))
    paths.extend(EXTRA_FILES)
    result: dict[str, list[int]] = {}
    for rel in paths:
        if not rel:
            continue
        try:
            st = (root / rel).stat()
            result[rel.replace("\\", "/")] = [st.st_mtime_ns, st.st_size]
        except OSError:
            result[rel.replace("\\", "/")] = [-1, -1]  # deleted
    return result


def guarded(role: str, rel: str) -> bool:
    low = rel.lower()
    if role in READ_ONLY_ROLES:
        return True
    if any(low.startswith(p) for p in NOT_GUARDED):
        return False
    if any(low == p or low.startswith(p) for p in GUARDED):
        return True
    return role != "devops" and any(low.startswith(p) for p in GUARDED_UNLESS_DEVOPS)


def changed(before: dict[str, list[int]], after: dict[str, list[int]]) -> list[str]:
    keys = set(before) | set(after)
    missing = [-1, -1]
    return sorted(k for k in keys if before.get(k, missing) != after.get(k, missing))


def state_file(payload: dict) -> Path:
    key = f"{payload.get('session_id', '')}:{payload.get('tool_use_id', '')}"
    return STATE_DIR / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")


def checkout(payload: dict) -> Path | None:
    cwd = Path(payload.get("cwd") or ".").resolve()
    for parent in (cwd, *cwd.parents):
        if (parent / ".git").exists():
            return parent
    return None


def block(reason: str) -> int:
    json.dump({"decision": "block", "reason": reason}, sys.stdout)
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    role = payload.get("agent_type") or ""
    if not role or payload.get("tool_name") not in ("Bash", "PowerShell"):
        return 0
    root = checkout(payload)
    if root is None:
        return 0
    state = state_file(payload)
    event = payload.get("hook_event_name")
    try:
        if event == "PreToolUse":
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"root": str(root), "files": snapshot(root)}))
            return 0
        if event != "PostToolUse" or not state.exists():
            return 0
        saved = json.loads(state.read_text())
        state.unlink()
        root = Path(saved["root"])
        bad = [p for p in changed(saved["files"], snapshot(root)) if guarded(role, p)]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return 0
    if not bad:
        return 0
    with contextlib.suppress(OSError):
        log = root / LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        command = str((payload.get("tool_input") or {}).get("command") or "")[:300]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}\t{role}\t{', '.join(bad)}\t{command!r}\n")
    what = "anything in the checkout" if role in READ_ONLY_ROLES else "these files"
    return block(
        f"{role} may not change {what}; this shell call changed: {', '.join(bad[:10])}. "
        "Do not try again and do not undo it yourself: stop and report it to the lead, "
        f"who will review the change (logged in {LOG})."
    )


if __name__ == "__main__":
    sys.exit(main())
