#!/usr/bin/env bash
# Host and stack check for Telegram alerts (systemd timer mars-hostcheck.timer, every 5 min).
# Checks: disk, memory, the three containers (running and healthy; umami too while enabled), /health of the app,
# the nftables per-client limits (table inet mars_limits loaded), HTTPS through Caddy with real
# certificate validation, age of the newest backup.
# Alert rules: a message when the set of problems changes, a reminder every 6 hours while it
# lasts, and "OK again" when it clears. The exit code is always 0 unless the script itself
# breaks (a failing check is the message, not a failed unit).
#
# Test an alert: HOSTCHECK_TEST=1 host-check.sh   (reports a fake problem, then clears it)
#   or lower a threshold for one run: DISK_WARN_PCT=1 host-check.sh
# Thresholds (environment): DISK_WARN_PCT (85), MEM_AVAIL_MIN_PCT (10),
#   TILES_MAX_MB (40960, size of /srv/mars/tiles from tiles/.size_mb, written by publish-tiles.sh;
#   README "Basemap tiles" and "Global basemap"), INODE_FREE_MIN_PCT (50, free inodes of the tiles volume),
#   (also: any file in /srv/mars/incoming older than 24 h raises an alert),
#   UMAMI_DB_WARN_GB (5) and UMAMI_DB_STOP_GB (10): size of the database `umami` (environment or
#   .env; above the second Umami is stopped, README section 12),
#   BACKUP_MAX_AGE_HOURS (192 = 8 days), BACKUP_PULL_MAX_AGE_HOURS (216 = 9 days), PUBLIC_HOST (api.solindex.net).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

DISK_WARN_PCT="${DISK_WARN_PCT:-85}"
MEM_AVAIL_MIN_PCT="${MEM_AVAIL_MIN_PCT:-10}"
TILES_MAX_MB="${TILES_MAX_MB:-40960}"  # two versions of the global layer "mars" (~16 GB each) + rovers + headroom
INODE_FREE_MIN_PCT="${INODE_FREE_MIN_PCT:-50}"  # ~690 thousand files per global version
BACKUP_MAX_AGE_HOURS="${BACKUP_MAX_AGE_HOURS:-192}"  # 8 days: backups are weekly
BACKUP_PULL_MAX_AGE_HOURS="${BACKUP_PULL_MAX_AGE_HOURS:-216}"  # 9 days
PUBLIC_HOST="${PUBLIC_HOST:-api.solindex.net}"
UMAMI_DB_WARN_GB="${UMAMI_DB_WARN_GB:-$(env_get UMAMI_DB_WARN_GB)}"
UMAMI_DB_WARN_GB="${UMAMI_DB_WARN_GB:-5}"
UMAMI_DB_STOP_GB="${UMAMI_DB_STOP_GB:-$(env_get UMAMI_DB_STOP_GB)}"
UMAMI_DB_STOP_GB="${UMAMI_DB_STOP_GB:-10}"
REPEAT_SECONDS=$((6 * 3600))
STATE_DIR="${STATE_DIRECTORY:-$HOME/.local/state/mars-hostcheck}"
STATE_FILE="$STATE_DIR/state"
mkdir -p "$STATE_DIR"

problems=()
add() { problems+=("$1"); }

