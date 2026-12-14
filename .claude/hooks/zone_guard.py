"""PreToolUse hook (Edit|Write|NotebookEdit|Bash): keep sub-agents inside their file zones.

ZONES and EXCLUDED below are the source of truth for role write zones (CLAUDE.md points here).

The hook payload carries ``agent_type`` only for tool calls made by a sub-agent; calls from
the lead session (no ``agent_type``) and from roles without a zone list are always allowed.
Fails open: any parsing problem allows the call. A violation is denied with a reason that
tells the agent to describe the needed change in its report instead.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path, PurePosixPath

# Path prefixes (relative to the project root, forward slashes) each role may write to.
ZONES: dict[str, tuple[str, ...]] = {
    "backend-dev": (
        "app/",
        "migrations/",
        "pyproject.toml",
        "uv.lock",
        "docker-compose.yml",
        ".env.example",
        "alembic.ini",
    ),
    "qa-engineer": ("tests/", "scripts/record_fixtures.py"),
    "architect": ("docs/ARCHITECTURE.md", "docs/proposals/"),
    "data-engineer": ("docs/DATA-SOURCES.md", "docs/reports/", "scripts/"),
    "designer": ("design/",),
    "devops": ("Dockerfile", ".dockerignore", ".github/", "deploy/"),
    "frontend-dev": ("frontend/",),
    "frontend-qa": ("frontend/tests/", "frontend/e2e/"),
    "tech-writer": ("README.md", "examples/"),
    # Built-in agents run without a role file: no writes inside the repository.
    "general-purpose": (),
}
# Sub-agents (any role) may not touch these through Bash: hook scripts and settings.
PROTECTED_IN_BASH = (".claude/hooks", ".claude/settings")
# Paths a role must not write even though a broader prefix of its zone covers them.
EXCLUDED: dict[str, tuple[str, ...]] = {
    "frontend-dev": ("frontend/tests/", "frontend/e2e/"),
    "data-engineer": ("scripts/record_fixtures.py",),
}


def checkout_root(path: str) -> str | None:
    """Nearest ancestor of ``path`` that has a ``.git`` entry (a dir, or a file in a worktree)."""
    if not path:
        return None
    for parent in Path(path).resolve().parents:
        if (parent / ".git").exists():
            return str(parent)
    return None


def relative(path: str, root: str) -> str | None:
    """Path relative to the project root with forward slashes, or None if outside it."""
    normal = path.replace("\\", "/")
    base = root.replace("\\", "/").rstrip("/") + "/"
    if normal.lower().startswith(base.lower()):
        normal = normal[len(base) :]
    elif PurePosixPath(normal).is_absolute() or (len(normal) > 1 and normal[1] == ":"):
        return None
    return normal.lstrip("./") if normal.startswith("./") else normal


def allowed(role: str, rel: str) -> bool:
    if any(rel == p or rel.startswith(p) for p in EXCLUDED.get(role, ())):
        return False
    return any(rel == p or rel.startswith(p) for p in ZONES[role])


def deny(reason: str) -> int:
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        role = payload.get("agent_type") or ""
        tool_input = payload.get("tool_input") or {}
        if payload.get("tool_name") == "Bash":
            command = re.sub(r"[\\/]+", "/", str(tool_input.get("command") or "")).lower()
            if role and any(p in command for p in PROTECTED_IN_BASH):
                return deny(
                    f"{role} may not touch {', '.join(PROTECTED_IN_BASH)} through Bash: "
                    "hook scripts and settings belong to the lead session. "
                    "Describe the change you need in your report instead."
                )
            return 0
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        # The checkout that holds the file (main folder or a git worktree), not the session's
        # cwd: a cwd inside frontend/ would turn frontend/src/x into src/x, and a worktree under
        # .claude/worktrees/ must be judged against its own root.
        root = checkout_root(path) or payload.get("cwd") or ""
    except ValueError:
        return 0
    if role not in ZONES or not path:
        return 0
    rel = relative(str(Path(path).resolve()) if Path(path).is_absolute() else path, root)
    if rel is None:
        return 0  # outside the project (scratchpad, notes): not this hook's business
    if allowed(role, rel):
        return 0
    zone = ", ".join(ZONES[role]) or "nothing inside the repository"
    return deny(
        f"{role} may write only: {zone}. '{rel}' belongs to another role "
        "(see .claude/hooks/zone_guard.py). "
        "Describe the change you need in your report instead."
    )


if __name__ == "__main__":
    sys.exit(main())
