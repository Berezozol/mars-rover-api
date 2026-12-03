#!/usr/bin/env bash
# Forced command of the deploy key (authorized_keys: command="...deploy-entry.sh",restrict).
# GitHub Actions connects with that key and sends exactly one command:  deploy <40-hex SHA>
# Anything else is refused. Spec: docs/proposals/ci-cd-auto-deploy.md.
#
# Two parts in one file:
#   foreground  (the SSH session): validates the command, takes the deploy lock, checks the
#               commit, starts the worker detached (setsid, no controlling terminal, SIGHUP
#               ignored, output to a log file), then only waits and prints PUBLIC lines: step names
#               and the final result. The stdout and stderr of this script become the public
#               GitHub Actions log, so nothing else is printed: no health bodies, no paths, no text
#               of alembic, asyncpg or docker errors. The foreground uses ONLY code in this file
#               (it does not source lib.sh from the clone), so a merged commit cannot redefine its
#               checks; this is the part that a root-owned install outside the clone protects.
#   worker      (`deploy-entry.sh __worker <sha> <status-file>`, started by the foreground only):
#               the deployment itself; it sources lib.sh and runs update.sh from the clone, that
#               is from the merged commit. Its full output goes to $MARS_DIR/deploy-logs/deploy-*.log
#               (0600, the 20 newest kept). If the SSH session dies (job cancelled, timeout) the
#               worker finishes on its own, rollback and Telegram message included.
#
# What the foreground decides:
#   * only the current tip of origin/master is ever deployed (a requested older commit that is in
#     master deploys the tip instead; one that is already contained in the running version is
#     "already deployed, OK"); the tip that is running and healthy is a no-op OK, so repeated
#     runs by anyone with Actions write cannot restart the app in a loop;
#   * a tip that failed and was rolled back is refused until a new commit arrives.
# Worker steps: fast-forward the clone, update.sh --skip-pull (build, backup, migrations, restart,
# /health), /health from the host, smoke.py inside the compose network against the app service,
# and on failure handle_failure(): before migrations everything is put back; a failed migration
# stops and alerts (clone and files restored, no database action); after migrations the previous
# image, compose files and clone are restored. The database is never restored automatically:
# migrations must be backward compatible.
#
# Lock: taken by the foreground (inline code, same semantics as mars_deploy_lock in lib.sh); the
# worker inherits fd 9 and MARS_DEPLOY_LOCK_HELD=1, so update.sh inside it does not deadlock. It is
# released when the worker exits. A manual update.sh or /release meanwhile exits 1 at once.
#
# Installed in the clone this script is changed by a commit; for a fixed front gate install it as a
# root-owned file outside the clone (deploy/README.md, "Auto deploy").
set -euo pipefail

ENTRY="$(readlink -f "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$ENTRY")" && pwd)"
MARS_DIR="${MARS_DIR:-/srv/mars}"
[[ -f "$SCRIPT_DIR/lib.sh" ]] || SCRIPT_DIR="$MARS_DIR/repo/deploy/vps"
REPO_DIR="${REPO_DIR:-$MARS_DIR/repo}"
BRANCH="master"
LOCAL_URL="http://127.0.0.1:8000"
SMOKE_URL="http://app:8000" # inside the compose network, against the app service
MARS_NET="${MARS_NET:-mars_default}"
HEALTH_TIMEOUT=120
STATE_DIR="$MARS_DIR/deploy-logs"
ENTRY_LOG="$STATE_DIR/entry.log"
FAILED_FILE="$STATE_DIR/failed-sha"
KEEP_LOGS=20
MAX_WAIT=1500 # seconds the foreground waits for the worker (the job timeout is 30 min)
# A hung build, migration or image must not hold the deploy lock for ever. UPDATE_TIMEOUT is shorter
# than MAX_WAIT so the foreground still sees the worker's own verdict. `timeout` signals the whole
# process group of the command (it is not run with --foreground), the --kill-after follows with KILL.
UPDATE_TIMEOUT=1200
SMOKE_TIMEOUT=180

# Messages to the SSH client (public): static text and validated hex only, never a path.
fail() { echo "deploy-entry: $*" >&2; exit 2; }

