"""Weekly release (docs/proposals/weekly-release.md, AC-1...AC-9, AC-11...AC-16).

The real deploy/vps/weekly-release.sh runs under bash against a real temporary git repository
(bare origin, author clone, server clone). `docker`, `curl`, `df` and the clone's `update.sh` /
`publish-frontend.sh` are stubs (tests/helpers/fake_vps.py) that log their calls. No database.
On Windows there is no flock(1): it is stubbed, and the tests of real locking are skipped; so is
the test that stops the script with SIGTERM.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests._deploy import (
    DEPLOY_VPS,
    requires_bash,
    run_script,
    start_script,
    write_script,
)

pytestmark = [pytest.mark.integration, requires_bash]

SCRIPT = DEPLOY_VPS / "weekly-release.sh"
FAKE = Path(__file__).resolve().parents[1] / "helpers" / "fake_vps.py"
HAS_FLOCK = os.name != "nt" and shutil.which("flock") is not None
requires_flock = pytest.mark.skipif(not HAS_FLOCK, reason="needs a real flock(1)")
requires_proc = pytest.mark.skipif(
    os.name == "nt" or not Path("/proc/self/stat").exists(), reason="needs POSIX signals and /proc"
)

CI_JOBS = ("Lint, migrations, tests", "Frontend", "Docker build")
GREEN = ("completed", "success")
RED = ("completed", "failure")
SKIP_FILE = ".weekly-release-skip"
TELEGRAM_LIMIT = 4096
# Short enough for the test, long enough for a slow Windows runner to reach the hang.
UPDATE_LIMIT = "8"
SMOKE_LIMIT = "5"
# The stubs hang for 60 s (fake_vps.HANG_SECONDS): a run that ends sooner was cut off.
HANG_DEADLINE = 45.0
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
# The clone's own scripts take the deploy lock exactly as the real ones do, so that a release
# which holds the lock and then calls them must hand it over correctly.
NESTED_SCRIPT = """
set -e
. "$REAL_DEPLOY_VPS/lib.sh"
mars_deploy_lock
if [[ -n "${{MANUAL_PROBE:-}}" && "{name}" == update ]]; then
  rc=0
  env -u MARS_DEPLOY_LOCK_HELD "$BASH" "$REAL_DEPLOY_VPS/publish-frontend.sh" abc1234 \\
    >"$FAKE_STATE/manual.log" 2>&1 || rc=$?
  echo "$rc" >"$FAKE_STATE/manual.rc"
