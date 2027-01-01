#!/usr/bin/env bash
# Shared helpers of the VPS scripts (sourced, not executed). Layout on the server:
#   /srv/mars/compose.yml, Caddyfile, db-roles.sql   live copies (update.sh refreshes them)
#   /srv/mars/.env, secrets/pg_owner_password        secrets (chmod 600 / 700)
#   /srv/mars/backups/                         pg_dump archives, backup.log
#   /srv/mars/www/<tag>/, www/current -> <tag>  web interface files of each release, served by
#                                              Caddy (mounted read-only into it)
#   /srv/mars/repo/                            git clone of the project (scripts live here)
# MARS_DIR overrides the base directory (for a rehearsal copy).

MARS_DIR="${MARS_DIR:-/srv/mars}"
MARS_PROJECT="${MARS_PROJECT:-mars}"
BACKUP_DIR="${BACKUP_DIR:-$MARS_DIR/backups}"
ENV_FILE="$MARS_DIR/.env"
COMPOSE_FILE="$MARS_DIR/compose.yml"
WWW_DIR="${WWW_DIR:-$MARS_DIR/www}"

# docker compose bound to the live directory (reads .env there for interpolation).
mars_compose() {
  docker compose -p "$MARS_PROJECT" -f "$COMPOSE_FILE" --project-directory "$MARS_DIR" "$@"
}

# One release operation at a time: update.sh and publish-frontend.sh both move www/current and
# recreate the app, so running them together could leave the link and the app out of step. The
# lock is flock(1) on $MARS_DIR/.deploy.lock, held on file descriptor 9 until the script exits;
# the second one refuses at once (no waiting). The scripts do not call each other (they share
# these functions), so there is no self-deadlock. Call it once, near the top, before any change.
# The one exception: weekly-release.sh holds the lock and runs update.sh / publish-frontend.sh with
# MARS_DEPLOY_LOCK_HELD=1; they inherit fd 9, on which flock succeeds again. The variable counts
# only when fd 9 really is the lock file.
mars_deploy_lock() {
  if [[ "${MARS_DEPLOY_LOCK_HELD:-}" == "1" && /proc/self/fd/9 -ef "$MARS_DIR/.deploy.lock" ]] \
    && flock -n 9 2>/dev/null; then
    return 0
  fi
  exec 9>"$MARS_DIR/.deploy.lock" || return 1
  flock -n 9 || {
    echo "another update.sh or publish-frontend.sh is running (lock $MARS_DIR/.deploy.lock): wait for it" >&2
    exit 1
  }
}

# Checks that every third-party image of the stack is pinned by digest (README, "Pin images").
# Usage: mars_require_pinned_images [--warn] [compose file]
#   default file: the live $COMPOSE_FILE; update.sh passes the file of the clone, before it is
#   copied, and keeps the hard stop (returns 1, so `set -e` / the ERR trap end the update).
#   --warn: print the problems as a warning and return 0 (restore.sh and the imports use it: a
#   false stop must never block an emergency restore or an import).
# Problems: `config` fails (broken compose, missing variable), no image is listed, a service
# resolves to an image without `@sha256:`. The exception is a service whose image the file
# itself writes as mars-rover-api:... (app, migrate: built locally). It is decided per
# service, not by counting lines, so an override such as CADDY_IMAGE=mars-rover-api:<tag> is
# caught. `--profile '*'` includes the `tools` profile (migrate). APP_TAG is always set when
# this file is sourced (update.sh exports the tag of its run).
# Gap: the check sees what compose resolves from this file and .env; a `docker compose up`
# typed by hand with other -f/-e options is not covered.
mars_require_pinned_images() {
  local warn=0
  if [[ "${1:-}" == "--warn" ]]; then warn=1; shift; fi
  _mars_pin_problems "$@" && return 0
  if [[ "$warn" -eq 1 ]]; then
    echo "WARNING: the pin check failed (above); continuing, this path must not be blocked" >&2
    return 0
  fi
  return 1
}