# git in the clone: no background gc that could keep fd 9 (the lock) open after the deploy.
g() { git -C "$REPO_DIR" -c gc.auto=0 -c maintenance.auto=false "$@" 9>&-; }

# ---------------------------------------------------------------------------------------------
# foreground (no lib.sh)
# ---------------------------------------------------------------------------------------------
fg_env_get() {
  local line
  line="$(grep -E "^$1=" "$MARS_DIR/.env" 2>/dev/null | tail -n 1 || true)"
  line="${line#*=}"
  line="${line//[\"\'$'\r']/}"
  printf '%s' "$line"
}

fg_lock() {
  local lock="$MARS_DIR/.deploy.lock"
  { exec 9>>"$lock"; } 2>/dev/null || fail "cannot open the deploy lock file (it must belong to the deploy user)"
  flock -n 9 || { echo "deploy-entry: another deployment or update is running; try again later" >&2; exit 1; }
  export MARS_DEPLOY_LOCK_HELD=1
}

foreground() {
  umask 077
  trap '' HUP PIPE
  local cmd="${SSH_ORIGINAL_COMMAND:-}" sha short tip tip_short tag deployed=""
  [[ "$cmd" != *$'\n'* && "$cmd" != *$'\r'* ]] || fail "refused: multi-line command"
  [[ "$cmd" =~ ^deploy\ ([0-9a-f]{40})$ ]] || fail "refused: expected exactly 'deploy <40-hex sha>'"
  sha="${BASH_REMATCH[1]}"
  short="${sha:0:12}"

  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  fg_lock
  [[ ! -f "$ENTRY_LOG" || "$(stat -c %s "$ENTRY_LOG")" -lt 1048576 ]] || : >"$ENTRY_LOG"

  [[ -d "$REPO_DIR/.git" ]] || fail "the git clone is missing on the server"
  g fetch --quiet origin "$BRANCH" 2>>"$ENTRY_LOG" || fail "git fetch failed (details in the server log)"
  g cat-file -e "$sha^{commit}" 2>/dev/null || fail "refused: unknown commit $short"
  tip="$(g rev-parse --verify "origin/$BRANCH^{commit}")"
  [[ "$tip" =~ ^[0-9a-f]{40}$ ]] || fail "cannot read the tip of $BRANCH"
  tip_short="${tip:0:12}"
  g merge-base --is-ancestor "$sha" "$tip" || fail "refused: $short is not in origin/$BRANCH"

  # What is running now: the commit of APP_TAG, if the clone knows it.
  tag="$(fg_env_get APP_TAG)"
  if [[ "$tag" =~ ^[0-9a-f]{12}$ ]]; then
    deployed="$(g rev-parse --verify "$tag^{commit}" 2>/dev/null || true)"
  fi
  if [[ -n "$deployed" && "$sha" != "$deployed" ]] && g merge-base --is-ancestor "$sha" "$deployed"; then
    echo "RESULT OK already deployed: $short is contained in the running version ${deployed:0:12}"
    return 0
  fi
  if [[ "$deployed" == "$tip" ]] && curl -fsS -m 5 -o /dev/null "$LOCAL_URL/health" 2>/dev/null; then
    echo "RESULT OK already deployed: $tip_short is running and healthy"
    return 0
  fi
  if [[ -f "$FAILED_FILE" && "$(cat "$FAILED_FILE")" == "$tip" ]]; then
    echo "RESULT FAILED $tip_short failed before and was rolled back; push a new commit to master (the operator runbook says how to retry the same one)"
    return 1
  fi
  [[ "$sha" == "$tip" ]] || echo "INFO requested $short, deploying the current tip $tip_short"
  sha="$tip"
  short="$tip_short"

  # Keep the newest KEEP_LOGS logs and status files.
  local pattern
  for pattern in 'deploy-*.log' 'status-*'; do
    # shellcheck disable=SC2012
    ls -1t "$STATE_DIR"/$pattern 2>/dev/null | tail -n +"$((KEEP_LOGS + 1))" | xargs -r rm -f -- || true
  done

  local stamp status log
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  status="$STATE_DIR/status-$stamp-$short"
  log="$STATE_DIR/deploy-$stamp-$short.log"
  : >"$status"
  : >"$log"

  # Detached: new session, no terminal, stdin closed, output to the log. It inherits fd 9 (the
  # lock) and MARS_DEPLOY_LOCK_HELD=1, and keeps running if this session is gone.
  setsid bash "$ENTRY" __worker "$sha" "$status" </dev/null >>"$log" 2>&1 &
  local pid_wait=0

  echo "deploy $short: started (full log stays on the server)" || true
  local printed=0 worker_pid="" line n result="" start=$SECONDS
  while :; do
    n=0
    while IFS= read -r line; do
      n=$((n + 1))
      (( n > printed )) || continue
      case "$line" in
        "PID "*) worker_pid="${line#PID }" ;;
        "STEP "* | "INFO "*) echo "$line" || true ;;
        "RESULT "*) result="$line" ;;
      esac
    done <"$status"
    printed=$n
    [[ -z "$result" ]] || break
    if [[ -z "$worker_pid" ]]; then
      pid_wait=$((pid_wait + 1))
      (( pid_wait < 30 )) || { result="RESULT FAILED the worker did not start (see the server log)"; break; }
    elif ! kill -0 "$worker_pid" 2>/dev/null; then
      # It may have written its result just before exiting: read the file once more.
      sleep 1
      result="$(grep '^RESULT ' "$status" | tail -n 1 || true)"
      : "${result:=RESULT FAILED the worker ended without a result (see the server log)}"
      break
    fi
    (( SECONDS - start < MAX_WAIT )) || { result="RESULT UNKNOWN still running after ${MAX_WAIT}s; it continues on the server (see its log)"; break; }
    sleep 2
  done
  echo "$result" || true
  [[ "$result" == "RESULT OK"* ]]
}

