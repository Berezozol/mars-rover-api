"""Sum token usage of sub-agent runs per role from Claude Code session transcripts.

Reads ``<projects-dir>/<project>/<session>/subagents/agent-*.jsonl`` (read-only). The
role comes from the run's ``agent-*.meta.json`` (``agentType``); for old runs without
it, the role is guessed from the first prompt. Prints per role: runs, median turns per
run, runs over 100 turns, output, cache creation, cache read per run and the role's
share. Cache read is cheap and dominates the raw total, so shares are shown for
output + cache creation.

    uv run --no-project python .claude/skills/usage-by-role/usage_by_role.py \
        [--since 2026-11-17] [--all-projects] [--match TEXT] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

LONG_RUN_TURNS = 100
REPO_ROOT = Path(__file__).resolve().parents[3]
ROLES = (
    "backend-dev",
    "qa-engineer",
    "reviewer",
    "security-reviewer",
    "devops",
    "data-engineer",
    "architect",
    "designer",
    "frontend-dev",
    "frontend-qa",
    "tech-writer",
    "debugger",
)
ROLE_RE = re.compile(
    r"(?:project's |role `|You are (?:the )?|as the |Act as the )\s*`?(" + "|".join(ROLES) + ")"
)


def project_dir_name(root: Path) -> str:
    """Claude Code stores a project's sessions under its path with separators as '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(root))


def first_record(path: Path) -> dict | None:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


def prompt_text(record: dict) -> str:
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(block.get("text", "") for block in content if isinstance(block, dict))
    return ""


def detect_role(path: Path, prompt: str) -> str:
    meta = path.with_name(path.name[: -len(".jsonl")] + ".meta.json")
    try:
        agent_type = json.loads(meta.read_text(encoding="utf-8")).get("agentType")
    except (OSError, ValueError):
        agent_type = None
    if agent_type:
        return str(agent_type)
    found = ROLE_RE.search(prompt[:400])
    return found.group(1) if found else "unknown"


def totals(path: Path) -> tuple[int, int, int, int]:
    turns = output = created = read = 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                message = json.loads(line).get("message") or {}
            except ValueError:
                continue
            usage = message.get("usage") if isinstance(message, dict) else None
            if message.get("role") == "assistant" and usage:
                turns += 1
                output += usage.get("output_tokens", 0)
                created += usage.get("cache_creation_input_tokens", 0)
                read += usage.get("cache_read_input_tokens", 0)
    return turns, output, created, read


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--projects-dir", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument(
        "--all-projects", action="store_true", help="count runs of every project, not only this one"
    )
    parser.add_argument(
        "--since", default="", help="ISO date; runs that started earlier are skipped"
    )
    parser.add_argument("--match", default="", help="only runs whose first prompt contains this")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args()

    project = "*" if args.all_projects else project_dir_name(REPO_ROOT)
    runs: dict[str, list[tuple[int, int, int, int]]] = defaultdict(list)
    for path in Path(args.projects_dir).glob(f"{project}/*/subagents/agent-*.jsonl"):
        record = first_record(path)
        if not record:
            continue
        prompt = prompt_text(record)
        if args.match and args.match not in prompt:
            continue
        if args.since and str(record.get("timestamp", ""))[:10] < args.since:
            continue
        runs[detect_role(path, prompt)].append(totals(path))

    if not runs:
        print("no sub-agent transcripts found", file=sys.stderr)
        return 1
    table = {}
    for role, items in runs.items():
        table[role] = {
            "runs": len(items),
            "median_turns": int(statistics.median(t[0] for t in items)),
            "long_runs": sum(1 for t in items if t[0] > LONG_RUN_TURNS),
            "output": sum(t[1] for t in items),
            "cache_creation": sum(t[2] for t in items),
            "cache_read": sum(t[3] for t in items),
        }
        table[role]["cache_read_per_run"] = table[role]["cache_read"] // len(items)
    grand_new = sum(r["output"] + r["cache_creation"] for r in table.values()) or 1
    ordered = sorted(table.items(), key=lambda kv: -(kv[1]["output"] + kv[1]["cache_creation"]))
    for _, row in ordered:
        row["share_pct"] = round(100 * (row["output"] + row["cache_creation"]) / grand_new, 1)
    if args.json:
        print(json.dumps(dict(ordered), indent=2))
        return 0
    print(
        f"{'role':<18}{'runs':>5}{'med.turns':>10}{'>100':>5}{'output':>11}"
        f"{'cache_new':>12}{'read/run':>12}{'share':>8}"
    )
    for role, r in ordered:
        print(
            f"{role:<18}{r['runs']:>5}{r['median_turns']:>10}{r['long_runs']:>5}{r['output']:>11,}"
            f"{r['cache_creation']:>12,}{r['cache_read_per_run']:>12,}{r['share_pct']:>7.1f}%"
        )
    all_turns = [t[0] for items in runs.values() for t in items]
    all_read = sum(r["cache_read"] for r in table.values())
    print(
        f"{'total':<18}{len(all_turns):>5}{int(statistics.median(all_turns)):>10}"
        f"{sum(1 for t in all_turns if t > LONG_RUN_TURNS):>5}"
        f"{sum(r['output'] for r in table.values()):>11,}"
        f"{sum(r['cache_creation'] for r in table.values()):>12,}"
        f"{all_read // len(all_turns):>12,}"
    )
    print(
        "share = (output + cache_new) of all runs; cache_read is cheap and not counted in the"
        f" share; >100 = runs over {LONG_RUN_TURNS} turns; read/run = cache_read per run"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