# Prints "<service> <image>" for every service with an image, from a compose YAML on stdin
# (the layout of `docker compose config` and of our compose.yml: services at 2 spaces, image at 4).
_mars_service_images() {
  awk '/^services:/{s=1;next} /^[^ #]/{s=0} s&&/^  [^ #]/{n=$1; sub(":","",n)} s&&/^    image:/{v=$2; gsub(/["'"'"']/,"",v); print n, v}'
}

# Body of the check; every failure is an explicit `return 1` (it may run inside `if`, where
# `set -e` does not apply).
_mars_pin_problems() {
  local file="${1:-$COMPOSE_FILE}" resolved svc img bad="" local_svcs
  resolved="$(docker compose -p "$MARS_PROJECT" -f "$file" --project-directory "$MARS_DIR" \
    --profile '*' config)" \
    || { echo "cannot read $file (docker compose config failed, see above)" >&2; return 1; }
  resolved="$(printf '%s\n' "$resolved" | _mars_service_images)"
  [[ -n "$resolved" ]] || { echo "docker compose config listed no images for $file" >&2; return 1; }
  # Services the file itself builds locally: literal `image: mars-rover-api:...`.
  local_svcs=" $(_mars_service_images <"$file" | awk 'index($2,"mars-rover-api:")==1{printf "%s ", $1}')"
  while read -r svc img; do
    [[ "$img" == *"@sha256:"* ]] && continue
    if [[ "$local_svcs" == *" $svc "* && "$img" == "mars-rover-api:$APP_TAG" ]]; then continue; fi
    bad+="$svc: $img"$'\n'
  done <<<"$resolved"
  if [[ -n "$bad" ]]; then
    echo "images not pinned by digest (set <tag>@sha256:<digest> in compose.yml or .env; README, \"Pin images\"):" >&2
    printf '%s' "$bad" >&2
    return 1
  fi
  return 0
}

# Umami (README, "12. Umami"): true only when .env says UMAMI_ENABLED=true (anything else = off).
mars_umami_enabled() {
  [[ "$(env_get UMAMI_ENABLED)" == "true" ]]
}

# Fails (message on stderr) when Umami is enabled but a secret is missing: compose.yml has no
# `:?` for them (it would stop every command while Umami is off).
mars_umami_check_env() {
  local k bad=0
  for k in UMAMI_DB_PASSWORD UMAMI_APP_SECRET STATS_BASIC_AUTH_HASH STATS_GATE_TOKEN; do
    if [[ -z "$(env_get "$k")" ]]; then
      echo "UMAMI_ENABLED=true but $k is empty in $ENV_FILE (README, \"12. Umami\")" >&2
      bad=1
    fi
  done
  # bcrypt with cost 4-6: every request that passes the pre-filter pays one hash, a high cost
  # would make a known user name an expensive target.
  if [[ -n "$(env_get STATS_BASIC_AUTH_HASH)" ]] && ! [[ "$(env_get STATS_BASIC_AUTH_HASH)" =~ ^\$2[aby]\$0[4-6]\$ ]]; then
    echo "STATS_BASIC_AUTH_HASH must be a bcrypt hash of cost 04-06 (caddy hash-password --bcrypt-cost 4 --plaintext '<password>'; single quotes in .env)" >&2
    bad=1
  fi
  # The user name feeds the pre-filter of basic auth (mars_stats_basic_prefix): printable, and
  # "<user>:" a whole number of 3-byte base64 groups, so that the filter matches the user exactly.
  if ! mars_stats_basic_prefix >/dev/null; then
    echo "STATS_BASIC_AUTH_USER must be [A-Za-z0-9_.-] and its length + 1 a multiple of 3 (5 or 8 or 11 characters: stats, admin, mars-ops)" >&2
    bad=1
  fi
  # The gate cookie value goes into a Caddy regular expression: lower-case hex, 32 random bytes.
  if [[ -n "$(env_get STATS_GATE_TOKEN)" ]] && ! [[ "$(env_get STATS_GATE_TOKEN)" =~ ^[0-9a-f]{64}$ ]]; then
    echo "STATS_GATE_TOKEN must be 64 lower-case hex characters (openssl rand -hex 32)" >&2
    bad=1
  fi
  return "$bad"
}