# ---------------------------------------------------------------------------------------------
# worker (sources lib.sh and runs update.sh of the merged commit)
# ---------------------------------------------------------------------------------------------
STATUS=""
sha="" short="" prev_tag="" prev_sha=""

emit() { printf '%s\n' "$*" >>"$STATUS"; }

# Final result: the last line of the status file (the foreground prints it) and the log.
finish() {
  local code="$1"
  shift
  log "$*"
  emit "RESULT $*"
  exit "$code"
}

# Clone and live copies of compose.yml, Caddyfile and db-roles.sql back to the previous commit.
restore_state() {
  g checkout --quiet "$BRANCH" || return 1
  g reset --keep --quiet "$prev_sha" || { log "WARNING: could not move the clone back to $prev_sha"; return 1; }
  # cp over the existing file keeps its inode: the Caddyfile is bind-mounted as a single file.
  cp "$REPO_DIR/deploy/vps/compose.yml" "$MARS_DIR/compose.yml"
  cp "$REPO_DIR/deploy/vps/db-roles.sql" "$MARS_DIR/db-roles.sql"
  cp "$REPO_DIR/deploy/vps/Caddyfile" "$MARS_DIR/Caddyfile"
  chmod 644 "$MARS_DIR/Caddyfile"
}

# The database container with the RESTORED compose file: a PR that broke the db service must not
# leave the database down while the log says "unchanged".
restore_db() {
  if mars_compose up -d --wait db; then
    return 0
  fi
  log "WARNING: the database container did not come up with the restored compose file"
  notify "deploy of $short: the database container did NOT come up after the restore; check the server now"
  return 1
}