fi
exec "$FAKE_PY" "$FAKE_SCRIPT" {name} "$@"
"""


class Server:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.mars = root / "mars"
        self.repo = self.mars / "repo"
        self.origin = root / "origin.git"
        self.author = root / "author"
        self.state = root / "state"
        self.stubs = root / "stubs"
        self.scenario: dict[str, Any] = {
            "ci": dict.fromkeys(CI_JOBS, GREEN),
            "disk_pct": 40,
            "health_before": "ok",
            "health_after": "ok",
            "smoke_before": 0,
            "smoke_after": 0,
            "smoke_rolled_back": 0,
            "update": "ok",
        }
        self.env: dict[str, str] = {}
        self._build()

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            env={**os.environ, **GIT_ENV},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()

    def _build(self) -> None:
        for directory in (self.mars, self.state, self.stubs):
            directory.mkdir()
        self.git(self.root, "init", "--bare", "--initial-branch=master", str(self.origin))
        self.git(self.root, "clone", str(self.origin), str(self.author))
        self.git(self.author, "config", "core.autocrlf", "false")
        self.git(self.author, "checkout", "-B", "master")
        for name in ("update", "publish"):
            file = "update.sh" if name == "update" else "publish-frontend.sh"
            write_script(self.author / "deploy" / "vps" / file, NESTED_SCRIPT.format(name=name))
        (self.author / "deploy" / "smoke.py").write_bytes(b"# smoke\n")
        (self.author / "migrations").mkdir()
        (self.author / "migrations" / "0001.py").write_bytes(b"# first\n")
        (self.author / ".env.example").write_bytes(b"A=1\n")
        (self.author / "app.txt").write_bytes(b"one\n")
        self.git(self.author, "add", "--", "deploy", "migrations", ".env.example", "app.txt")
        self.git(self.author, "commit", "-m", "Base commit")
        self.git(self.author, "push", "origin", "master")
        self.git(self.root, "clone", "-c", "core.autocrlf=false", str(self.origin), str(self.repo))
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.prev = self.base[:12]
        self.write_env(switch="on")
        (self.mars / "site").write_bytes(self.prev.encode())

        python = f'"{Path(sys.executable).as_posix()}"'
        fake = f'"{FAKE.as_posix()}"'
        for command in ("curl", "docker", "df"):
            write_script(self.stubs / command, f'exec {python} {fake} {command} "$@"')
        write_script(self.stubs / "python3", f'exec {python} "$@"')
        if not HAS_FLOCK:
            write_script(self.stubs / "flock", 'exit "${FAKE_LOCK_BUSY:-0}"')

    def write_env(self, *, switch: str | None, token: str = "test-token", chat: str = "42") -> None:
        lines = [
            f"APP_TAG={self.prev}",
            f"TELEGRAM_BOT_TOKEN={token}",
            f"TELEGRAM_CHAT_ID={chat}",
            "TELEGRAM_API_BASE=https://telegram.invalid",
        ]
        if switch is not None:
            lines.append(f"WEEKLY_RELEASE={switch}")
        (self.mars / ".env").write_bytes(("\n".join(lines) + "\n").encode())

    def push(self, subject: str, files: dict[str, str]) -> str:
        for name, content in files.items():
            path = self.author / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
            self.git(self.author, "add", "--", name)
        self.git(self.author, "commit", "-m", subject)
        self.git(self.author, "push", "origin", "master")
        return self.git(self.author, "rev-parse", "HEAD")

    def script_env(self) -> dict[str, str]:
        (self.state / "scenario.json").write_text(json.dumps(self.scenario), encoding="utf-8")
        return {
            **GIT_ENV,
            "PYTHONUTF8": "1",
            "MARS_DIR": self.mars.as_posix(),
            "REPO_DIR": self.repo.as_posix(),
            "BRANCH": "master",
            "HEALTH_TIMEOUT": "0",
            "GITHUB_API": "https://github.invalid",
            "FAKE_STATE": self.state.as_posix(),
            "FAKE_PY": Path(sys.executable).as_posix(),
            "FAKE_SCRIPT": FAKE.as_posix(),
            "REAL_DEPLOY_VPS": DEPLOY_VPS.as_posix(),
            **self.env,
        }

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run_script(SCRIPT, list(args), stubs=self.stubs, env=self.script_env())

    def next_week(self) -> None:
        """Forget the calls of the previous run; .env, the clone and the skip mark stay."""
        for name in ("calls.jsonl", "switched", "rolled_back", "hanging"):
            (self.state / name).unlink(missing_ok=True)

    def skip_mark(self) -> str | None:
        path = self.mars / SKIP_FILE
        return path.read_text(encoding="utf-8").strip() if path.exists() else None

    def calls(self, command: str) -> list[dict[str, Any]]:
        log = self.state / "calls.jsonl"
        if not log.exists():
            return []
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return [entry for entry in entries if entry["command"] == command]

    def messages(self) -> list[str]:
        return [entry["text"] for entry in self.calls("telegram")]

    def app_tag(self) -> str:
        lines = (self.mars / ".env").read_text(encoding="utf-8").splitlines()
        return [line.split("=", 1)[1] for line in lines if line.startswith("APP_TAG=")][-1]

    def head(self) -> str:
        return self.git(self.repo, "rev-parse", "HEAD")

    def assert_not_deployed(self) -> None:
        assert self.calls("update") == []
        assert self.calls("publish") == []
        assert self.app_tag() == self.prev
        assert self.head() == self.base


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


# --- AC-1, AC-2 ----------------------------------------------------------------------------------


def test_ac1_nothing_new_does_nothing_and_sends_nothing(server: Server) -> None:
    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert server.messages() == []
    assert server.calls("docker") == []


@pytest.mark.parametrize("switch", ["off", None, "yes"], ids=["off", "unset", "not-on"])
def test_ac2_switch_off_skips_and_logs_the_reason(server: Server, switch: str | None) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.write_env(switch=switch)

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert "WEEKLY_RELEASE" in output(result)


# --- AC-3 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("job", CI_JOBS, ids=["lint-tests", "frontend", "docker"])
@pytest.mark.parametrize(
    "state",
    [("completed", "failure"), ("completed", "skipped"), ("in_progress", None), None],
    ids=["failure", "skipped", "running", "missing"],
)
def test_ac3_job_not_successful_skips_with_message(
    server: Server, job: str, state: tuple[str, str | None] | None
) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    if state is None:
        del server.scenario["ci"][job]
    else:
        server.scenario["ci"][job] = state

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert job in server.messages()[0]


@pytest.mark.parametrize("answer", ["down", "garbage"])
@pytest.mark.parametrize("endpoint", ["runs", "jobs"])
def test_ac3_github_unavailable_skips_with_message(
    server: Server, endpoint: str, answer: str
) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["github"] = {endpoint: answer}

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "GitHub" in server.messages()[0]


def test_ac3_no_ci_run_for_the_commit_skips_with_message(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["push_run"] = False

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "CI" in server.messages()[0]


# --- AC-16 ---------------------------------------------------------------------------------------


def foreign_run(state: tuple[str, str], branch: str) -> dict[str, Any]:
    """A pull_request run for the same commit with the same job names."""
    return {"event": "pull_request", "branch": branch, "jobs": dict.fromkeys(CI_JOBS, state)}


@pytest.mark.parametrize("branch", ["feature", "master"], ids=["pr-branch", "fork-master"])
@pytest.mark.parametrize("push_run", [True, False], ids=["push-red", "no-push-run"])
def test_ac16_green_pull_request_run_does_not_open_the_release(
    server: Server, branch: str, push_run: bool
) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["ci"] = dict.fromkeys(CI_JOBS, RED)
    server.scenario["push_run"] = push_run
    server.scenario["foreign_runs"] = [foreign_run(GREEN, branch)]

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "CI" in server.messages()[0]


@pytest.mark.parametrize("branch", ["feature", "master"], ids=["pr-branch", "fork-master"])
def test_ac16_red_pull_request_run_does_not_block_the_release(server: Server, branch: str) -> None:
    target = server.push("New feature", {"app.txt": "two\n"})
    server.scenario["foreign_runs"] = [foreign_run(RED, branch)]

    result = server.run()

    assert result.returncode == 0, output(result)
    assert server.app_tag() == target[:12]
    runs = [call for call in server.calls("github") if call["endpoint"] == "runs"]
    assert runs
    for call in runs:
        assert call["query"]["head_sha"] == target
        assert call["query"]["event"] == "push"
        assert call["query"]["branch"] == "master"


# --- AC-4 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["migrations/0002.py", "deploy/vps/new.sh", ".env.example"],
    ids=["migrations", "deploy", "env-example"],
)
def test_ac4_manual_paths_changed_asks_for_release_and_lists_files(
    server: Server, path: str
) -> None:
    server.push("Needs a person", {path: "changed\n"})
    server.push("Ordinary change on top", {"app.txt": "two\n"})

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "/release" in server.messages()[0]
    assert path in server.messages()[0]
    assert "app.txt" not in server.messages()[0]


def test_ac4_file_moved_out_of_deploy_asks_for_release(server: Server) -> None:
    server.git(server.author, "mv", "deploy/smoke.py", "smoke.py")
    server.git(server.author, "commit", "-m", "Move a deploy file")
    server.git(server.author, "push", "origin", "master")

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert "deploy/smoke.py" in "".join(server.messages())
    assert "/release" in "".join(server.messages())


# --- AC-5 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("pct", [85, 97], ids=["at-limit", "above"])
def test_ac5_full_disk_skips_with_message(server: Server, pct: int) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["disk_pct"] = pct

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "disk" in server.messages()[0].lower()


def test_ac5_disk_below_limit_deploys(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["disk_pct"] = 84

    result = server.run()

    assert result.returncode == 0, output(result)
    assert len(server.calls("update")) == 1


@pytest.mark.parametrize("health", ["degraded", "down"])
def test_ac5_health_not_ok_before_skips_with_message(server: Server, health: str) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["health_before"] = health

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "health" in server.messages()[0].lower()


# --- AC-6 ----------------------------------------------------------------------------------------


def test_ac6_all_checks_pass_deploys_the_commit_and_reports_changes(server: Server) -> None:
    server.push("Add the first feature", {"app.txt": "two\n"})
    target = server.push("Fix the second thing", {"app.txt": "three\n"})

    result = server.run()

    assert result.returncode == 0, output(result)
    github = server.calls("github")
    assert {call["sha"] for call in github if call["endpoint"] == "runs"} == {target}
    assert {call["run_id"] for call in github if call["endpoint"] == "jobs"} == {1001}
    assert server.calls("curl-unexpected") == []
    assert [(call["phase"], call["tag"]) for call in server.calls("smoke")] == [
        ("before", server.prev),
        ("after", target[:12]),
    ]
    assert [call["head"] for call in server.calls("update")] == [target]
    assert server.app_tag() == target[:12]
    assert server.calls("publish") == []
    assert len(server.messages()) == 1
    message = server.messages()[0]
    assert target[:7] in message
    assert "Add the first feature" in message
    assert "Fix the second thing" in message


def test_ac6_commit_pushed_after_the_ci_check_is_not_deployed(server: Server) -> None:
    checked = server.push("Checked commit", {"app.txt": "two\n"})
    server.scenario["push_during_ci_check"] = True

    result = server.run()

    assert result.returncode == 0, output(result)
    assert server.git(server.origin, "rev-parse", "master") != checked
    assert [call["head"] for call in server.calls("update")] == [checked]
    assert server.head() == checked
    assert server.app_tag() == checked[:12]
    assert "pushed after the CI check" not in "".join(server.messages())


# --- AC-7 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        {"health_after": "degraded"},
        {"health_after": "down"},
        {"smoke_after": 1},
        {"update": "fail_after_switch"},
    ],
    ids=["health-degraded", "health-down", "smoke", "update-died-after-switch"],
)
def test_ac7_failure_after_switch_rolls_back_tag_and_site(
    server: Server, failure: dict[str, Any]
) -> None:
    server.push("Broken feature", {"app.txt": "two\n"})
    server.scenario.update(failure)

    result = server.run()

    assert result.returncode == 1, output(result)
    assert server.app_tag() == server.prev
    assert [call["args"] for call in server.calls("publish")] == [[server.prev]]
    assert (server.mars / "site").read_text(encoding="utf-8") == server.prev
    restarts = [
        call
        for call in server.calls("docker")
        if call["args"][0] == "compose" and call["args"][-3:] == ["up", "-d", "app"]
    ]
    assert [call["app_tag"] for call in restarts] == [server.prev]
    smoke_after_rollback = [c for c in server.calls("smoke") if c["phase"] == "rolled_back"]
    assert [call["tag"] for call in smoke_after_rollback] == [server.prev]
    assert len(server.messages()) == 1
    assert "rolled back" in server.messages()[0].lower()


def test_ac7_update_fails_before_switch_keeps_previous_and_reports(server: Server) -> None:
    server.push("Does not build", {"app.txt": "two\n"})
    server.scenario["update"] = "fail_before_switch"

    result = server.run()

    assert result.returncode == 1, output(result)
    assert server.app_tag() == server.prev
    assert (server.mars / "site").read_text(encoding="utf-8") == server.prev
    assert len(server.messages()) == 1
    assert "deployed" not in server.messages()[0]


# --- AC-8 ----------------------------------------------------------------------------------------


def test_ac8_manual_release_running_weekly_does_not_start(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    holder = None
    if HAS_FLOCK:
        import fcntl

        holder = (server.mars / ".deploy.lock").open("a")
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        server.env["FAKE_LOCK_BUSY"] = "1"
    try:
        result = server.run()
    finally:
        if holder is not None:
            holder.close()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert server.calls("docker") == []


@requires_flock
def test_ac8_weekly_running_manual_release_is_refused(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.env["MANUAL_PROBE"] = "1"

    result = server.run()

    assert result.returncode == 0, output(result)
    assert (server.state / "manual.rc").read_text().strip() == "1"
    assert "running" in (server.state / "manual.log").read_text()


# --- AC-9 ----------------------------------------------------------------------------------------


def snapshot(server: Server) -> tuple[str, str, str, list[str]]:
    return (
        (server.mars / ".env").read_text(encoding="utf-8"),
        (server.mars / "site").read_text(encoding="utf-8"),
        server.head(),
        sorted(path.name for path in server.mars.iterdir()),
    )


@pytest.mark.parametrize(
    ("files", "ci_frontend", "switch", "reason"),
    [
        ({"app.txt": "two\n"}, "success", "on", None),
        ({"app.txt": "two\n"}, "failure", "on", "Frontend"),
        ({"migrations/0002.py": "x\n"}, "success", "on", "/release"),
        ({"app.txt": "two\n"}, "success", "off", "WEEKLY_RELEASE"),
    ],
    ids=["would-deploy", "ci-red", "needs-release", "switched-off"],
)
def test_ac9_dry_run_prints_decision_and_changes_nothing(
    server: Server,
    files: dict[str, str],
    ci_frontend: str,
    switch: str,
    reason: str | None,
) -> None:
    target = server.push("New feature", files)
    server.scenario["ci"]["Frontend"] = ("completed", ci_frontend)
    server.write_env(switch=switch)
    before = snapshot(server)

    result = server.run("--dry-run")

    assert result.returncode == 0, output(result)
    assert "DECISION" in result.stdout
    assert (reason or target[:12]) in output(result)
    assert snapshot(server) == before
    assert server.messages() == []
    assert server.calls("update") == []
    assert server.calls("publish") == []
    # Only read-only docker calls: looking up the image and the smoke test.
    assert [
        c
        for c in server.calls("docker")
        if c["args"][0] != "image" and not any("smoke.py" in a for a in c["args"])
    ] == []


# --- AC-11, AC-14 --------------------------------------------------------------------------------


def roll_back_once(server: Server) -> str:
    bad = server.push("Broken feature", {"app.txt": "two\n"})
    server.scenario["smoke_after"] = 1
    result = server.run()
    assert result.returncode == 1, output(result)
    assert server.app_tag() == server.prev
    server.scenario["smoke_after"] = 0
    server.next_week()
    return bad


def assert_skipped_as_marked(server: Server, result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, output(result)
    assert server.calls("update") == []
    assert server.calls("publish") == []
    assert server.app_tag() == server.prev
    assert len(server.messages()) == 1
    assert "new commit" in server.messages()[0].lower()
    assert "/release" in server.messages()[0]


def test_ac11_rolled_back_commit_is_not_released_again(server: Server) -> None:
    bad = roll_back_once(server)
    assert server.skip_mark() == bad

    result = server.run()

    assert_skipped_as_marked(server, result)


def test_ac11_newer_commit_after_a_rollback_is_released(server: Server) -> None:
    roll_back_once(server)
    fixed = server.push("Fix the broken feature", {"app.txt": "three\n"})

    result = server.run()

    assert result.returncode == 0, output(result)
    assert [call["head"] for call in server.calls("update")] == [fixed]
    assert server.app_tag() == fixed[:12]


@pytest.mark.parametrize("length", [40, 12, 7], ids=["full", "short-12", "short-7"])
def test_ac14_skip_marks_the_commit_and_the_timer_leaves_it(server: Server, length: int) -> None:
    bad = server.push("Bad feature", {"app.txt": "two\n"})
    server.git(server.repo, "fetch", "origin", "master")

    marked = server.run("--skip", bad[:length])

    assert marked.returncode == 0, output(marked)
    assert server.skip_mark() == bad
    server.assert_not_deployed()

    server.next_week()
    result = server.run()

    assert_skipped_as_marked(server, result)
    server.assert_not_deployed()


def test_ac14_newer_commit_after_a_manual_skip_is_released(server: Server) -> None:
    bad = server.push("Bad feature", {"app.txt": "two\n"})
    server.git(server.repo, "fetch", "origin", "master")
    assert server.run("--skip", bad).returncode == 0
    fixed = server.push("Fix the bad feature", {"app.txt": "three\n"})
    server.next_week()

    result = server.run()

    assert result.returncode == 0, output(result)
    assert server.app_tag() == fixed[:12]


def test_ac14_skip_of_an_unknown_commit_fails_and_marks_nothing(server: Server) -> None:
    result = server.run("--skip", "0123456789abcdef0123456789abcdef01234567")

    assert result.returncode != 0, output(result)
    assert server.skip_mark() is None


# --- AC-12 ---------------------------------------------------------------------------------------


def limit_time(server: Server) -> None:
    server.env["WEEKLY_UPDATE_TIMEOUT"] = UPDATE_LIMIT
    server.env["WEEKLY_SMOKE_TIMEOUT"] = SMOKE_LIMIT


def run_timed(server: Server) -> tuple[subprocess.CompletedProcess[str], float]:
    started = time.monotonic()
    result = server.run()
    return result, time.monotonic() - started


@pytest.mark.parametrize(
    "failure",
    [{"update": "hang_after_switch"}, {"smoke_after": "hang"}],
    ids=["update", "smoke"],
)
def test_ac12_hang_after_the_switch_is_cut_off_and_rolled_back(
    server: Server, failure: dict[str, Any]
) -> None:
    server.push("Hanging feature", {"app.txt": "two\n"})
    server.scenario.update(failure)
    limit_time(server)

    result, elapsed = run_timed(server)

    assert result.returncode == 1, output(result)
    assert elapsed < HANG_DEADLINE
    assert server.calls("hang-survived") == []
    assert server.app_tag() == server.prev
    assert (server.mars / "site").read_text(encoding="utf-8") == server.prev
    assert len(server.messages()) == 1
    assert "rolled back" in server.messages()[0].lower()


def test_ac12_update_hang_before_the_switch_is_cut_off_and_reported(server: Server) -> None:
    server.push("Hanging build", {"app.txt": "two\n"})
    server.scenario["update"] = "hang_before_switch"
    limit_time(server)

    result, elapsed = run_timed(server)

    assert result.returncode == 1, output(result)
    assert elapsed < HANG_DEADLINE
    assert server.app_tag() == server.prev
    assert len(server.messages()) == 1
    assert "deployed" not in server.messages()[0]


def test_ac12_smoke_hang_before_the_release_is_cut_off_and_skips(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["smoke_before"] = "hang"
    limit_time(server)

    result, elapsed = run_timed(server)

    assert result.returncode == 0, output(result)
    assert elapsed < HANG_DEADLINE
    server.assert_not_deployed()
    assert len(server.messages()) == 1
    assert "smoke" in server.messages()[0].lower()


def signal_session(sid: int, signum: int) -> None:
    """Signal every process of the session, as systemd signals the whole cgroup of a unit.

    A process group is not enough: timeout(1) moves itself into a group of its own.
    """
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            if int(fields[3]) == sid:
                os.kill(int(stat.parent.name), signum)
        except (OSError, IndexError):
            continue


@requires_proc
@pytest.mark.parametrize(
    "failure",
    [{"update": "hang_after_switch"}, {"smoke_after": "hang"}],
    ids=["during-update", "during-smoke"],
)
def test_ac12_term_after_the_switch_still_sends_a_message(
    server: Server, failure: dict[str, Any], tmp_path: Path
) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario.update(failure)
    log = tmp_path / "run.log"
    process = start_script(SCRIPT, [], stubs=server.stubs, env=server.script_env(), output=log)
    try:
        deadline = time.monotonic() + HANG_DEADLINE
        while not (server.state / "hanging").exists():
            assert process.poll() is None, log.read_text()
            assert time.monotonic() < deadline, log.read_text()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=0.1)
        signal_session(process.pid, signal.SIGTERM)
        code = process.wait(timeout=HANG_DEADLINE)
    finally:
        signal_session(process.pid, signal.SIGKILL)

    assert code != 0, log.read_text()
    assert server.messages(), log.read_text()
    assert not any(
        m.split("weekly release: ")[-1].startswith("deployed") for m in server.messages()
    )


def test_ac12_unit_has_on_failure_and_limits_far_below_its_timeout() -> None:
    service = (DEPLOY_VPS / "systemd" / "mars-weekly-release.service").read_text(encoding="utf-8")
    on_failure = re.search(r"^OnFailure=(\S+)", service, flags=re.M)
    assert on_failure, "no OnFailure= in mars-weekly-release.service"
    name = re.sub(r"@.*(?=\.service)", "@", on_failure.group(1))
    assert (DEPLOY_VPS / "systemd" / name).is_file(), f"OnFailure= names a missing unit: {name}"

    script = SCRIPT.read_text(encoding="utf-8")
    limits = {}
    for variable in ("WEEKLY_UPDATE_TIMEOUT", "WEEKLY_SMOKE_TIMEOUT"):
        default = re.search(variable + r":-(\d+)\}", script)
        assert default, f"no default for {variable}"
        limits[variable] = int(default.group(1))
    unit = re.search(r"^TimeoutStartSec=(\d+)(h|min|s)?\s*$", service, flags=re.M)
    assert unit
    unit_seconds = int(unit.group(1)) * {"h": 3600, "min": 60, "s": 1, None: 1}[unit.group(2)]
    # One update and up to three smoke runs, with time left for the rollback.
    worst = limits["WEEKLY_UPDATE_TIMEOUT"] + 3 * limits["WEEKLY_SMOKE_TIMEOUT"]
    assert worst <= unit_seconds * 0.75


# --- AC-13 ---------------------------------------------------------------------------------------


def test_ac13_smoke_failing_before_the_release_skips_with_message(server: Server) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.scenario["smoke_before"] = 1

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    assert [(c["phase"], c["tag"]) for c in server.calls("smoke")] == [("before", server.prev)]
    assert len(server.messages()) == 1
    assert "smoke" in server.messages()[0].lower()


@pytest.mark.parametrize("outcome", [1, "hang"], ids=["fails", "hangs"])
def test_ac13_smoke_failing_after_the_rollback_reports_rollback_failed(
    server: Server, outcome: int | str
) -> None:
    server.push("Broken feature", {"app.txt": "two\n"})
    server.scenario["smoke_after"] = 1
    server.scenario["smoke_rolled_back"] = outcome
    limit_time(server)

    result, elapsed = run_timed(server)

    assert result.returncode != 0, output(result)
    assert elapsed < HANG_DEADLINE
    assert server.app_tag() == server.prev
    assert len(server.messages()) == 1
    assert "rollback failed" in server.messages()[0].lower()
    assert "rolled back" not in server.messages()[0].lower()


# --- AC-15 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("token", "chat"),
    [("", "42"), ("test-token", ""), ("", "")],
    ids=["no-token", "no-chat", "neither"],
)
def test_ac15_no_telegram_settings_does_not_release(server: Server, token: str, chat: str) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    server.write_env(switch="on", token=token, chat=chat)

    result = server.run()

    server.assert_not_deployed()
    assert "telegram" in output(result).lower()
    assert server.messages() == []


@pytest.mark.parametrize("path", ["notes.txt", "deploy/vps/extra.sh"], ids=["root", "deploy"])
def test_ac15_untracked_file_in_the_clone_does_not_release(server: Server, path: str) -> None:
    server.push("New feature", {"app.txt": "two\n"})
    (server.repo / path).write_bytes(b"left by hand\n")

    result = server.run()

    assert result.returncode == 0, output(result)
    server.assert_not_deployed()
    log = output(result).lower()
    assert "untracked" in log or "local changes" in log or path in log


# --- messages ------------------------------------------------------------------------------------


def test_long_change_list_is_sent_within_the_telegram_limit(server: Server) -> None:
    target = ""
    for number in range(14):
        target = server.push(f"Change {number} " + "x" * 500, {"app.txt": f"{number}\n"})

    result = server.run()

    assert result.returncode == 0, output(result)
    assert server.app_tag() == target[:12]
    messages = server.messages()
    assert messages
    assert max(len(message) for message in messages) <= TELEGRAM_LIMIT
    assert target[:7] in "".join(messages)
