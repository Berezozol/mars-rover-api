"""Stand-in for `docker`, `curl`, `df`, `update.sh` and `publish-frontend.sh` of the weekly release.

Run as `python fake_vps.py <command> <args...>` from shell stubs. The scenario of the test is read
from $FAKE_STATE/scenario.json, every call is appended to $FAKE_STATE/calls.jsonl.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

STATE = Path(os.environ["FAKE_STATE"])
MARS = Path(os.environ["MARS_DIR"])
REPO = MARS / "repo"

# How long a "hung" command stays alive; the script under test must cut it off long before.
HANG_SECONDS = 60
TELEGRAM_LIMIT = 4096
PUSH_RUN_ID = 1001
FOREIGN_RUN_ID = 2001


def scenario() -> dict:
    return json.loads((STATE / "scenario.json").read_text(encoding="utf-8"))


def record(command: str, args: list[str], **extra: object) -> None:
    with (STATE / "calls.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"command": command, "args": args, **extra}) + "\n")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def env_app_tag() -> str:
    text = (MARS / ".env").read_text(encoding="utf-8")
    return re.findall(r"^APP_TAG=(.*)$", text, flags=re.M)[-1]


def set_app_tag(tag: str) -> None:
    path = MARS / ".env"
    text = re.sub(r"^APP_TAG=.*$", f"APP_TAG={tag}", path.read_text(encoding="utf-8"), flags=re.M)
    path.write_bytes(text.encode())


def hang() -> None:
    (STATE / "hanging").touch()
    time.sleep(HANG_SECONDS)
    record("hang-survived", [])


def push_a_commit_once() -> None:
    marker = STATE / "pushed"
    if marker.exists():
        return
    marker.touch()
    author = STATE.parent / "author"
    (author / "app.txt").write_text("pushed after the CI check\n", encoding="utf-8")
    git(author, "commit", "-am", "Commit pushed after the CI check")
    git(author, "push", "origin", "master")


def workflow_run(run_id: int, sha: str, event: str, branch: str, jobs: dict) -> dict:
    states = list(jobs.values())
    status = "completed" if all(s == "completed" for s, _ in states) else "in_progress"
    conclusion = None
    if status == "completed":
        conclusion = "success" if all(c == "success" for _, c in states) else "failure"
    return {
        "id": run_id,
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "head_sha": sha,
        "event": event,
        "head_branch": branch,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": 1,
    }


def all_runs(plan: dict, sha: str) -> list[tuple[dict, dict]]:
    """Every ci.yml run GitHub knows for the commit, newest first, with its jobs."""
    runs = [
        (
            workflow_run(FOREIGN_RUN_ID + i, sha, extra["event"], extra["branch"], extra["jobs"]),
            extra["jobs"],
        )
        for i, extra in enumerate(plan.get("foreign_runs", []))
    ]
    if plan.get("push_run", True):
        runs.append((workflow_run(PUSH_RUN_ID, sha, "push", "master", plan["ci"]), plan["ci"]))
    return runs


def github_answer(plan: dict, kind: str, payload: dict) -> int:
    failure = plan.get("github", {}).get(kind)
    if failure == "down":
        return 22
    if failure == "garbage":
        print("<html>rate limited</html>")
        return 0
    print(json.dumps(payload))
    return 0


def github(plan: dict, url: str, args: list[str]) -> int:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    # `curl -G -d key=value` puts the query into separate arguments.
    for flag, value in zip(args, args[1:], strict=False):
        if flag in ("-d", "--data", "--data-urlencode"):
            query.update(parse_qsl(value))

    jobs_of = re.search(r"/actions/runs/(\d+)(?:/attempts/\d+)?/jobs$", parts.path)
    if jobs_of:
        run_id = int(jobs_of.group(1))
        sha = (STATE / "ci_sha").read_text()
        record("github", args, endpoint="jobs", run_id=run_id)
        for run, jobs in all_runs(plan, sha):
            if run["id"] == run_id:
                items = [
                    {
                        "name": name,
                        "run_id": run_id,
                        "head_sha": sha,
                        "status": status,
                        "conclusion": conclusion,
                    }
                    for name, (status, conclusion) in jobs.items()
                ]
                return github_answer(plan, "jobs", {"total_count": len(items), "jobs": items})
        return 22

    if parts.path.endswith("/actions/workflows/ci.yml/runs"):
        sha = query.get("head_sha", "")
        record("github", args, endpoint="runs", sha=sha, query=query)
        (STATE / "ci_sha").write_text(sha)
        if plan.get("push_during_ci_check"):
            push_a_commit_once()
        # Filters as GitHub does: a query without them returns the foreign runs too.
        found = [
            run
            for run, _ in all_runs(plan, sha)
            if query.get("event", run["event"]) == run["event"]
            and query.get("branch", run["head_branch"]) == run["head_branch"]
        ]
        return github_answer(plan, "runs", {"total_count": len(found), "workflow_runs": found})

    record("curl-unexpected", args)
    return 22


def curl(args: list[str]) -> int:
    config = "" if sys.stdin is None or "--config" not in args else sys.stdin.read()
    everything = " ".join([*args, config])
    if "sendMessage" in everything:
        text = next((a[len("text=") :] for a in args if a.startswith("text=")), "")
        record("telegram", [], text=text)
        return 22 if len(text) > TELEGRAM_LIMIT else 0
    plan = scenario()
    url = next((a for a in args if a.startswith("https://github.invalid/")), None)
    if url is not None:
        return github(plan, url, args)
    if "/health" in everything:
        record("health", args)
        if (STATE / "rolled_back").exists():
            health = "ok"
        elif (STATE / "switched").exists():
            health = plan["health_after"]
        else:
            health = plan["health_before"]
        if health == "down":
            return 7
        status = "ok" if health == "ok" else "degraded"
        print(json.dumps({"status": status, "db": status}))
        return 0
    record("curl-unexpected", args)
    return 6


def docker(args: list[str]) -> int:
    record("docker", args, app_tag=env_app_tag())
    if any("smoke.py" in a for a in args):
        return smoke(args)
    return 0


def smoke(args: list[str]) -> int:
    """The phase of the release and the image tag tell which version is being checked."""
    image = next((a for a in args if a.startswith("mars-rover-api:")), ":")
    if (STATE / "rolled_back").exists():
        phase = "rolled_back"
    elif (STATE / "switched").exists():
        phase = "after"
    else:
        phase = "before"
    record("smoke", args, tag=image.split(":", 1)[1], phase=phase)
    outcome = scenario()[f"smoke_{phase}"]
    if outcome == "hang":
        hang()
        return 1
    return int(outcome)


def df(args: list[str]) -> int:
    pct = scenario()["disk_pct"]
    if any("pcent" in a for a in args):
        print(f"Use%\n {pct}%")
    else:
        print(
            "Filesystem 1024-blocks Used Available Capacity Mounted\n"
            f"/dev/sda1 100 {pct} {100 - pct} {pct}% /"
        )
    return 0


def update(args: list[str]) -> int:
    plan = scenario()
    if "--skip-pull" not in args:
        git(REPO, "pull", "--ff-only", "origin", "master")
    head = git(REPO, "rev-parse", "HEAD")
    record("update", args, head=head)
    if plan["update"] == "fail_before_switch":
        return 1
    if plan["update"] == "hang_before_switch":
        hang()
        return 1
    set_app_tag(head[:12])
    (MARS / "site").write_bytes(head[:12].encode())
    (STATE / "switched").touch()
    if plan["update"] == "hang_after_switch":
        hang()
    return 1 if plan["update"] == "fail_after_switch" else 0


def publish(args: list[str]) -> int:
    record("publish", args, app_tag=env_app_tag())
    (MARS / "site").write_bytes(args[0].encode())
    (STATE / "rolled_back").touch()
    return 0


if __name__ == "__main__":
    handlers = {"curl": curl, "docker": docker, "df": df, "update": update, "publish": publish}
    sys.exit(handlers[sys.argv[1]](sys.argv[2:]))