# $1 = what failed (public text), $2 = stage: 0 before update.sh, 1..7 the step of update.sh,
# 8 /health afterwards, 9 smoke.py. What is safe to undo automatically:
#   0-4  nothing in the database or the running app changed: clone and files put back, db up;
#   5    a migration failed: the database may be partly migrated. Clone and files are put back,
#        NO action on the database or the app (the old one still runs); alert;
#   6-9  migrations are applied, the new app was started: previous image, files and clone back.
handle_failure() {
  local what="$1" stage="$2" dbnote=""
  trap - ERR
  set +e
  log "FAILED: $what (stage $stage)"
  # A timed-out or killed update.sh can leave `alembic upgrade` running in its one-off container.
  # Stop it and wait for it to exit BEFORE anything else, and before the lock is released (the
  # worker exits only after this function): otherwise the next deploy could start a second one.
  if ! mars_migrate_stop; then
    notify "deploy of $short FAILED at $what and the migrate container ($MIGRATE_NAME) did NOT stop. The lock is released but the next deploy refuses while it lives: docker rm -f $MIGRATE_NAME, check the database, then re-run."
    finish 1 "FAILED $what; the migration container did not stop, the operator must act (deploy/README.md Incidents)."
  fi
  # failed-sha makes the next run of the same tip refuse. Only for stages 5-9 (migrations may have
  # run, the new app was started): the same commit needs a look before it is tried again. A failure
  # at 0-4 (fetch, build, compose files, backup: nothing changed) is treated as transient, a re-run
  # of Deploy simply tries again.
  local retry_note="" retry_pub=" A re-run of Deploy tries again."
  if (( stage >= 5 )); then
    printf '%s\n' "$sha" >"$FAILED_FILE"
    retry_note=" To retry the same commit after a fix: as the deploy user rm $FAILED_FILE, then re-run Deploy (or push a new commit)."
    retry_pub=" The same commit is refused until the failed-sha marker on the server is removed (deploy/README.md, Auto deploy) or a new commit is pushed."
  fi
  if (( stage <= 5 )); then
    restore_state
    if (( stage >= 3 )); then
      restore_db || dbnote=" The database container did not come up: the operator must act."
    fi
    if (( stage == 5 )); then
      notify "deploy of $short FAILED at $what. NOT rolled back: the database may be partly migrated, the old app still runs; clone and compose files restored to ${prev_sha:0:12}. Read the log in $STATE_DIR; then fix forward or restore the pre-update backup (restore.sh) - only with the owner's decision.$dbnote$retry_note"
      finish 1 "FAILED $what; the database may be partly migrated, the old app still runs, NO automatic database action; the operator must act (server log, deploy/README.md Incidents).$dbnote$retry_pub"
    fi
    notify "deploy of $short FAILED at $what; nothing was deployed, clone and compose files restored to ${prev_sha:0:12}. Log: $STATE_DIR.$dbnote$retry_note"
    finish 1 "FAILED $what; nothing was deployed, the running version is unchanged.$dbnote$retry_pub"
  fi
  if [[ "$prev_tag" =~ ^[0-9a-f]{12}$ ]] && docker image inspect "mars-rover-api:$prev_tag" >/dev/null 2>&1; then
    log "ROLLBACK to $prev_tag (commit ${prev_sha:0:12})"
    restore_state
    restore_db || dbnote=" The database container did not come up."
    sed -i "s/^APP_TAG=.*/APP_TAG=$prev_tag/" "$ENV_FILE"
    export APP_TAG="$prev_tag"
    mars_compose up -d app
    mars_compose up -d caddy
    mars_compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
    local deadline=$((SECONDS + 60)) healthy="health OK"
    until curl -fsS -m 5 -o /dev/null "$LOCAL_URL/health" 2>/dev/null; do
      if (( SECONDS >= deadline )); then healthy="HEALTH STILL FAILING"; break; fi
      sleep 3
    done
    notify "deploy of $short FAILED at $what: rolled back to $prev_tag, $healthy. The migrations stay applied (they must be backward compatible).$dbnote$retry_note"
    finish 1 "ROLLED BACK to $prev_tag after a failure at $what, $healthy; migrations stay applied.$dbnote$retry_pub"
  fi
  notify "deploy of $short FAILED at $what; no previous image to roll back to, check the server.$retry_note"
  finish 1 "FAILED $what; no previous image to roll back to, the operator must act (see the server log).$retry_pub"
}

