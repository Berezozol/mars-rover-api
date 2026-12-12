#!/usr/bin/env bash
# Publishes a basemap tile version (docs/proposals/route-map-basemap.md, 6.3-6.4) from an
# uploaded archive tiles-v<N>.tar into /srv/mars/tiles/v<N>/, which Caddy serves read-only under
# /tiles/ (compose.yml: ./tiles -> /srv/tiles). No Caddy restart, no app restart.
#
# Usage (as deploy, on the server):
#   /srv/mars/repo/deploy/vps/publish-tiles.sh v1 [--prune]
#   the archive is read from $TILES_INCOMING/tiles-v1.tar (default /srv/mars/incoming)
#
# Steps (each is safe to repeat):
#   1. check free space (> 2 x archive + TILES_RESERVE_MB), refuse entries that are not regular
#      files/directories (links, FIFO, devices), unpack into a staging directory on the same
#      filesystem, check SHA256SUMS of the version (nothing is switched when a sum differs);
#      validate ALL descriptions (base == v<N>/<rover>, rover == file name, every rover
#      directory has its description) before anything moves;
#   2. move v<N>/ into place. A version is immutable (browsers cache it for a year): if v<N>/
#      already exists with the same SHA256SUMS nothing is copied, with different sums the script
#      refuses (build a new version number instead);
#   3. replace each tiles/<rover>.json by rename (atomic: a reader sees the old or the new file;
#      all copies are prepared first); the descriptions are kept in v<N>/.manifests/ (replaced as
#      a whole, not served by Caddy); the archive is removed from incoming/ afterwards;
#   4. --prune: remove version directories except the published one and the version(s) the
#      descriptions pointed to before this run (current and previous).
# Rollback: run it for the earlier version WITHOUT its archive: the descriptions saved in
# v<N>/.manifests/ are switched back (README, "Basemap tiles").
#
# Archive layout (written by scripts/basemap_build.py): tiles/v<N>/<rover>/<z>/<x>/<y>.webp,
# tiles/v<N>/SHA256SUMS (paths relative to v<N>/), tiles/<rover>.json; the leading "tiles/" is
# optional. Takes the shared lock (mars_deploy_lock in lib.sh): refuses while update.sh runs.
# TILES_DIR overrides the target (rehearsal copy).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

TILES_DIR="${TILES_DIR:-$MARS_DIR/tiles}"
TILES_INCOMING="${TILES_INCOMING:-$MARS_DIR/incoming}"
TILES_RESERVE_MB="${TILES_RESERVE_MB:-1024}"  # free space required beyond 2 x archive size

usage() { echo "usage: ${0##*/} v<N> [--prune]   (archive: $TILES_INCOMING/tiles-v<N>.tar)" >&2; exit 2; }

ver="" prune=0
for a in "$@"; do
  case "$a" in
    --prune) prune=1 ;;
    v[0-9]*) [[ -z "$ver" ]] || usage; ver="$a" ;;
    *) usage ;;
  esac
done
[[ "$ver" =~ ^v[0-9]+$ ]] || usage

umask 022
mars_deploy_lock
mkdir -p "$TILES_DIR" "$TILES_INCOMING"

archive="$TILES_INCOMING/tiles-$ver.tar"
stage="$TILES_DIR/.stage-$ver"
rm -rf "$stage"
trap 'rm -rf "$stage" "$TILES_DIR"/.*.new.$$' EXIT

