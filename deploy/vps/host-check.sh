#!/usr/bin/env bash
# Host and stack check for Telegram alerts (systemd timer mars-hostcheck.timer, every 5 min).
# Checks: disk, memory, the three containers (running and healthy), /health of the app,
# the nftables per-client limits (table inet mars_limits loaded), HTTPS through Caddy with real
# certificate validation, age of the newest backup.
# Alert rules: a message when the set of problems changes, a reminder every 6 hours while it
# lasts, and "OK again" when it clears. The exit code is always 0 unless the script itself
# breaks (a failing check is the message, not a failed unit).
#
# Test an alert: HOSTCHECK_TEST=1 host-check.sh   (reports a fake problem, then clears it)
#   or lower a threshold for one run: DISK_WARN_PCT=1 host-check.sh
# Thresholds (environment): DISK_WARN_PCT (85), MEM_AVAIL_MIN_PCT (10),
#   TILES_MAX_MB (4096, size of /srv/mars/tiles: basemap versions, README "Basemap tiles"),
#   (also: any file in /srv/mars/incoming older than 24 h raises an alert),
#   BACKUP_MAX_AGE_HOURS (192 = 8 days), BACKUP_PULL_MAX_AGE_HOURS (216 = 9 days), PUBLIC_HOST (api.solindex.net).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

DISK_WARN_PCT="${DISK_WARN_PCT:-85}"
MEM_AVAIL_MIN_PCT="${MEM_AVAIL_MIN_PCT:-10}"
TILES_MAX_MB="${TILES_MAX_MB:-4096}"  # two versions of ~0.7 GB live side by side until prune, plus headroom
BACKUP_MAX_AGE_HOURS="${BACKUP_MAX_AGE_HOURS:-192}"  # 8 days: backups are weekly
BACKUP_PULL_MAX_AGE_HOURS="${BACKUP_PULL_MAX_AGE_HOURS:-216}"  # 9 days
PUBLIC_HOST="${PUBLIC_HOST:-api.solindex.net}"
REPEAT_SECONDS=$((6 * 3600))
STATE_DIR="${STATE_DIRECTORY:-$HOME/.local/state/mars-hostcheck}"
STATE_FILE="$STATE_DIR/state"
mkdir -p "$STATE_DIR"

problems=()
add() { problems+=("$1"); }

# Disk: the root filesystem holds the Docker volumes and the backups.
used_pct="$(df --output=pcent / | tail -n 1 | tr -dc '0-9')"
if [[ -n "$used_pct" ]] && (( used_pct >= DISK_WARN_PCT )); then
  add "disk / is ${used_pct}% full (limit ${DISK_WARN_PCT}%)"
fi

# Basemap tiles share the root filesystem: a forgotten old version (publish-tiles.sh --prune)
# would eat the disk quietly.
if [[ -d "$MARS_DIR/tiles" ]]; then
  tiles_mb="$(du -sm "$MARS_DIR/tiles" 2>/dev/null | cut -f1)"
  if [[ -n "$tiles_mb" ]] && (( tiles_mb > TILES_MAX_MB )); then
    add "tiles: ${tiles_mb} MB in $MARS_DIR/tiles (limit ${TILES_MAX_MB} MB): prune old versions"
  fi
fi
# Uploaded archives are deleted by publish-tiles.sh after success; one left for over a day
# (failed or forgotten publish) holds up to hundreds of MB.
if [[ -d "$MARS_DIR/incoming" ]]; then
  stale="$(find "$MARS_DIR/incoming" -maxdepth 1 -type f -mmin +1440 2>/dev/null | head -n 1)"
  if [[ -n "$stale" ]]; then
    incoming_mb="$(du -sm "$MARS_DIR/incoming" 2>/dev/null | cut -f1)"
    add "incoming: ${incoming_mb} MB in $MARS_DIR/incoming, older than a day (e.g. ${stale##*/}): publish or delete"
  fi
fi

# Memory: MemAvailable counts reclaimable page cache.
mem_total="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)"
mem_avail="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)"
if [[ -n "$mem_total" && -n "$mem_avail" ]] && (( mem_avail * 100 < mem_total * MEM_AVAIL_MIN_PCT )); then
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
  if (( age_h > BACKUP_MAX_AGE_HOURS )); then
    add "newest backup is ${age_h} h old ($(basename "$newest"))"
  fi
fi

# Off-server copy: pull-backup.ps1 on the owner's computer touches .last-pulled after every
# successful download. Checked only once such a file exists (i.e. the pull has been set up).
pulled="$BACKUP_DIR/.last-pulled"
if [[ -f "$pulled" ]]; then
  pulled_h=$(( ($(date +%s) - $(stat -c %Y "$pulled")) / 3600 ))
  if (( pulled_h > BACKUP_PULL_MAX_AGE_HOURS )); then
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
