#!/usr/bin/env bash
# Weekly release: puts origin/master live by itself, only when that is safe to do without a person
# (docs/proposals/weekly-release.md; README "Weekly release"). Anything that may need manual steps
# is left to the manual /release.
#
# Usage (as deploy, on the server):  weekly-release.sh [--dry-run | --skip <commit>]
#   --dry-run  run every check, print "DECISION: ..." and change nothing: no merge, no build, no
#              message. It does run `git fetch` (updates origin/<branch> only). With the switch
#              off it still evaluates the checks and says what it would do. The smoke test of the
#              running version is not run.
#   --skip <commit>  never release this commit by the timer (after a manual rollback): writes the
#              same marker as an automatic rollback.
#
# Interface (tests override all of it through the environment and stubs in PATH):
#   $MARS_DIR/.env   WEEKLY_RELEASE=on enables (anything else, or unset, is off); APP_TAG is the
#                    running commit; TELEGRAM_* as for notify (lib.sh), required when on
#   $MARS_DIR/.weekly-release-skip   one full commit SHA that is not released while it is the
#                    head of the branch (written by a rollback and by --skip)
#   MARS_DIR (/srv/mars), REPO_DIR ($MARS_DIR/repo), BRANCH (master)
#   GITHUB_API (https://api.github.com), GITHUB_REPO (Berezozol/mars-rover-api)
#   DISK_MAX_PCT (85), HEALTH_URL (http://127.0.0.1:8000/health), HEALTH_TIMEOUT (120, seconds
#   of waiting after a rollback), SMOKE_URL (PUBLIC_BASE_URL of .env, else https://api.solindex.net)
#   WEEKLY_UPDATE_TIMEOUT (2700 s, update.sh), WEEKLY_SMOKE_TIMEOUT (300 s, each smoke test). With
#   the rollback steps (300 s each) the worst case stays well below TimeoutStartSec=2h of the unit.
#   Commands looked up in PATH: git, docker, curl, df, python3 (reads the GitHub JSON), flock,
#   timeout.
#   Calls: `git -C $REPO_DIR fetch|rev-parse|status|merge-base|diff|log|checkout|merge`,
#   `df --output=pcent /`, `curl` (health, Telegram, and on GitHub
#   `actions/workflows/ci.yml/runs?head_sha=..&event=push&branch=..` then `actions/runs/<id>/jobs`),
#   `docker image inspect`, `docker compose` (lib.sh), `docker run --name ... python /smoke.py`
#   (the smoke test runs in the app image: the host python has no httpx), `docker rm -f` of that
#   container when it ran out of time, $REPO_DIR/deploy/vps/update.sh --skip-pull, and on a
#   rollback $REPO_DIR/deploy/vps/publish-frontend.sh <previous tag>.
# Exit codes: 0 deployed, nothing new, or skipped; 1 the release failed or was stopped and the
#   previous version is serving (rolled back, or never switched); 2 usage; 3 the rollback failed
#   (act now).
# Messages (notify; none for "nothing new", switch off and --dry-run), all start "weekly release: ",
#   cut to 3500 characters: "skipped: <reason>" | "need /release: ..." |
#   "deployed <sha> (previous <tag>)" + commits | "update failed before the switch ..." |
#   "ROLLED BACK to <tag>: ..." | "ROLLBACK FAILED ..." | "stopped ..." (signal, unexpected exit).
#   SIGKILL cannot be caught: the unit mars-weekly-release-failed (OnFailure=) covers it.
#
# The whole body is inside functions and the last line exits: bash has read all of it before the
# merge replaces this file in the clone.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

REPO_DIR="${REPO_DIR:-$MARS_DIR/repo}"
BRANCH="${BRANCH:-master}"
GITHUB_API="${GITHUB_API:-https://api.github.com}"
GITHUB_REPO="${GITHUB_REPO:-Berezozol/mars-rover-api}"
DISK_MAX_PCT="${DISK_MAX_PCT:-85}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/health}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-120}"
UPDATE_TIMEOUT="${WEEKLY_UPDATE_TIMEOUT:-2700}"
SMOKE_TIMEOUT="${WEEKLY_SMOKE_TIMEOUT:-300}"
ROLLBACK_STEP_TIMEOUT=300
SKIP_MARKER="$MARS_DIR/.weekly-release-skip"
MESSAGE_MAX=3500
# Names of the jobs in .github/workflows/ci.yml; every one must be green for the exact commit.
CI_JOBS=("Lint, migrations, tests" "Frontend" "Docker build")