# Versions the descriptions point to now (current, to be kept as "previous" after the switch).
active_versions() {
  local f
  for f in "$TILES_DIR"/*.json; do
    [[ -f "$f" ]] || continue
    grep -o '"base"[[:space:]]*:[[:space:]]*"v[0-9]*' "$f" | grep -o 'v[0-9]*$' || true
  done | sort -u
}
prev_active="$(active_versions)"
# "Previous" survives a repeated run of the same version: it is remembered in $TILES_DIR/.previous.
others="$(printf '%s\n' "$prev_active" | grep -vx "$ver" || true)"
[[ -z "$others" ]] || printf '%s\n' "$others" > "$TILES_DIR/.previous"

# Validates every layer description of one version BEFORE anything is switched.
#   $1 directory holding <rover>.json files, $2 the version directory (v<N>/ with <rover>/ dirs).
# Rules: file name <rover>.json, "base" == "$ver/<rover>", "rover" == <rover>; every rover
# directory in $2 has its description and every description has its directory (a missing
# description would leave that rover on the old version while the others switch).
validate_manifests() {
  local mdir="$1" vdir="$2" f name rover d count=0
  for f in "$mdir"/*.json; do
    [[ -f "$f" ]] || continue
    name="${f##*/}"
    [[ "$name" =~ ^[a-z]+\.json$ ]] || { echo "bad description name: $name" >&2; return 1; }
    rover="${name%.json}"
    grep -Eq "\"base\"[[:space:]]*:[[:space:]]*\"$ver/$rover\"" "$f" \
      || { echo "$name: \"base\" is not \"$ver/$rover\": refusing" >&2; return 1; }
    grep -Eq "\"rover\"[[:space:]]*:[[:space:]]*\"$rover\"" "$f" \
      || { echo "$name: \"rover\" does not match the file name: refusing" >&2; return 1; }
    [[ -d "$vdir/$rover" ]] || { echo "$name has no $ver/$rover/ tiles: refusing" >&2; return 1; }
    count=$((count + 1))
  done
  while IFS= read -r d; do
    [[ -f "$mdir/${d##*/}.json" ]] || { echo "rover ${d##*/} is in $ver/ but has no ${d##*/}.json description: refusing" >&2; return 1; }
  done < <(find "$vdir" -mindepth 1 -maxdepth 1 -type d ! -name '.*')
  (( count > 0 )) || { echo "no descriptions for $ver" >&2; return 1; }
}