# Stable base64 prefix of the Authorization header's credentials: base64("<user>:") cut at a whole
# number of 3-byte groups (the rest depends on the password). The Caddyfile of stats.solindex.net
# answers 401 without hashing to any other Authorization header (README, "12. Umami", "basic auth
# cost"). Prints the prefix; fails (prints nothing) when the user is no good for it. Only the
# user name whose "<user>:" is a multiple of 3 bytes gives an exact match (longer names would share
# the prefix with others; they would still be refused, but by a hash).
mars_stats_basic_prefix() {
  local LC_ALL=C user n
  user="$(env_get STATS_BASIC_AUTH_USER)"
  user="${user:-stats}"
  [[ "$user" =~ ^[A-Za-z0-9_.-]+$ ]] || return 1
  n=$(( ${#user} + 1 ))
  (( n % 3 == 0 )) || return 1
  printf '%s:' "$user" | base64 -w0
}

# update.sh keeps the prefix in .env as well, so that a plain `docker compose up -d` typed by hand
# (which does not source this file) recreates Caddy with the same value instead of locking the panel.
mars_umami_write_prefix() {
  local p
  p="$(mars_stats_basic_prefix)" || return 1
  if grep -q '^STATS_BASIC_AUTH_PREFIX=' "$ENV_FILE"; then
    sed -i "s|^STATS_BASIC_AUTH_PREFIX=.*|STATS_BASIC_AUTH_PREFIX=$p|" "$ENV_FILE"
  else
    printf '\nSTATS_BASIC_AUTH_PREFIX=%s\n' "$p" >>"$ENV_FILE"
  fi
}

# The Caddyfile carries the site block stats.solindex.net as soon as it is released; Caddy then asks
# Let's Encrypt for its certificate and retries (log noise, rate limits) until the DNS records exist.
# Refuses to go on (README, "12. Umami", step 1) while the name does not resolve to an IPv4 address;
# a missing IPv6 address is only a warning. getent uses the resolver of the host, like Caddy.
mars_umami_check_dns() {
  local host="${STATS_HOST:-$(env_get STATS_HOST)}"
  host="${host:-stats.solindex.net}"
  if ! getent ahostsv4 "$host" >/dev/null 2>&1; then
    echo "DNS: $host has no A record yet: create A and AAAA records first (README, \"12. Umami\", step 1)" >&2
    return 1
  fi
  getent ahostsv6 "$host" >/dev/null 2>&1 || echo "WARNING: $host has no AAAA record (README, \"12. Umami\", step 1)" >&2
  return 0
}

# Privacy hardening of the Umami database (trigger: country only). Needs Umami started once
# (its migrations create the tables). Idempotent. Runs as the role `umami`, not as the superuser:
# the owner of the tables can replace the trigger function, so it must not run with superuser rights.
mars_umami_harden() {
  local dir
  dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  mars_compose exec -T db psql -U umami -d umami -q -v ON_ERROR_STOP=1 -f - <"$dir/umami-harden.sql"
}

# Value of KEY from .env without sourcing the file (no code execution, no quotes handling
# beyond stripping one pair of surrounding quotes). Prints nothing when unset or commented out.
env_get() {
  local key="$1" line
  line="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%$'\r'}"
  if [[ "$line" =~ ^\"(.*)\"$ || "$line" =~ ^\'(.*)\'$ ]]; then
    line="${BASH_REMATCH[1]}"
  fi
  printf '%s' "$line"
}

# compose.yml interpolates APP_TAG in every command, even for db-only ones. The tag comes from
# the environment (update.sh), else from .env; before the first update.sh a placeholder keeps
# db-only commands (backup, restore) working.
APP_TAG="${APP_TAG:-$(env_get APP_TAG)}"
export APP_TAG="${APP_TAG:-none}"

log() {
  printf '%s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S')" "$*"
}

# Telegram message through the same bot as the application alerts (TELEGRAM_BOT_TOKEN and
# TELEGRAM_CHAT_ID in .env). Silent no-op without them. The token goes to curl through
# stdin (--config -), so it is not visible in the process list.
notify() {
  local text="$1" token chat base
  token="$(env_get TELEGRAM_BOT_TOKEN)"
  chat="$(env_get TELEGRAM_CHAT_ID)"
  base="$(env_get TELEGRAM_API_BASE)"
  base="${base:-https://api.telegram.org}"
  [[ -n "$token" && -n "$chat" ]] || return 0
  curl -fsS -m 20 -o /dev/null --config - \
    --data-urlencode "chat_id=${chat}" \
    --data-urlencode "text=[mars-vps] ${text}" \
    <<<"url = \"${base}/bot${token}/sendMessage\"" \
    || log "WARNING: could not send the Telegram message"
}

# Newest dump in BACKUP_DIR (full path) or nothing.
latest_dump() {
  local f
  f="$(ls -1 "$BACKUP_DIR"/mars-*.dump 2>/dev/null | sort | tail -n 1 || true)"
  printf '%s' "$f"
}

# Import of a dataset export file (rad-import.sh, weather-import.sh): status, backup, import,
# status. KIND is the app.cli command (rad or weather); the rest are the script's arguments:
#   [--no-backup] [--force] PATH
# The import is idempotent (an identical file changes nothing), so a repeat is safe. The file
# is mounted read-only into a one-off container: the root file system of `app` is read-only.
# The backup before it is BACKUP_KIND=pre-import (its own rotation, 2 kept).
# Exit code: 0 done (or --help), 1 the app refused the file (far fewer sols than the database:
# use --force), 2 bad arguments, an invalid file or the lock is taken, 4 a step failed before
# the app could judge (db did not start, backup, docker or the container itself).
mars_import_dataset() {
  local kind="$1" backup=1 force=() path="" arg rc out usage mode
  shift
  usage="usage: ${0##*/} [--no-backup] [--force] PATH"
  for arg in "$@"; do
    case "$arg" in
      --no-backup) backup=0 ;;
      --force) force=(--force) ;;
      -h | --help) echo "$usage"; return 0 ;;
      -*) echo "unknown option: $arg ($usage)" >&2; return 2 ;;
      *) [[ -z "$path" ]] || { echo "only one PATH is accepted" >&2; return 2; }; path="$arg" ;;
    esac
  done
  [[ -n "$path" ]] || { echo "$usage" >&2; return 2; }
  [[ -f "$path" && -r "$path" ]] || { echo "file not found or not readable: $path" >&2; return 2; }
  path="$(realpath -e -- "$path")" || { echo "cannot resolve the path: $path" >&2; return 2; }
  case "$path" in
    *:* | *,*) echo "the path must not contain ':' or ',' (docker volume syntax): $path" >&2; return 2 ;;
  esac
  # The container runs as uid 10001: the file must be readable by others.
  mode="$(stat -c %a -- "$path")"
  if (( ((8#$mode) & 4) == 0 )); then
    echo "the file is not world-readable (the container runs as uid 10001): chmod 644 $path" >&2
    return 2
  fi
  mars_require_pinned_images --warn
  log "Import of $path into the $kind data (project $MARS_PROJECT)"
  mars_compose up -d --wait db >/dev/null || { log "FAILED: the db container did not become healthy"; return 4; }
  log "--- $kind status before"
  mars_compose run --rm --no-deps -T app python -m app.cli "$kind" status \
    || { log "FAILED: $kind status (docker, compose or the database)"; return 4; }
  if [[ "$backup" -eq 1 ]]; then
    log "--- backup before the import (pre-import kind, 2 kept; --no-backup skips it)"
    BACKUP_KIND=pre-import "$(dirname "${BASH_SOURCE[0]}")/backup.sh" \
      || { log "FAILED: the backup (nothing was imported)"; return 4; }
  else
    log "--- backup skipped (--no-backup)"
  fi
  log "--- $kind import"
  out="$(mktemp)"
  set +e
  mars_compose run --rm -T -v "$path:/in/x.jsonl.gz:ro" app \
    python -m app.cli "$kind" import --input /in/x.jsonl.gz "${force[@]}" 2>&1 | tee "$out"
  rc="${PIPESTATUS[0]}"
  set -e
  case "$rc" in
    0) ;;
    1)
      if grep -q 'use --force' "$out"; then
        rm -f "$out"
        log "IMPORT REFUSED: the file has far fewer sols than the database. Check that it is the right file; if so, repeat with --force"
        return 1
      fi
      rm -f "$out"
      log "IMPORT FAILED with exit code 1 before the app judged the file (docker, compose or a crash): see the output above"
      return 4
      ;;
    2) rm -f "$out"; log "IMPORT FAILED: invalid file or another import/sync holds the lock (exit code 2)"; return 2 ;;
    *) rm -f "$out"; log "IMPORT FAILED with exit code $rc (docker or the container)"; return 4 ;;
  esac
  rm -f "$out"
  log "--- $kind status after"
  mars_compose run --rm --no-deps -T app python -m app.cli "$kind" status \
    || { log "WARNING: the import is done but $kind status failed"; return 4; }
  log "Import done. The file can be deleted: rm $path"
}