dry_run=0
# State for the traps: armed = a real run that must report how it ended; phase = checks |
# release (the clone has moved, update.sh and later) | rollback.
armed=0
reported=0
phase=checks
prev=""
target=""
short=""
child=""
smoke_name="mars-weekly-smoke-$$"

repo_git() { git -C "$REPO_DIR" "$@"; }

say() {
  [[ "$dry_run" -eq 0 ]] || return 0
  local LC_ALL=C.UTF-8 text="weekly release: $1"
  [[ "${#text}" -le "$MESSAGE_MAX" ]] || text="${text:0:MESSAGE_MAX}"$'\n...'
  reported=1
  notify "$text"
}

# The release does not happen: log, tell the owner, exit 0.
skip() {
  if [[ "$dry_run" -eq 1 ]]; then
    log "DECISION: skip: $1"
  else
    log "skipped: $1"
    say "skipped: $1"
  fi
  exit 0
}

# run_limited SECONDS command...: the command under timeout(1), waited for in the background so
# that a TERM to this script is handled at once. Exit code 124/137 = out of time.
run_limited() {
  local limit="$1" rc
  shift
  timeout -k 20 "$limit" "$@" &
  child=$!
  while :; do
    rc=0
    wait "$child" || rc=$?
    kill -0 "$child" 2>/dev/null || break
  done
  child=""
  return "$rc"
}

stop_child() {
  [[ -n "$child" ]] || return 0
  kill -TERM "$child" 2>/dev/null
  while kill -0 "$child" 2>/dev/null; do wait "$child" 2>/dev/null; done
  child=""
}

remove_smoke_container() {
  timeout -k 5 60 docker rm -f "$smoke_name" >/dev/null 2>&1 || true
}

mark_skip() {
  printf '%s\n' "$1" >"$SKIP_MARKER.new" && mv -f "$SKIP_MARKER.new" "$SKIP_MARKER"
}

# TERM (the unit's time limit, systemctl stop, reboot), INT, HUP.
on_signal() {
  local sig="$1" now
  # Further signals must not interrupt the clean-up (':' and not '': children keep the default).
  trap ':' TERM INT HUP
  set +e
  # A rollback in progress is finished.
  [[ "$phase" != rollback ]] || return 0
  log "stopped by SIG$sig"
  stop_child
  remove_smoke_container
  if [[ "$phase" == release ]]; then
    now="$(env_get APP_TAG)"
    [[ "$now" == "$prev" ]] || rollback "the release was stopped by SIG$sig after the switch"
    say "stopped by SIG$sig before the switch to $short; $prev keeps serving"
  else
    say "stopped by SIG$sig during the checks; nothing was released"
  fi
  exit 1
}

# Any other way out without a message (a bug, a failed command under set -e).
on_exit() {
  local rc=$? now
  set +e
  [[ "$armed" -eq 1 && "$reported" -eq 0 ]] || return 0
  now="$(env_get APP_TAG)"
  if [[ "$phase" == rollback ]]; then
    say "stopped unexpectedly (exit $rc) DURING THE ROLLBACK to $prev. Act now: README, \"Update and rollback\""
  elif [[ "$phase" == release && "$now" != "$prev" ]]; then
    say "stopped unexpectedly (exit $rc) after the switch: the NEW version $now stays live (previous $prev). Check the server now"
  else
    say "stopped unexpectedly (exit $rc); the running version was not switched. See journalctl -u mars-weekly-release"
  fi
}

