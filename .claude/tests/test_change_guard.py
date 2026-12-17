"""Tests of .claude/hooks/change_guard.py on a throwaway git repository."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "change_guard.py"
FILES = {
    ".claude/hooks/zone_guard.py": "x = 1\n",
    ".claude/settings.json": "{}\n",
    ".github/workflows/ci.yml": "name: CI\n",
    "CLAUDE.md": "rules\n",
    "app/main.py": "app = None\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)
    return tmp_path


def hook(event: str, repo: Path, role: str, call: str, tool: str = "Bash") -> dict | None:
    payload = {
        "hook_event_name": event,
        "session_id": "test",
        "tool_use_id": call,
        "tool_name": tool,
        "tool_input": {"command": "some command"},
        "cwd": str(repo),
    }
    if role:
        payload["agent_type"] = role
    out = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    return json.loads(out) if out.strip() else None


def shell_call(repo: Path, role: str, change: dict[str, str], tool: str = "Bash") -> dict | None:
    """Run Pre, apply ``change`` (path -> new text) as the shell would, run Post."""
    call = uuid.uuid4().hex
    assert hook("PreToolUse", repo, role, call, tool) is None
    for rel, text in change.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    return hook("PostToolUse", repo, role, call, tool)


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    "rel",
    [
        ".claude/hooks/zone_guard.py",
        ".claude/tools/new_check.py",
        ".claude/settings.local.json",
        "CLAUDE.md",
        ".github/workflows/ci.yml",
    ],
    ids=["hook", "new-tool", "local-settings", "claude-md", "ci"],
)
def test_sub_agent_change_of_guarded_file_is_blocked_and_logged(
    repo: Path, rel: str, tool: str
) -> None:
    result = shell_call(repo, "backend-dev", {rel: "changed\n"}, tool)
    assert result is not None and result["decision"] == "block"
    assert rel in result["reason"]
    assert rel in (repo / ".claude/handoff/zone-violations.log").read_text()


def test_second_change_of_an_already_modified_file_is_blocked(repo: Path) -> None:
    (repo / "CLAUDE.md").write_text("owner's uncommitted edit\n")
    result = shell_call(repo, "qa-engineer", {"CLAUDE.md": "owner's uncommitted edit, longer\n"})
    assert result is not None and "CLAUDE.md" in result["reason"]


def test_change_inside_own_zone_passes(repo: Path) -> None:
    assert shell_call(repo, "backend-dev", {"app/main.py": "app = 1\n"}) is None


def test_devops_may_change_ci(repo: Path) -> None:
    assert shell_call(repo, "devops", {".github/workflows/ci.yml": "name: CI 2\n"}) is None


def test_handoff_notes_are_not_guarded(repo: Path) -> None:
    assert shell_call(repo, "backend-dev", {".claude/handoff/stage-1-lead.md": "x\n"}) is None


@pytest.mark.parametrize("role", ["reviewer", "security-reviewer", "debugger"])
def test_read_only_role_may_change_nothing(repo: Path, role: str) -> None:
    result = shell_call(repo, role, {"app/notes.md": "findings\n"})
    assert result is not None and "app/notes.md" in result["reason"]


def test_lead_session_is_not_checked(repo: Path) -> None:
    assert shell_call(repo, "", {".claude/hooks/zone_guard.py": "x = 2\n"}) is None


def test_post_without_pre_passes(repo: Path) -> None:
    (repo / "CLAUDE.md").write_text("changed\n")
    assert hook("PostToolUse", repo, "backend-dev", uuid.uuid4().hex) is None
