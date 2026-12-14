#!/usr/bin/env bash
# Backs up the database (and, for scheduled runs, the Umami database separately) (weekly; also before every update): pg_dump (custom format) streamed from the db container to a host
# file, checked with pg_restore --list, rotated (newest KEEP kept). Optional upload to remote
# storage with rclone when BACKUP_REMOTE is set in .env (otherwise that step is skipped).
# Exit code 0 on success, 1 on failure (and a Telegram message when alerts are configured).
#
# Runs as the deploy user (systemd timer mars-backup.timer, or by hand, or from update.sh).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

# BACKUP_KIND: scheduled (systemd timer, weekly; default) -> mars-<stamp>.dump, keep 4 (about
# a month); pre-update (update.sh, before every migration) -> preupdate-<stamp>.dump, keep 3.
# Separate prefixes and separate rotation: frequent releases never push out the weekly copies.
# pre-import (rad-import.sh, weather-import.sh) -> preimport-<stamp>.dump, keep 2: its own
# rotation, so imports never evict the pre-update rollback points.
# Only mars-* dumps are pulled by the owner's computer, verified weekly and uploaded.
BACKUP_KIND="${BACKUP_KIND:-scheduled}"
case "$BACKUP_KIND" in
  scheduled) PREFIX="mars"; KEEP="${KEEP:-4}" ;;
  pre-update) PREFIX="preupdate"; KEEP="${KEEP:-3}" ;;
  pre-import) PREFIX="preimport"; KEEP="${KEEP:-2}" ;;
  *) echo "BACKUP_KIND must be scheduled, pre-update or pre-import" >&2; exit 2 ;;
esac
LOG_FILE="$BACKUP_DIR/backup.log"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

stamp="$(date -u +%Y%m%d-%H%M%S)"
final="$BACKUP_DIR/$PREFIX-$stamp.dump"
partial="$final.partial"

say() { log "$*" | tee -a "$LOG_FILE"; }

fail() {
  say "BACKUP FAILED: $*"
  rm -f "$partial"
  notify "backup FAILED: $*"
  exit 1
}

say "Backup started: project=$MARS_PROJECT -> $final"

# Streamed straight to the host: the dump never exists inside the container, and a binary
# redirect is safe in bash (unlike PowerShell 5.1 pipelines).
if ! mars_compose exec -T db pg_dump -U mars -d mars -Fc --no-acl >"$partial"; then
  fail "pg_dump exited with an error"
fi
[[ -s "$partial" ]] || fail "dump is empty"

# A readable table of contents means the archive is complete and restorable by pg_restore.
if ! mars_compose exec -T db pg_restore --list <"$partial" >/dev/null; then
  fail "pg_restore --list cannot read the archive"
fi

mv "$partial" "$final"
# Checksum written only now, after the archive was verified: pull-backup.ps1 on the owner's
# computer downloads only dumps that have one and compares it after the copy.
( cd "$BACKUP_DIR" && sha256sum "$(basename "$final")" >"$(basename "$final").sha256" )
size_mb="$(du -m "$final" | cut -f1)"
say "Backup OK: $final (${size_mb} MB)"

# Rotation: keep the newest KEEP archives.
mapfile -t old < <(ls -1 "$BACKUP_DIR/$PREFIX"-*.dump 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))")
for f in "${old[@]}"; do
  rm -f "$f" "$f.sha256"
  say "Rotated out: $(basename "$f")"
done

# Umami database (README, "12. Umami"): its own dump umami-<stamp>.dump with a checksum, the same
# checks and rotation, scheduled backups only (pre-update and pre-import dumps are of `mars`).
# Skipped when the database `umami` does not exist (Umami never enabled). A failure here is a
# warning in Telegram and a line in the log, never a failed backup: the `mars` dump above is
# already complete and rotated, and the analytics are the less important data. restore.sh
# restores only `mars`; restoring Umami is a separate procedure (README).
umami_backup() {
  local exists ufinal upartial uold f
  exists="$(mars_compose exec -T db psql -U mars -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'umami'" 2>/dev/null)" || return 1
  [[ "$exists" == "1" ]] || { say "Umami backup skipped (no database umami)"; return 0; }
  ufinal="$BACKUP_DIR/umami-$stamp.dump"
  upartial="$ufinal.partial"
  if ! mars_compose exec -T db pg_dump -U umami -d umami -Fc --no-acl >"$upartial" \
    || [[ ! -s "$upartial" ]] \
    || ! mars_compose exec -T db pg_restore --list <"$upartial" >/dev/null; then
    rm -f "$upartial"
    return 1
  fi
  # `set -e` does not apply inside `if !` / the `||` of the caller: check each step by hand.
  mv "$upartial" "$ufinal" || return 1
  ( cd "$BACKUP_DIR" && sha256sum "$(basename "$ufinal")" >"$(basename "$ufinal").sha256" ) || return 1
  say "Umami backup OK: $ufinal ($(du -k "$ufinal" | cut -f1) KB)"
  mapfile -t uold < <(ls -1 "$BACKUP_DIR"/umami-*.dump 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))")
  for f in "${uold[@]}"; do
    rm -f "$f" "$f.sha256"
    say "Rotated out: $(basename "$f")"
  done
  local ubucket
  ubucket="$(env_get BACKUP_REMOTE)"
  if [[ -n "$ubucket" ]] && command -v rclone >/dev/null 2>&1; then
    rclone copyto "$ufinal" "${ubucket%/}/$(basename "$ufinal")" --retries 3 2>>"$LOG_FILE" \
      && rclone copyto "$ufinal.sha256" "${ubucket%/}/$(basename "$ufinal").sha256" --retries 3 2>>"$LOG_FILE" \
      || say "WARNING: rclone upload of the Umami dump failed (the local dump is fine)"
  fi
}
if [[ "$BACKUP_KIND" == "scheduled" ]]; then
  if ! umami_backup; then
    say "WARNING: the Umami backup failed (the mars backup above is fine)"
    notify "backup WARNING: the Umami database dump failed (the mars dump is fine)"
  fi
fi

# Optional off-server copy to a bucket (the main off-server copy is pulled by the owner's
# computer: deploy/vps/pull-backup.ps1). BACKUP_REMOTE is an rclone destination, e.g. "myremote:bucket/mars"
# (configure the remote with `rclone config` as the deploy user first). Not set: skipped.
remote="$(env_get BACKUP_REMOTE)"
if [[ "$BACKUP_KIND" != "scheduled" ]]; then
  say "Off-server upload skipped ($BACKUP_KIND dump)"
elif [[ -n "$remote" ]]; then
  if ! command -v rclone >/dev/null 2>&1; then
    fail "BACKUP_REMOTE is set but rclone is not installed"
  fi
  if ! rclone copyto "$final" "${remote%/}/$(basename "$final")" --retries 3 2>>"$LOG_FILE" \
    || ! rclone copyto "$final.sha256" "${remote%/}/$(basename "$final").sha256" --retries 3 2>>"$LOG_FILE"; then
    fail "rclone upload to the remote storage failed (the local backup is fine)"
  fi
  say "Uploaded to remote: ${remote%/}/$(basename "$final")"
  # Remote retention is the storage's business (lifecycle rule) or: rclone delete --min-age 30d
else
  say "Off-server upload skipped (BACKUP_REMOTE is not set)"
fi