health_ok() {
  local body
  body="$(curl -fsS -m 5 "$HEALTH_URL" 2>/dev/null)" || return 1
  [[ "$body" =~ \"status\"[[:space:]]*:[[:space:]]*\"ok\" && "$body" =~ \"db\"[[:space:]]*:[[:space:]]*\"ok\" ]]
}

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  until health_ok; do
    (( SECONDS < deadline )) || return 1
    sleep 3
  done
}

github_get() {
  curl -fsS -m 30 -H 'Accept: application/vnd.github+json' -H 'User-Agent: mars-weekly-release' \
    "$GITHUB_API/repos/$GITHUB_REPO/$1" 2>/dev/null
}

# Prints nothing and returns 0 only when every job of CI_JOBS succeeded in the run of ci.yml that
# the push of commit $1 to the branch started (check runs of pull requests do not count);
# otherwise prints the reason. Anything unclear is a failure.
ci_problem() {
  local json run
  json="$(github_get "actions/workflows/ci.yml/runs?head_sha=$1&event=push&branch=$BRANCH&per_page=100")" || {
    echo "GitHub did not answer (CI state unknown)"
    return 1
  }
  run="$(printf '%s' "$json" | python3 -c '
import json, sys

sha, branch = sys.argv[1:]
try:
    ids = [
        int(r["id"])
        for r in json.load(sys.stdin)["workflow_runs"]
        if r["head_sha"] == sha and r["event"] == "push" and r["head_branch"] == branch
    ]
except Exception:
    print("GitHub answer not understood (CI state unknown)")
    sys.exit(1)
if not ids:
    print("CI is not green: no run of ci.yml for the push of this commit")
    sys.exit(1)
print(max(ids))
' "$1" "$BRANCH")" || {
    printf '%s\n' "$run"
    return 1
  }
  run="${run%$'\r'}"
  json="$(github_get "actions/runs/$run/jobs?filter=latest&per_page=100")" || {
    echo "GitHub did not answer (CI state unknown)"
    return 1
  }
  printf '%s' "$json" | python3 -c '
import json, sys

names = sys.argv[1:]
try:
    data = json.load(sys.stdin)
    jobs = data["jobs"]
    if data["total_count"] > len(jobs):
        raise ValueError("more jobs than one page")
    bad = []
    for name in names:
        found = [j for j in jobs if j["name"] == name]
        if not found:
            bad.append(f"{name}: missing")
        elif any(j["status"] != "completed" or j["conclusion"] != "success" for j in found):
            states = sorted({str(j["conclusion"] or j["status"]) for j in found})
            bad.append(name + ": " + "/".join(states))
except Exception:
    print("GitHub answer not understood (CI state unknown)")
    sys.exit(1)
if bad:
    print("CI is not green: " + "; ".join(bad))
    sys.exit(1)
' "${CI_JOBS[@]}" || return 1
}

smoke_url() {
  local url="${SMOKE_URL:-$(env_get PUBLIC_BASE_URL)}"
  printf '%s' "${url:-https://api.solindex.net}"
}

# deploy/smoke.py of the clone, in the app image of tag $1 (it has httpx), against the public
# address resolved to this host, so the request passes through Caddy. Further arguments go to
# smoke.py: --require-search only for the version being released (the one before it and the one
# after a rollback may predate the search pages).
smoke() {
  local tag="$1" url host rc=0
  shift
  url="$(smoke_url)"
  host="${url#*://}"
  host="${host%%[/:]*}"
  run_limited "$SMOKE_TIMEOUT" docker run --rm --name "$smoke_name" --pull=never --network host --add-host "$host:127.0.0.1" --read-only \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$REPO_DIR/deploy/smoke.py:/smoke.py:ro" \
    "mars-rover-api:$tag" python /smoke.py --require-site-404 "$@" "$url" || rc=$?
  # timeout(1) killed only the client: the container would stay.
  if [[ "$rc" -eq 124 || "$rc" -eq 137 ]]; then
    log "the smoke test did not finish in $SMOKE_TIMEOUT s"
    remove_smoke_container
  fi
  return "$rc"
}