# Disk: the root filesystem holds the Docker volumes and the backups.
used_pct="$(df --output=pcent / | tail -n 1 | tr -dc '0-9')"
if [[ -n "$used_pct" ]] && (( 10#$used_pct >= 10#$DISK_WARN_PCT )); then
  add "disk / is ${used_pct}% full (limit ${DISK_WARN_PCT}%)"
fi

# Basemap tiles share the root filesystem: a forgotten old version (publish-tiles.sh --prune)
# would eat the disk quietly.
# The size is NOT measured here: du over ~1 million files would eat the 2-minute budget of the
# unit and take the other checks with it. publish-tiles.sh writes tiles/.size_mb after every
# publish; a refresh with du runs once a day AFTER the alert logic (EXIT trap, `timeout`), so
# a manual rm or a failed publish shows up with a delay of at most a day.
SIZE_FILE="$MARS_DIR/tiles/.size_mb"
if [[ -f "$SIZE_FILE" ]]; then
  tiles_mb="$(head -c 20 "$SIZE_FILE" | tr -dc '0-9')"
  if [[ -n "$tiles_mb" ]] && (( 10#$tiles_mb > 10#$TILES_MAX_MB )); then
    add "tiles: ${tiles_mb} MB in $MARS_DIR/tiles (limit ${TILES_MAX_MB} MB): prune old versions"
  fi
fi
refresh_tiles_size() {
  [[ -d "$MARS_DIR/tiles" ]] || return 0
  [[ -z "$(find "$STATE_DIR/tiles-du" -mmin -1440 2>/dev/null)" ]] || return 0
  touch "$STATE_DIR/tiles-du"   # first: a du that times out is not retried every 5 minutes
  local mb
  mb="$(timeout 90 nice -n 19 du -sm "$MARS_DIR/tiles" 2>/dev/null | cut -f1)"
  if [[ "$mb" =~ ^[0-9]+$ ]]; then
    echo "$mb" >"$SIZE_FILE.new.$$" 2>/dev/null && mv -f "$SIZE_FILE.new.$$" "$SIZE_FILE" 2>/dev/null
  fi
  rm -f "$SIZE_FILE.new.$$" 2>/dev/null
  return 0
}
trap refresh_tiles_size EXIT

# Inodes: one global version is ~690 thousand files; the volume must stay at least half free.
if [[ -d "$MARS_DIR/tiles" ]]; then
  read -r i_avail i_total < <(df --output=iavail,itotal "$MARS_DIR/tiles" 2>/dev/null | tail -n 1) || true
  if [[ "${i_avail:-}" =~ ^[0-9]+$ && "${i_total:-}" =~ ^[0-9]+$ ]] && (( i_total > 0 )); then
    i_free_pct=$(( i_avail * 100 / i_total ))
    if (( i_free_pct < 10#$INODE_FREE_MIN_PCT )); then
      add "inodes: only ${i_free_pct}% free on the volume of $MARS_DIR/tiles (limit ${INODE_FREE_MIN_PCT}%): prune old versions"
    fi
  fi
fi
# Uploaded archives are deleted by publish-tiles.sh after success; one left for over a day
# (failed or forgotten publish) holds up to hundreds of MB. -cmin, not -mmin: rsync -a/-t keeps
# the modification time of the source, the change time is when the file arrived.
if [[ -d "$MARS_DIR/incoming" ]]; then
  stale="$(find "$MARS_DIR/incoming" -maxdepth 1 -type f -cmin +1440 2>/dev/null | head -n 1)"
  if [[ -n "$stale" ]]; then
    incoming_mb="$(du -sm "$MARS_DIR/incoming" 2>/dev/null | cut -f1)"
    add "incoming: ${incoming_mb} MB in $MARS_DIR/incoming, older than a day (e.g. ${stale##*/}): publish or delete"
  fi
fi

# Memory: MemAvailable counts reclaimable page cache.
mem_total="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)"
mem_avail="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)"
if [[ -n "$mem_total" && -n "$mem_avail" ]] && (( mem_avail * 100 < mem_total * 10#$MEM_AVAIL_MIN_PCT )); then
  add "memory: only $((mem_avail / 1024)) MB available of $((mem_total / 1024)) MB"
fi

# nftables limits: the per-address connection bound (README, "Edge limits") exists only while
# the table is loaded. If mars-limits.service fails after a reboot the server runs without it and
# nothing else would say so. Only checked where limits.sh apply has been run (the rules file
# exists). The script runs as `deploy`: the table itself is read with sudo when that works
# without a password, otherwise the state of the unit is used (RemainAfterExit: "active" while
# the rules are loaded, "failed"/"inactive" if loading failed or was undone).
LIMITS_FILE="${LIMITS_FILE:-/etc/nftables.d/mars-limits.nft}"
if [[ -f "$LIMITS_FILE" ]]; then
  if ! systemctl is-active --quiet mars-limits.service; then
    add "nftables limits: mars-limits.service is $(systemctl is-active mars-limits.service 2>/dev/null || true) (table inet mars_limits not loaded)"
  elif sudo -n true 2>/dev/null && ! sudo -n nft list table inet mars_limits >/dev/null 2>&1; then
    add "nftables limits: table inet mars_limits is not loaded although the unit is active"
  fi
fi

# Containers: each service must run, and be healthy where it has a healthcheck.
for svc in db app caddy; do
  cid="$(mars_compose ps -q "$svc" 2>/dev/null | head -n 1)"
  if [[ -z "$cid" ]]; then
    add "container $svc does not exist"
    continue
  fi
  state="$(docker inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid" 2>/dev/null)"
  status="${state%%|*}"
  health="${state#*|}"
  if [[ "$status" != "running" ]]; then
    add "container $svc is $status"
  elif [[ -n "$health" && "$health" != "healthy" ]]; then
    add "container $svc is $health"
  fi
done

# Umami (only while UMAMI_ENABLED=true in .env): the container runs and is healthy, and its
# heartbeat answers on the loopback. A stopped Umami does not touch the site: the tracker just
# loses events, so this is an alert about missing statistics, not an outage.
if mars_umami_enabled; then
  ucid="$(mars_compose --profile analytics ps -aq umami 2>/dev/null | head -n 1)"
  if [[ -z "$ucid" ]]; then
    add "container umami does not exist (UMAMI_ENABLED=true)"
  else
    ustate="$(docker inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$ucid" 2>/dev/null)"
    if [[ "${ustate%%|*}" != "running" ]]; then
      add "container umami is ${ustate%%|*}"
    elif [[ -n "${ustate#*|}" && "${ustate#*|}" != "healthy" ]]; then
      add "container umami is ${ustate#*|}"
    fi
  fi
  if ! curl -fsS -m 10 -o /dev/null http://127.0.0.1:3001/api/heartbeat; then
    add "umami /api/heartbeat on 127.0.0.1:3001 does not answer 200"
  fi

  # Disk guard: POST /_s/api/send is public and has no per-event limit, so a flood of (fake) events
  # grows the shared Postgres volume. Above the warn size: an alert. Above the stop size: Umami is
  # stopped (the site and the API do not need it; the tracker just loses events) and stays stopped
  # until somebody has cleaned up (README section 12), because update.sh would start it again but
  # this check stops it again within 5 minutes while the database is still too big.
  if ! [[ "$UMAMI_DB_WARN_GB" =~ ^[0-9]+$ && "$UMAMI_DB_STOP_GB" =~ ^[0-9]+$ ]]; then
    add "UMAMI_DB_WARN_GB / UMAMI_DB_STOP_GB must be whole numbers (got '$UMAMI_DB_WARN_GB' / '$UMAMI_DB_STOP_GB')"
  else
    usize="$(mars_compose exec -T db psql -U mars -d postgres -Atc "SELECT pg_database_size('umami')" 2>/dev/null | tr -dc '0-9')"
    if [[ -z "$usize" ]]; then
      add "cannot read the size of the database umami (db container or the database is missing)"
    else
      # The size is not put into the problem text: the alert dedupe hash would change on every run
      # while a flood grows the database. Look at the number with psql (README section 12).
      usize_mb=$(( 10#$usize / 1048576 ))
      if (( usize_mb >= 10#$UMAMI_DB_STOP_GB * 1024 )); then
        if mars_compose --profile analytics stop umami >/dev/null 2>&1; then
          add "database umami is over ${UMAMI_DB_STOP_GB} GB (stop limit): Umami was STOPPED to protect the disk; clean up, then start it (README section 12)"
        else
          add "database umami is over ${UMAMI_DB_STOP_GB} GB (stop limit) and stopping Umami FAILED: stop it by hand (README section 12)"
        fi
      elif (( usize_mb >= 10#$UMAMI_DB_WARN_GB * 1024 )); then
        add "database umami is over ${UMAMI_DB_WARN_GB} GB (warning level; Umami is stopped at ${UMAMI_DB_STOP_GB} GB)"
      fi
    fi
  fi
fi

# The application directly (bypasses Caddy) ...
if ! curl -fsS -m 10 -o /dev/null http://127.0.0.1:8000/health; then
  add "app /health on 127.0.0.1:8000 does not answer 200"
fi
# ... and through Caddy over HTTPS from this host (resolves the name to localhost, validates
# the certificate: an expired or missing certificate fails here). HEAD only.
if ! curl -fsS -m 15 -I -o /dev/null --resolve "${PUBLIC_HOST}:443:127.0.0.1" "https://${PUBLIC_HOST}/health"; then
  add "https://${PUBLIC_HOST}/health through Caddy fails (certificate, Caddy or app)"
fi

# Backup age: the newest scheduled mars-*.dump (pre-update dumps do not count).
newest="$(latest_dump)"
if [[ -z "$newest" ]]; then
  add "no backups in $BACKUP_DIR"
else
  age_h=$(( ($(date +%s) - $(stat -c %Y "$newest")) / 3600 ))
  if (( age_h > 10#$BACKUP_MAX_AGE_HOURS )); then
    add "newest backup is ${age_h} h old ($(basename "$newest"))"
  fi
fi

# Off-server copy: pull-backup.ps1 on the owner's computer touches .last-pulled after every
# successful download. Checked only once such a file exists (i.e. the pull has been set up).
pulled="$BACKUP_DIR/.last-pulled"
if [[ -f "$pulled" ]]; then
  pulled_h=$(( ($(date +%s) - $(stat -c %Y "$pulled")) / 3600 ))
  if (( pulled_h > 10#$BACKUP_PULL_MAX_AGE_HOURS )); then
    add "no off-server backup download for ${pulled_h} h (the owner's computer has not pulled; limit ${BACKUP_PULL_MAX_AGE_HOURS} h)"
  fi
fi

if [[ "${HOSTCHECK_TEST:-0}" == "1" ]]; then
  add "TEST alert (HOSTCHECK_TEST=1), not a real problem"
fi

# --- Alert logic ---------------------------------------------------------------------------
now="$(date +%s)"
current="$(printf '%s\n' "${problems[@]:-}" | sort | sha256sum | cut -d' ' -f1)"
[[ ${#problems[@]} -eq 0 ]] && current="ok"
prev_hash=""; prev_sent=0
if [[ -f "$STATE_FILE" ]]; then
  read -r prev_hash prev_sent <"$STATE_FILE" || true
fi

if [[ "$current" == "ok" ]]; then
  if [[ -n "$prev_hash" && "$prev_hash" != "ok" ]]; then
    notify "OK again: all checks pass on $(hostname)"
  fi
  echo "ok $now" >"$STATE_FILE"
  log "all checks pass"
  exit 0
fi

summary="PROBLEM on $(hostname):"$'\n'"$(printf -- '- %s\n' "${problems[@]}")"
log "$summary"
if [[ "$current" != "$prev_hash" ]] || (( now - prev_sent >= REPEAT_SECONDS )); then
  notify "$summary"
  echo "$current $now" >"$STATE_FILE"
fi
exit 0