# Alembic as the schema owner `mars` (one-off container `migrate`, owner password from the
# secret file; the running app uses the restricted role mars_app).
mars_migrate() {
  mars_compose run --rm --no-deps migrate
}

# Create/refresh the mars_app role and its grants (idempotent). Run after every migration and
# after a restore; needs the db container running. APP_DB_PASSWORD is in the db container's
# own environment, so no secret is passed on a command line.
mars_apply_roles() {
  local dir
  dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  mars_compose exec -T db psql -U mars -d mars -q -v ON_ERROR_STOP=1 -f - <"$dir/db-roles.sql"
}

# Web interface of a release for Caddy. The files are the ones inside the app image of the same
# tag (/app/frontend/dist), so index.html and /assets of one release always belong together
# and match what the app itself would serve (the fallback when `current` is missing).
#
# Stage: copy them out of the image into $WWW_DIR/<tag> (once; an existing directory with an
# index.html is kept). Needs the image mars-rover-api:<tag>. Nothing the visitors see changes.
# A tag becomes a directory name under $WWW_DIR: no "current" (the link), no leading "." (our
# temporary names) or "-", only the characters of a Docker tag.
mars_valid_tag() {
  [[ "$1" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ && "$1" != "current" ]] || {
    echo "invalid release tag: '$1'" >&2
    return 1
  }
}