# README "2. Update and rollback" (no migrations in an automatic release, so no database step).
rollback() {
  local why="$1" ok=1 detail=""
  phase=rollback
  trap ':' TERM INT HUP
  set +e
  log "ROLLBACK to $prev: $why"
  mark_skip "$target" || log "WARNING: cannot write $SKIP_MARKER"
  sed -i "s/^APP_TAG=.*/APP_TAG=$prev/" "$ENV_FILE" || ok=0
  export APP_TAG="$prev"
  run_limited "$ROLLBACK_STEP_TIMEOUT" env MARS_DEPLOY_LOCK_HELD=1 \
    "$REPO_DIR/deploy/vps/publish-frontend.sh" "$prev" || ok=0
  run_limited "$ROLLBACK_STEP_TIMEOUT" docker compose -p "$MARS_PROJECT" -f "$COMPOSE_FILE" \
    --project-directory "$MARS_DIR" up -d app || ok=0
  wait_healthy || { ok=0; detail="/health is not ok; "; }
  if [[ "$ok" -eq 1 ]] && ! smoke "$prev"; then
    ok=0
    detail="the smoke test of $prev fails too; "
  fi
  if [[ "$ok" -eq 1 ]]; then
    log "rolled back: $prev is serving"
    say "ROLLED BACK to $prev: $why. Commit $short is not live and the timer will not try it again (the clone stays at it); check the log, then /release"
    exit 1
  fi
  log "ROLLBACK FAILED: ${detail}check the server now"
  say "ROLLBACK FAILED (to $prev): ${detail}after: $why. Act now: README, \"Update and rollback\""
  exit 3
}

# --skip <commit>
skip_commit() {
  local sha
  sha="$(repo_git rev-parse --verify --quiet "$1^{commit}")" || {
    echo "unknown commit: $1 (not in $REPO_DIR)" >&2
    exit 2
  }
  mark_skip "$sha"
  log "the weekly release will not release $sha while it is the head of $BRANCH"
}

