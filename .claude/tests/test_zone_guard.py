"""Tests of .claude/hooks/zone_guard.py: the hook is run as Claude Code runs it (JSON on stdin)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / ".claude" / "hooks" / "zone_guard.py"


def run(payload: dict) -> str | None:
    """Deny reason, or None when the call is allowed."""
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"cwd": str(ROOT), **payload}),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def edit(role: str, rel: str) -> str | None:
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / rel)}}
    return run({"agent_type": role, **payload} if role else payload)


def shell(role: str, command: str, tool: str = "Bash", **extra: object) -> str | None:
    payload = {"tool_name": tool, "tool_input": {"command": command, **extra}}
    return run({"agent_type": role, **payload} if role else payload)


@pytest.mark.parametrize(
    ("role", "rel"),
    [
        ("backend-dev", "app/main.py"),
        ("qa-engineer", "tests/api/test_x.py"),
        ("frontend-dev", "frontend/src/App.tsx"),
        ("frontend-qa", "frontend/e2e/home.spec.ts"),
        ("devops", ".github/workflows/ci.yml"),
        ("", ".claude/hooks/zone_guard.py"),  # the lead session
    ],
    ids=["backend-app", "qa-tests", "frontend-src", "fqa-e2e", "devops-ci", "lead-hooks"],
)
def test_edit_inside_zone_is_allowed(role: str, rel: str) -> None:
    assert edit(role, rel) is None


@pytest.mark.parametrize(
    ("role", "rel"),
    [
        ("backend-dev", "tests/api/test_x.py"),
        ("backend-dev", ".claude/tools/ac_trace.py"),
        ("frontend-dev", "frontend/tests/app.test.tsx"),
        ("frontend-dev", "FRONTEND/E2E/home.spec.ts"),
        ("architect", "docs/API.md"),
        ("devops", ".claude/settings.json"),
        ("general-purpose", "app/main.py"),
        ("reviewer", "app/main.py"),
        ("statusline-setup", "CLAUDE.md"),  # a sub-agent without a zone: fail closed
        ("backend-dev", "deploy/../.claude/hooks/zone_guard.py"),
    ],
    ids=[
        "backend-tests",
        "backend-tools",
        "frontend-tests",
        "frontend-e2e-upper",
        "architect-contract",
        "devops-settings",
        "general-purpose",
        "reviewer",
        "unknown-role",
        "dotdot",
    ],
)
def test_edit_outside_zone_is_denied(role: str, rel: str) -> None:
    assert edit(role, rel)


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    "command",
    [
        "cd .claude && sed -i s/a/b/ hooks/zone_guard.py",
        "echo x > .claude/tools/ac_trace.py",
        r"Set-Content .claude\settings.local.json '{}'",
        "echo x >> CLAUDE.md",
        "cat .claude/handoff/../hooks/zone_guard.py",
        "uv run --no-project python .claude/tools/doc_index.py/../../hooks/zone_guard.py",
        "uv run --no-project python .claude/tools/doc_index.py docs/API.md; rm .claude/x",
    ],
    ids=["cd", "tools", "local-settings", "claude-md", "handoff-dotdot", "tool-dotdot", "chain"],
)
def test_shell_of_sub_agent_may_not_touch_dot_claude(tool: str, command: str) -> None:
    assert shell("backend-dev", command, tool)


@pytest.mark.parametrize(
    "command",
    [
        "uv run --no-project python .claude/tools/doc_index.py docs/API.md --grep photos",
        "uv run --no-project python .claude/tools/ac_trace.py docs/proposals/x.md",
        "uv run pytest -q --tb=line tests/api/test_x.py",
    ],
    ids=["doc-index", "ac-trace", "pytest"],
)
def test_shell_read_only_tools_are_allowed(command: str) -> None:
    assert shell("backend-dev", command) is None


def test_lead_shell_is_not_checked() -> None:
    assert shell("", "echo x > .claude/hooks/zone_guard.py", run_in_background=True) is None


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_sub_agent_may_not_run_in_background(tool: str) -> None:
    assert "background" in (
        shell("qa-engineer", "uv run pytest", tool, run_in_background=True) or ""
    )


@pytest.mark.parametrize(
    ("role", "command"),
    [
        ("debugger", "curl https://example.org"),
        ("debugger", "Invoke-WebRequest https://example.org"),
        ("debugger", "uv run alembic upgrade head"),
        ("reviewer", "uv run pytest -q -n 12"),
        ("reviewer", "uv run alembic downgrade -1"),
    ],
    ids=[
        "debugger-curl",
        "debugger-iwr",
        "debugger-migrate",
        "reviewer-full-pytest",
        "reviewer-migrate",
    ],
)
def test_role_commands_are_denied(role: str, command: str) -> None:
    assert shell(role, command)


@pytest.mark.parametrize(
    ("role", "command"),
    [
        ("reviewer", "uv run pytest -q --tb=line tests/api/test_photos.py"),
        ("debugger", "uv run alembic current"),
        ("security-reviewer", "curl -sI http://127.0.0.1:8000/health"),
    ],
    ids=["reviewer-own-tests", "debugger-alembic-current", "security-curl"],
)
def test_other_role_commands_are_allowed(role: str, command: str) -> None:
    assert shell(role, command) is None


def test_unparsable_payload_is_allowed() -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0
    assert not result.stdout.strip()