# CSP hash check of a staged release (the policy of the web interface is enforced: an inline script
# whose hash is not in the Caddyfile is blocked by every browser). Runs frontend/scripts/check-csp.mjs
# of the repo clone in the pinned Node image of the Dockerfile frontend stage (no network, read-only,
# unprivileged user) on $WWW_DIR/<tag> against <caddyfile> (default: the live $MARS_DIR/Caddyfile).
# Returns non-zero when a hash is missing, no policy is found, or the check cannot run. The Node
# image must be local (--pull=never); if it is not, it is pulled once by its digest.
# The container runs as 65534: the scripts of the clone, the Caddyfile and the staged files must be
# readable by "others" (staging chmods the release; the clone and the Caddyfile are 0644 by default).
mars_check_csp() {
  local tag="$1" caddyfile="${2:-$MARS_DIR/Caddyfile}" repo="${REPO_DIR:-$MARS_DIR/repo}" image
  mars_valid_tag "$tag" || return 1
  image="$(sed -n 's/^FROM \(node:[^ ]*\).*/\1/p' "$repo/Dockerfile" | head -n 1)"
  if [[ "$image" != node:*@sha256:* ]]; then
    echo "cannot find the pinned node image in $repo/Dockerfile" >&2
    return 1
  fi
  if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "node image $image is not local: pulling it by its pinned digest"
    docker pull --quiet "$image" >/dev/null || { echo "cannot pull $image" >&2; return 1; }
  fi
  docker run --rm --pull=never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user 65534:65534 \
    -v "$repo/frontend/scripts:/check:ro" \
    -v "$WWW_DIR/$tag:/dist:ro" \
    -v "$caddyfile:/Caddyfile:ro" \
    "$image" node /check/check-csp.mjs --caddyfile /Caddyfile --dist /dist || {
    echo "CSP check failed: an inline script of release $tag is not allowed by the policy in $caddyfile (add its hash to web_csp in deploy/vps/Caddyfile)" >&2
    return 1
  }
}