if [[ -f "$archive" ]]; then
  log "unpacking $archive"
  members="$(tar -tf "$archive")"
  if grep -Eq '(^|/)\.\.(/|$)|^/' <<<"$members"; then
    echo "unsafe member names in $archive (absolute path or ..): refusing" >&2
    exit 1
  fi
  # Entry types before extracting: only regular files (-) and directories (d). Links, FIFOs,
  # sockets and devices are refused (a FIFO named x.webp would hang Caddy's file_server).
  types="$(tar -tvf "$archive" | cut -c1)"
  if grep -qv '^[-d]$' <<<"$types"; then
    echo "archive has entries that are not regular files or directories (links, FIFO, devices): refusing" >&2
    exit 1
  fi
  # Free space on the target filesystem: the staging copy and the unpacked tree both live there.
  size="$(stat -c %s "$archive")"
  avail="$(df --output=avail -B1 "$TILES_DIR" | tail -n 1 | tr -dc '0-9')"
  need=$(( 2 * size + TILES_RESERVE_MB * 1024 * 1024 ))
  if [[ -z "$avail" ]] || (( avail <= need )); then
    echo "not enough free space in $TILES_DIR: $((avail / 1048576)) MB free, need more than $((need / 1048576)) MB (2 x archive + ${TILES_RESERVE_MB} MB): refusing" >&2
    exit 1
  fi
  mkdir -p "$stage"
  tar -xf "$archive" -C "$stage" --no-same-owner --no-same-permissions
  [[ -d "$stage/tiles" ]] && root="$stage/tiles" || root="$stage"
  [[ -d "$root/$ver" && -f "$root/$ver/SHA256SUMS" ]] || { echo "archive has no $ver/ with SHA256SUMS" >&2; exit 1; }
  # Only what is served: v<N>/ and top-level <rover>.json, nothing else.
  if [[ -n "$(find "$root" -type l)" ]]; then echo "archive contains symlinks: refusing" >&2; exit 1; fi
  if [[ -n "$(find "$root" ! -type f ! -type d)" ]]; then echo "archive contains special files (FIFO, socket, device): refusing" >&2; exit 1; fi
  if [[ -n "$(find "$root" -type f -links +1)" ]]; then echo "archive contains hard links: refusing" >&2; exit 1; fi
  extra="$(find "$root" -mindepth 1 -maxdepth 1 ! -name "$ver" ! -name '*.json')"
  if [[ -n "$extra" ]]; then echo "unexpected top-level entries in the archive: $extra" >&2; exit 1; fi
  [[ -z "$(find "$root" -maxdepth 1 -name '*.json' ! -type f)" ]] || { echo "a description is not a regular file: refusing" >&2; exit 1; }
  rm -rf "$root/$ver/.manifests"
  log "verifying SHA256SUMS of $ver"
  (cd "$root/$ver" && sha256sum --quiet --strict -c SHA256SUMS) || { echo "SHA-256 mismatch: nothing was switched" >&2; exit 1; }
  # Every .webp must be listed (an unlisted file would be served unverified).
  listed="$(awk '{print $2}' "$root/$ver/SHA256SUMS" | sed 's/^\*//; s#^\./##' | sort)"
  present="$(cd "$root/$ver" && find . -type f -name '*.webp' | sed 's#^\./##' | sort)"
  [[ -z "$(comm -13 <(printf '%s\n' "$listed") <(printf '%s\n' "$present"))" ]] \
    || { echo "files not listed in SHA256SUMS: refusing" >&2; exit 1; }
  # All descriptions are checked before v<N>/ moves or any description is replaced.
  validate_manifests "$root" "$root/$ver"

  if [[ -d "$TILES_DIR/$ver" ]]; then
    if cmp -s "$root/$ver/SHA256SUMS" "$TILES_DIR/$ver/SHA256SUMS"; then
      log "$ver is already in place with the same sums: tiles not copied"
    else
      echo "$TILES_DIR/$ver exists with different SHA256SUMS: versions are immutable, build a new version number" >&2
      exit 1
    fi
    # The saved descriptions are replaced as a whole (a bad old copy must not survive a rerun).
    mkdir "$TILES_DIR/$ver/.manifests.new.$$"
    cp "$root"/*.json "$TILES_DIR/$ver/.manifests.new.$$/"
    rm -rf "$TILES_DIR/$ver/.manifests.old"
    [[ ! -e "$TILES_DIR/$ver/.manifests" ]] || mv "$TILES_DIR/$ver/.manifests" "$TILES_DIR/$ver/.manifests.old"
    mv "$TILES_DIR/$ver/.manifests.new.$$" "$TILES_DIR/$ver/.manifests"
    rm -rf "$TILES_DIR/$ver/.manifests.old"
  else
    mkdir "$root/$ver/.manifests"
    cp "$root"/*.json "$root/$ver/.manifests/"
    find "$root/$ver" -type d -exec chmod 755 {} + ; find "$root/$ver" -type f -exec chmod 644 {} +
    mv "$root/$ver" "$TILES_DIR/$ver"
    log "$ver moved into $TILES_DIR"
  fi
else
  [[ -d "$TILES_DIR/$ver/.manifests" ]] || { echo "no archive $archive and no saved descriptions in $TILES_DIR/$ver/.manifests: nothing to publish" >&2; exit 1; }
  log "no archive: switching back to the saved descriptions of $ver"
  validate_manifests "$TILES_DIR/$ver/.manifests" "$TILES_DIR/$ver"
fi

# Descriptions (already validated): copy all to temporary names first, then rename each (atomic
# replace in the same directory), so that only cheap renames remain after the point of no return.
shopt -s nullglob
tmps=()
for src in "$TILES_DIR/$ver/.manifests"/*.json; do
  name="${src##*/}"
  if cmp -s "$src" "$TILES_DIR/$name" 2>/dev/null; then
    log "$name unchanged"
    continue
  fi
  tmp="$TILES_DIR/.$name.new.$$"
  cp "$src" "$tmp"
  chmod 644 "$tmp"
  tmps+=("$tmp")
done
for tmp in "${tmps[@]}"; do
  name="${tmp##*/}"; name="${name#.}"; name="${name%.new.*}"
  mv -f "$tmp" "$TILES_DIR/$name"
  log "$name -> $ver"
done
shopt -u nullglob

# The upload is no longer needed once the version is in place.
if [[ -f "$archive" ]]; then
  if rm -f "$archive"; then log "removed $archive"; else log "WARNING: could not remove $archive; delete it by hand"; fi
fi

if (( prune )); then
  keep=" $ver $(cat "$TILES_DIR/.previous" 2>/dev/null | tr '\n' ' ') "
  for d in "$TILES_DIR"/v[0-9]*; do
    [[ -d "$d" ]] || continue
    v="${d##*/}"
    if [[ "$keep" == *" $v "* ]]; then
      log "keeping $v"
    else
      rm -rf "$d"
      log "pruned $v"
    fi
  done
fi

log "tiles published: $ver ($(du -sm "$TILES_DIR" | cut -f1) MB in $TILES_DIR). Check: curl -sI https://api.solindex.net/tiles/<rover>.json"