worker() {
  sha="${1:-}"
  STATUS="${2:-}"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || fail "worker: bad sha"
  [[ "$STATUS" == "$STATE_DIR"/status-* && -f "$STATUS" ]] || fail "worker: bad status file"
  short="${sha:0:12}"
  trap '' HUP PIPE
  umask 077
  emit "PID $$"
  # shellcheck source=lib.sh
  . "$SCRIPT_DIR/lib.sh"
  mars_deploy_lock # a no-op here: the lock is inherited from the foreground
  export MARS_STATUS_FILE="$STATUS"

  # A live migration container (a previous deploy that was killed, a manual run): refuse, do not
  # start a second alembic. Nothing was changed yet, so no failed-sha and no restore.
  if mars_migrate_alive; then
    notify "deploy of $short REFUSED: a migrate container ($MIGRATE_NAME) is still there. Check it (docker logs $MIGRATE_NAME), wait for it or docker rm -f it, then re-run Deploy."
    finish 1 "FAILED refused: a migration container is still running or left over on the server (deploy/README.md Incidents); nothing was changed. A re-run after the operator has cleared it retries."
  fi

  prev_tag="$(env_get APP_TAG)"
  prev_sha="$(g rev-parse HEAD)"
  [[ "$prev_sha" =~ ^[0-9a-f]{40}$ ]] || finish 1 "FAILED cannot read the clone state"
  log "Deploy $short (previous image tag: ${prev_tag:-none}, previous commit ${prev_sha:0:12})"
  notify "deploy started: $short"

  # 1. the exact commit
  emit "STEP 0 clone"
  if ! { g checkout --quiet "$BRANCH" && g merge --ff-only "$sha"; }; then
    handle_failure "step clone (cannot fast-forward to $short)" 0
  fi
  [[ "$(g rev-parse HEAD)" == "$sha" ]] \
    || handle_failure "step clone (the clone is ahead of $short; refusing to deploy an older commit)" 0

  # 2. update.sh writes "STEP n/7 <label>" lines to $MARS_STATUS_FILE; its output goes to the log.
  # update.sh sends its own "update FAILED" Telegram message.
  if ! timeout --kill-after=30 "$UPDATE_TIMEOUT" "$SCRIPT_DIR/update.sh" --skip-pull; then
    local last num label
    last="$(grep '^STEP [1-7]/7 ' "$STATUS" | tail -n 1 || true)"
    num="${last#STEP }"
    num="${num%%/*}"
    label="${last#STEP ?/7 }"
    [[ "$num" =~ ^[1-7]$ ]] || { num=0; label="update.sh"; }
    handle_failure "step $num/7 ${label:-update.sh}" "$num"
  fi

  # 3. checks. The tag is the one update.sh wrote to .env, not a recomputed short sha.
  local new_tag
  new_tag="$(env_get APP_TAG)"
  [[ "$new_tag" =~ ^[0-9a-f]{7,40}$ ]] || handle_failure "step check (APP_TAG after the update is not a commit tag)" 8
  emit "STEP 8 health check (local)"
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  until curl -fsS -m 5 -o /dev/null "$LOCAL_URL/health" 2>/dev/null; do
    (( SECONDS < deadline )) || handle_failure "health check (no answer within ${HEALTH_TIMEOUT}s)" 8
    sleep 3
  done
  emit "STEP 9 smoke test (compose network)"
  # smoke.py needs httpx, which the application image already has. The container joins the compose
  # network and talks to the app service only: NOT --network host, which would put everything on
  # the host loopback (Caddy's admin API on :2019, with the TLS keys) within reach of the image of
  # the commit being tested. Coverage lost: the checks through Caddy (HTTPS, redirects' scheme,
  # security headers); the public smoke test of the workflow does those afterwards. Its output goes
  # to the log, not to the public job log.
  public="$(env_get PUBLIC_BASE_URL)"
  # A hung image must not hold the lock: timeout stops the client, the named container is then
  # removed by hand (killing `docker run` does not stop the container).
  local smoke_name="mars-smoke-$short"
  # A worker killed during an earlier smoke run leaves the name taken: clear it first.
  docker rm -f "$smoke_name" >/dev/null 2>&1 || true
  if ! timeout --kill-after=10 "$SMOKE_TIMEOUT" docker run --rm --name "$smoke_name" \
    --network "$MARS_NET" --read-only --cap-drop ALL --pids-limit 256 \
    --security-opt no-new-privileges --memory 256m \
    -v "$REPO_DIR/deploy/smoke.py:/smoke.py:ro" \
    "mars-rover-api:$new_tag" python /smoke.py "$SMOKE_URL" ${public:+--public-url "$public"}; then
    docker rm -f "$smoke_name" >/dev/null 2>&1 || true
    handle_failure "smoke test (compose network)" 9
  fi

  rm -f "$FAILED_FILE"
  notify "deployed: $short"
  finish 0 "OK deployed $short"
}

main() {
  case "${1:-}" in
    "") foreground ;;
    __worker) shift; worker "$@" ;;
    *) fail "refused: unexpected argument" ;;
  esac
}

main "$@"
exit $?