mars_stage_frontend() {
  local tag="$1" dir="$WWW_DIR/$1" tmp cid
  mars_valid_tag "$tag" || return 1
  mkdir -p "$WWW_DIR"
  chmod 755 "$WWW_DIR"
  if [[ -f "$dir/index.html" ]]; then
    return 0
  fi
  tmp="$(mktemp -d "$WWW_DIR/.stage.XXXXXX")"
  cid="$(docker create --pull=never "mars-rover-api:$tag")" || { rm -rf "$tmp"; return 1; }
  if ! docker cp "$cid:/app/frontend/dist/." "$tmp/"; then
    docker rm "$cid" >/dev/null 2>&1 || true
    rm -rf "$tmp"
    echo "cannot copy /app/frontend/dist out of mars-rover-api:$tag (image built without the web interface?)" >&2
    return 1
  fi
  docker rm "$cid" >/dev/null
  if [[ ! -f "$tmp/index.html" ]]; then
    rm -rf "$tmp"
    echo "mars-rover-api:$tag has no index.html in /app/frontend/dist" >&2
    return 1
  fi
  # Caddy's file_server follows symlinks out of its root, and the Caddy container also holds
  # /data (ACME account and keys): a build with anything but regular files and directories
  # (links, devices, sockets, pipes) is refused.
  if [[ -n "$(find "$tmp" ! -type f ! -type d -print -quit)" ]]; then
    rm -rf -- "$tmp"
    echo "mars-rover-api:$tag has something other than regular files and directories in /app/frontend/dist: refused" >&2
    return 1
  fi
  # Caddy runs without CAP_DAC_OVERRIDE: the files must be readable by others.
  chmod -R u+rwX,go+rX "$tmp"
  rm -rf "$dir"
  mv -T "$tmp" "$dir"
}

# Activate: point $WWW_DIR/current at <tag> (a relative link, so it resolves inside the
# directory Caddy sees at /srv/www). The rename is atomic: a request gets the old release or the
# new one, never a mixture. Caddy needs no reload.
mars_activate_frontend() {
  local tag="$1"
  mars_valid_tag "$tag" || return 1
  [[ -f "$WWW_DIR/$tag/index.html" ]] || { echo "release $tag is not staged in $WWW_DIR" >&2; return 1; }
  ln -sfn "$tag" "$WWW_DIR/.current.new"
  mv -T "$WWW_DIR/.current.new" "$WWW_DIR/current"
}

# Delete staged releases whose app image is gone (the same retention as the images) and
# leftovers of an interrupted stage. The active one is never touched.
mars_prune_frontend() {
  local d tag active
  active="$(basename -- "$(readlink "$WWW_DIR/current" 2>/dev/null || true)")"
  rm -rf "$WWW_DIR"/.stage.* 2>/dev/null || true
  for d in "$WWW_DIR"/*/; do
    d="${d%/}"
    # The glob also matches the `current` link; with a trailing slash rm would follow it and
    # empty the active release. Links are never deleted here.
    [[ -L "$d" || ! -d "$d" ]] && continue
    tag="$(basename "$d")"
    [[ "$tag" == "current" || "$tag" == "$active" || "$d" -ef "$WWW_DIR/current" ]] && continue
    docker image inspect "mars-rover-api:$tag" >/dev/null 2>&1 || rm -rf -- "$d"
  done
}

# compose.yml hands this to Caddy (STATS_BASIC_AUTH_PREFIX; the shell wins over .env, so every script
# that sources this file passes the fresh value). `!` is no base64 character: with a bad user name
# the panel refuses every login (fail closed).
STATS_BASIC_AUTH_PREFIX="$(mars_stats_basic_prefix 2>/dev/null || true)"
export STATS_BASIC_AUTH_PREFIX="${STATS_BASIC_AUTH_PREFIX:-!}"
