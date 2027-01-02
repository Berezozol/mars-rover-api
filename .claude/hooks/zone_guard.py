"""PreToolUse hook (Edit|Write|NotebookEdit|Bash|PowerShell): keep sub-agents inside their zones.

ZONES and EXCLUDED below are the source of truth for role write zones (CLAUDE.md points here).

The hook payload carries ``agent_type`` only for tool calls made by a sub-agent; calls from
the lead session (no ``agent_type``) are always allowed. A sub-agent missing from ZONES gets
an empty zone: no writes inside the repository. Shell calls of sub-agents may not mention
``.claude`` or ``CLAUDE.md`` (except to run the read-only tools in READ_ONLY_TOOLS), may not
run in the background, and some roles may not run some commands (ROLE_COMMANDS).
Command text can be disguised; change_guard.py checks the result of shell calls instead.
Fails open on a payload it cannot parse. A violation is denied with a reason that tells the
agent to describe the needed change in its report instead.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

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
        "mcp-server/",
    ),
    "qa-engineer": ("tests/", "scripts/record_fixtures.py", "mcp-server/tests/"),
    "architect": ("docs/ARCHITECTURE.md", "docs/proposals/"),
    "data-engineer": ("docs/DATA-SOURCES.md", "docs/reports/", "scripts/"),
    "designer": ("design/",),
    "devops": ("Dockerfile", ".dockerignore", ".github/", "deploy/"),
    "frontend-dev": ("frontend/",),
    "frontend-qa": ("frontend/tests/", "frontend/e2e/"),
    "tech-writer": ("README.md", "examples/", "mcp-server/README.md"),
    # Built-in agents run without a role file: no writes inside the repository.
    "general-purpose": (),
    # Read-only roles (CLAUDE.md): they change nothing.
    "reviewer": (),
    "security-reviewer": (),
    "debugger": (),
}
# Sub-agents (any role) may not mention these in a shell command: hooks, settings, roles,
# skills, check tools and project rules belong to the lead session.
PROTECTED_IN_SHELL = (".claude", "claude.md")
# ...except to run these read-only tools and to read hand-over notes.
READ_ONLY_TOOLS = re.compile(
    r"(?:uv run (?:--no-project )?(?:--quiet )?)?python "
    r"(?:\./)?\.claude/tools/(?:doc_index|ac_trace|spec_lint)\.py(?=[\s\"']|$)"
    r"|\.claude/handoff/(?![^\s\"']*\.\.)"
)
SHELL_TOOLS = ("Bash", "PowerShell")
NETWORK = r"\b(?:curl|wget|ssh|scp|invoke-webrequest|invoke-restmethod|iwr|irm)\b"
MIGRATE = r"\balembic\s+(?:upgrade|downgrade|stamp)\b"
# Commands a role may not run (regex on the lower-case command), with the reason.
ROLE_COMMANDS: dict[str, tuple[tuple[str, str], ...]] = {
    "debugger": (
        (NETWORK, "no network and no production access"),
        (MIGRATE, "the database is read-only for you"),
    ),
    "reviewer": (
        (r"\bpytest\b.*\s-n\s*(?!2\b)\w", "the lead runs the full test suite once per stage"),
        (MIGRATE, "check migrations by reading them"),
    ),
}
# Paths a role must not write even though a broader prefix of its zone covers them.
EXCLUDED: dict[str, tuple[str, ...]] = {
    "backend-dev": ("mcp-server/tests/", "mcp-server/README.md"),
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


UNC = "<unc>"  # marker: a network or device path the hook cannot place; denied for zoned roles


def _local(path: str) -> str | None:
    """Forward-slash path without a device prefix (//?/ or //./); None for a network path."""
    normal = path.replace("\\", "/")
    if normal.lower().startswith(("//?/unc/", "//./unc/")):
        return None
    if normal.startswith(("//?/", "//./")):
        normal = normal[4:]
    return None if normal.startswith("//") else normal


def relative(path: str, root: str) -> str | None:
    """Path relative to the project root, lower case with forward slashes.

    None if outside the project; ``UNC`` for a network path. Relative paths are taken from
    the root and ``..`` segments are resolved, so ``deploy/../.claude/x`` is ``.claude/x``.
    """
    normal, base = _local(path), _local(root)
    if normal is None:
        return UNC
    if base is None:
        return None
    if not (normal.startswith("/") or (len(normal) > 1 and normal[1] == ":")):
        normal = base.rstrip("/") + "/" + normal
    # realpath may put the device prefix back: strip it again on both sides.
    normal = (_local(os.path.realpath(normal)) or "").lower()
    base = (_local(os.path.realpath(base)) or "").lower().rstrip("/") + "/"
    if not normal.startswith(base):
        return None
    return normal[len(base) :]


def allowed(role: str, rel: str) -> bool:
    # Windows paths are case-insensitive: compare in lower case so FRONTEND/TESTS/ is excluded.
    if any(rel == p.lower() or rel.startswith(p.lower()) for p in EXCLUDED.get(role, ())):
        return False
    return any(rel == p.lower() or rel.startswith(p.lower()) for p in ZONES.get(role, ()))


def shell_problem(role: str, tool_input: dict) -> str | None:
    """Why a sub-agent's shell call is refused, or None."""
    if tool_input.get("run_in_background"):
        return (
            f"{role} may not run commands in the background (CLAUDE.md): every notification "
            "wakes the lead session. Run it in the foreground or leave it to the lead."
        )
    command = re.sub(r"[\\/]+", "/", str(tool_input.get("command") or "")).lower()
    if any(p in READ_ONLY_TOOLS.sub(" ", command) for p in PROTECTED_IN_SHELL):
        return (
            f"{role} may not touch .claude/ or CLAUDE.md from a shell: hooks, settings, roles, "
            "skills, check tools and project rules belong to the lead session. "
            "Describe the change you need in your report instead."
        )
    for pattern, reason in ROLE_COMMANDS.get(role, ()):
        if re.search(pattern, command):
            return f"{role} may not run this command: {reason}. Report what you need instead."
    return None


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
        if payload.get("tool_name") in SHELL_TOOLS:
            problem = shell_problem(role, tool_input) if role else None
            return deny(problem) if problem else 0
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        # The checkout that holds the file (main folder or a git worktree), not the session's
        # cwd: a cwd inside frontend/ would turn frontend/src/x into src/x, and a worktree under
        # .claude/worktrees/ must be judged against its own root.
        root = checkout_root(path) or payload.get("cwd") or ""
    except ValueError:
        return 0
    if not role or not path:
        return 0
    rel = relative(path, root)
    if rel == UNC:
        return deny(f"{role}: network and device paths are not allowed; use a path in the project.")
    if rel is None:
        return 0  # outside the project (scratchpad, notes): not this hook's business
    if allowed(role, rel):
        return 0
    zone = ", ".join(ZONES.get(role, ())) or "nothing inside the repository"
    return deny(
        f"{role} may write only: {zone}. '{rel}' belongs to another role "
        "(see .claude/hooks/zone_guard.py). "
        "Describe the change you need in your report instead."
    )


if __name__ == "__main__":
    sys.exit(main())