main() {
  case "$#:${1:-}" in
    0:) ;;
    1:--dry-run) dry_run=1 ;;
    2:--skip) [[ "$2" =~ ^[0-9a-f]{7,40}$ ]] && { skip_commit "$2"; exit 0; }
      echo "not a commit: $2" >&2; exit 2 ;;
    *) echo "usage: ${0##*/} [--dry-run | --skip <commit>]" >&2; exit 2 ;;
  esac
  [[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE" >&2; exit 1; }

  local switch_off=0
  if [[ "$(env_get WEEKLY_RELEASE)" != "on" ]]; then
    if [[ "$dry_run" -eq 0 ]]; then
      log "skipped: WEEKLY_RELEASE is not 'on' in .env (switched off)"
      exit 0
    fi
    switch_off=1
    log "NOTE: WEEKLY_RELEASE is not 'on': a real run would do nothing; checking anyway"
  fi

  # Without Telegram nobody would learn about a release or a rollback.
  if [[ -z "$(env_get TELEGRAM_BOT_TOKEN)" || -z "$(env_get TELEGRAM_CHAT_ID)" ]]; then
    log "$([[ "$dry_run" -eq 0 ]] || echo 'DECISION: skip: ')skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is empty in .env"
    exit 0
  fi

  if [[ "$dry_run" -eq 0 ]]; then
    armed=1
    trap on_exit EXIT
    trap 'on_signal TERM' TERM
    trap 'on_signal INT' INT
    trap 'on_signal HUP' HUP
  fi

  # The same lock as update.sh and publish-frontend.sh, held for the whole run.
  if [[ "$dry_run" -eq 0 || -e "$MARS_DIR/.deploy.lock" ]]; then
    exec 9>>"$MARS_DIR/.deploy.lock"
    flock -n 9 || skip "another release or publish is running (lock .deploy.lock)"
  fi

  prev="$(env_get APP_TAG)"
  [[ "$prev" =~ ^[0-9a-f]{7,40}$ ]] || skip "APP_TAG in .env is not a commit: release by hand"
  repo_git fetch --quiet origin "$BRANCH" || skip "git fetch failed"
  target="$(repo_git rev-parse --verify "refs/remotes/origin/$BRANCH^{commit}")" \
    || skip "cannot read origin/$BRANCH"
  short="${target:0:12}"
  if [[ "$target" == "$prev"* ]]; then
    armed=0
    log "nothing new: $prev is origin/$BRANCH"
    [[ "$dry_run" -eq 0 ]] || log "DECISION: nothing to do"
    exit 0
  fi

  local marked=""
  [[ ! -f "$SKIP_MARKER" ]] || marked="$(tr -d '[:space:]' <"$SKIP_MARKER")"
  [[ "$marked" != "$target" ]] \
    || skip "$short was rolled back or marked with --skip: waiting for a new commit or /release"

  local dirty files list
  dirty="$(repo_git status --porcelain --untracked-files=normal)" || skip "git status failed"
  [[ -z "$dirty" ]] || skip "the clone has local changes or untracked files: need /release"
  repo_git merge-base --is-ancestor "$prev" "$target" \
    || skip "origin/$BRANCH ($short) does not continue the running $prev: need /release"
  files="$(repo_git diff --no-renames --name-only "$prev" "$target" -- migrations alembic.ini deploy .env.example)" \
    || skip "git diff failed"
  if [[ -n "$files" ]]; then
    list="$(head -n 20 <<<"$files")"
    [[ "$(wc -l <<<"$files")" -le 20 ]] || list+=$'\n...'
    log "need /release, changed since $prev:"
    printf '%s\n' "$files"
    if [[ "$dry_run" -eq 1 ]]; then
      log "DECISION: skip: need /release (files above)"
    else
      say "need /release: $short changes files that are never released automatically (since $prev):"$'\n'"$list"
    fi
    exit 0
  fi

  local reason pct
  reason="$(ci_problem "$target")" || skip "$short: ${reason:-CI state unknown}"
  pct="$(df --output=pcent / | tail -n 1 | tr -dc '0-9')" || pct=""
  [[ -n "$pct" ]] || skip "cannot read the disk usage"
  (( 10#$pct < 10#$DISK_MAX_PCT )) || skip "disk / is ${pct}% full (limit ${DISK_MAX_PCT}%)"
  health_ok || skip "/health is not ok before the release"
  docker image inspect "mars-rover-api:$prev" >/dev/null 2>&1 \
    || skip "the image of the running $prev is missing, no rollback possible: need /release"

  local changes
  changes="$(repo_git log --oneline --no-decorate "$prev..$target")" || skip "git log failed"
  [[ "$(wc -l <<<"$changes")" -le 15 ]] || changes="$(head -n 15 <<<"$changes")"$'\n...'

  if [[ "$dry_run" -eq 1 ]]; then
    printf '%s\n' "$changes"
    log "NOTE: a real run also runs the smoke test of the running $prev first"
    if [[ "$switch_off" -eq 1 ]]; then
      log "DECISION: skip: switched off (all other checks pass: $short would be deployed)"
    else
      log "DECISION: deploy $short (previous $prev)"
    fi
    exit 0
  fi

  smoke "$prev" || skip "the smoke test already fails on the running $prev: fix that first"

  # Exactly the checked commit: move the clone to it, never pull.
  local head
  repo_git checkout --quiet "$BRANCH" || skip "git checkout $BRANCH failed"
  repo_git merge --ff-only --quiet "$target" || skip "cannot fast-forward the clone to $short: need /release"
  head="$(repo_git rev-parse HEAD)" || skip "cannot read HEAD"
  [[ "$head" == "$target" ]] || skip "the clone is not at the checked commit $short: need /release"

  log "releasing $short (previous $prev)"
  local update_rc=0 now why="" failure=""
  phase=release
  # APP_TAG is unset: lib.sh exported the old one, update.sh must start from .env.
  run_limited "$UPDATE_TIMEOUT" env -u APP_TAG MARS_DEPLOY_LOCK_HELD=1 \
    "$REPO_DIR/deploy/vps/update.sh" --skip-pull || update_rc=$?
  case "$update_rc" in
    124 | 137) failure="update.sh did not finish in $UPDATE_TIMEOUT s" ;;
    *) failure="update.sh failed (exit $update_rc)" ;;
  esac
  now="$(env_get APP_TAG)"
  if [[ "$update_rc" -ne 0 && "$now" == "$prev" ]] && health_ok; then
    log "$failure before the switch: $prev keeps serving"
    say "update failed before the switch to $short ($failure); $prev keeps serving. See journalctl -u mars-weekly-release"
    exit 1
  fi
  if [[ "$update_rc" -ne 0 ]]; then
    why="$failure"
  elif [[ "$now" != "${target:0:${#now}}" || -z "$now" ]]; then
    why="APP_TAG is not the released commit after update.sh"
  elif ! health_ok; then
    why="/health is not ok after the switch"
  elif ! smoke "$now" --require-search; then
    why="the smoke test failed"
  fi
  [[ -z "$why" ]] || rollback "$why"

  log "deployed $short"
  say "deployed $short (previous $prev):"$'\n'"$changes"
}

main "$@"; exit
