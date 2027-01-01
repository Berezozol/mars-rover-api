#!/usr/bin/env bash
# Publishes a basemap tile version from an uploaded archive into /srv/mars/tiles/v<N>/, which
# Caddy serves read-only under /tiles/ (compose.yml: ./tiles -> /srv/tiles). No Caddy restart, no
# app restart. Rover layers: docs/proposals/route-map-basemap.md (6.3-6.4), format 1 ("rover").
# Global layer "mars": docs/proposals/global-basemap-a.md (6.2, 6.4), format 2 ("layer").
#
# Usage (as deploy, on the server):
#   publish-tiles.sh v1 [--prune]                    one archive $TILES_INCOMING/tiles-v1.tar
#   publish-tiles.sh v3 --layer mars --parts [--prune]
#                                                    parts $TILES_INCOMING/tiles-v3-mars-NN.tar (~1 GB each)
#                                                    + $TILES_INCOMING/MANIFEST.sha256 (sha256sum of the parts)
#   publish-tiles.sh v1                              no archive: switch the descriptions of v1 back
#   publish-tiles.sh --check-space <GB>              before an upload of <GB> gigabytes: refuses when the
#                                                    volume cannot take it (no lock, changes nothing)
#   publish-tiles.sh --rollback <layer> [v<N>] [--unpublish]
#                                                    switch ONE layer back to its previous version
#                                                    (or to v<N>); nothing else is touched
#   (--layer <name> also works with a single archive: it must hold only that layer.)
#
# Steps (each is safe to repeat):
#   1. check free space (> 2 x archive + TILES_RESERVE_MB) and free inodes, refuse entries that are
#      not regular files/directories (links, FIFO, devices; each part is listed once with tar -tv),
#      with --parts first check every part
#      against MANIFEST.sha256 (a wrong sum, a part missing from the list or the directory, a gap in
#      the numbering, a file in two parts: refuse before anything is unpacked), unpack into a
#      staging directory on the same filesystem, check SHA256SUMS of the version (nothing is
#      switched when a sum differs; SHA256SUMS must hold only "<layer>/<z>/<x>/<y>.webp" paths and
#      list EXACTLY the files of v<N>/, no more, no fewer); validate ALL descriptions (parsed as
#      JSON by python3 -I, each of format/layer/rover/base at most once; base == v<N>/<layer>,
#      "rover" (format 1) or "layer" (format 2) == file name, every layer directory has its
#      description) before anything moves;
#   2. move v<N>/ into place. A version is immutable (browsers cache it for a year): if v<N>/
#      already exists with the same SHA256SUMS nothing is copied, with different sums the script
#      refuses (build a new version number instead);
#   3. replace each tiles/<layer>.json by rename (atomic: a reader sees the old or the new file;
#      all copies are prepared first); the descriptions are kept in v<N>/.manifests/ (replaced as
#      a whole, not served by Caddy); the version of each layer is recorded in
#      tiles/.history/<layer> (the rollback target); the archive/parts are removed from incoming/;
#   4. --prune: remove version directories except the published one, every version that ANY
#      description (/tiles/*.json) points to, and, for each layer in tiles/.history, its current
#      version and its rollback target (the one --rollback would pick: the latest earlier version
#      whose tiles and saved description are still on disk). So a later publish of another layer,
#      or a repeated publish of the same version, never takes the rollback target of a layer away.
#   5. the size of tiles/ is written to tiles/.size_mb (host-check.sh reads it instead of walking
#      ~1 million files every 5 minutes);
#   6. free inodes: a warning (exit code stays 0) when less than INODE_FREE_MIN_PCT (50) are free.
# Rollback of one layer: --rollback <layer>: the description of the layer is switched to its
# previous version (tiles/.history/<layer>); with no earlier version it refuses unless
# --unpublish is given (then <layer>.json is deleted: the map falls back to no such layer, 404).
# The old way (run the script for the earlier version without its archive) still works.
# Heavy reads and deletes (tar, sha256sum, find, du, rm -rf) run under `ionice -c3 nice -n 19`:
# the volume is shared with Postgres. Needs python3 (stock on Ubuntu) for the descriptions.
#
# Archive layout (written by scripts/basemap_build.py, scripts/global_basemap_build.py):
# tiles/v<N>/<layer>/<z>/<x>/<y>.webp, tiles/v<N>/SHA256SUMS (paths relative to v<N>/),
# tiles/<layer>.json; the leading "tiles/" is optional. Parts are plain slices of the same tree
# (any part may hold any of the files). Takes the shared lock (mars_deploy_lock in lib.sh):
# refuses while update.sh runs. TILES_DIR overrides the target (rehearsal copy).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

TILES_DIR="${TILES_DIR:-$MARS_DIR/tiles}"
TILES_INCOMING="${TILES_INCOMING:-$MARS_DIR/incoming}"
TILES_RESERVE_MB="${TILES_RESERVE_MB:-1024}"  # free space required beyond the archive multiples
INODE_FREE_MIN_PCT="${INODE_FREE_MIN_PCT:-50}"  # warn when fewer inodes are free after publishing

usage() {
  echo "usage: ${0##*/} v<N> [--layer <name>] [--parts] [--prune]   (archive: $TILES_INCOMING/tiles-v<N>.tar, parts: tiles-v<N>-<layer>-NN.tar + MANIFEST.sha256)" >&2
  echo "       ${0##*/} --rollback <layer> [v<N>] [--unpublish]" >&2
  echo "       ${0##*/} --check-space <GB>" >&2
  exit 2
}

export LC_ALL=C   # sort, comm and grep ranges behave the same everywhere

ver="" prune=0 layer="" parts=0 rollback="" unpublish=0 check_gb=""
while (( $# > 0 )); do
  case "$1" in
    --prune) prune=1 ;;
    --parts) parts=1 ;;
    --unpublish) unpublish=1 ;;
    --check-space) shift; (( $# > 0 )) || usage; check_gb="$1" ;;
    --layer) shift; (( $# > 0 )) || usage; layer="$1" ;;
    --rollback) shift; (( $# > 0 )) || usage; rollback="$1" ;;
    v[0-9]*) [[ -z "$ver" ]] || usage; ver="$1" ;;
    *) usage ;;
  esac
  shift
done
[[ -z "$layer" || "$layer" =~ ^[a-z]+$ ]] || usage
if [[ -n "$check_gb" ]]; then
  [[ "$check_gb" =~ ^[0-9]+$ ]] && (( check_gb > 0 )) && [[ -z "$ver$layer$rollback" ]] && (( prune == 0 && parts == 0 && unpublish == 0 )) \
    || { echo "--check-space takes only a whole number of gigabytes" >&2; usage; }
elif [[ -n "$rollback" ]]; then
  [[ "$rollback" =~ ^[a-z]+$ ]] || usage
  [[ -z "$ver" || "$ver" =~ ^v[0-9]+$ ]] || usage
  (( prune == 0 && parts == 0 )) && [[ -z "$layer" ]] || { echo "--rollback cannot be combined with --prune, --parts or --layer" >&2; usage; }
else
  [[ "$ver" =~ ^v[0-9]+$ ]] || usage
  (( unpublish == 0 )) || usage
  (( parts == 0 )) || [[ -n "$layer" ]] || { echo "--parts needs --layer <name>" >&2; usage; }
fi

umask 022

# Low priority for the heavy work: the volume is shared with Postgres. ionice's idle class only
# works with an I/O scheduler that honours it (bfq); nice still helps the CPU side.
lowprio=()
if command -v ionice >/dev/null 2>&1 && ionice -c3 true 2>/dev/null; then
  lowprio=(ionice -c3 nice -n 19)
elif command -v nice >/dev/null 2>&1; then
  lowprio=(nice -n 19)
fi

# --- Pre-check of the space before an upload (read-only, no lock) --------------------------------
# An upload of $check_gb GB (the real size, rounded up) needs 3 x that (the parts in incoming/, the
# unpacked copy in tiles/.stage-v<N>/ and the margin the publish check wants on top, 2 x) +
# TILES_RESERVE_MB, minus what has already arrived (a resumed upload).
# Run it in the same ssh command before rsync/scp (README "Global basemap").
if [[ -n "$check_gb" ]]; then
  mkdir -p "$TILES_DIR" "$TILES_INCOMING"
  avail="$(df --output=avail -B1 "$TILES_DIR" | tail -n 1 | tr -dc '0-9')"
  iavail="$(df --output=iavail "$TILES_DIR" | tail -n 1 | tr -dc '0-9')"
  have=0
  for f in "$TILES_INCOMING"/tiles-v*.tar; do
    [[ -f "$f" ]] && have=$(( have + $(stat -c %s "$f") ))
  done
  need=$(( 3 * check_gb * 1073741824 + TILES_RESERVE_MB * 1048576 - have ))
  if [[ -z "$avail" ]] || (( avail <= need )); then
    echo "not enough free space for an upload of ${check_gb} GB in $TILES_DIR: $(( ${avail:-0} / 1048576 )) MB free, need more than $(( need / 1048576 )) MB (3 x upload + ${TILES_RESERVE_MB} MB - $(( have / 1048576 )) MB already in incoming): refusing" >&2
    exit 1
  fi
  inodes_need="${TILES_INODES_PER_VERSION:-800000}"
  if [[ -n "$iavail" ]] && (( iavail > 0 )) && (( iavail < inodes_need )); then
    echo "not enough free inodes in $TILES_DIR: $iavail free, one version needs about $inodes_need: refusing" >&2
    exit 1
  fi
  log "space is enough for an upload of ${check_gb} GB ($(( avail / 1048576 )) MB free)"
  exit 0
fi

command -v python3 >/dev/null 2>&1 || { echo "python3 is required (it parses the descriptions)" >&2; exit 1; }
mars_deploy_lock
mkdir -p "$TILES_DIR" "$TILES_INCOMING"

# Parses one description as JSON (python3 -I: no site or user code, no current directory on the
# path). Prints "<format>TAB<name>TAB<base>": format 2 when "format" is the integer 2, else 1;
# name is "layer" (format 2) or "rover" (format 1). Fails (message on stderr) on invalid JSON, a
# file over 1 MB, a key repeated anywhere in the document (a browser would take the LAST one,
# a grep the first), or a missing or non-string name/base.
desc_parse() {
  python3 -I -c '
import json, sys

def pairs(items):
    d = {}
    for k, v in items:
        if k in d:
            raise ValueError("key repeated: " + k)
        d[k] = v
    return d

try:
    with open(sys.argv[1], "rb") as fh:
        raw = fh.read(1048577)
    if len(raw) > 1048576:
        raise ValueError("file over 1 MB")
    o = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
except (OSError, ValueError, RecursionError) as e:
    sys.exit("invalid JSON: " + str(e))
if not isinstance(o, dict):
    sys.exit("not a JSON object")
f = o.get("format")
fmt = 2 if type(f) is int and f == 2 else 1
name = o.get("layer" if fmt == 2 else "rover")
base = o.get("base")
if not (isinstance(name, str) and isinstance(base, str) and name and base):
    sys.exit("missing or empty " + ("layer" if fmt == 2 else "rover") + " or base")
if any(c in name + base for c in "\t\n\r"):
    sys.exit("control characters in layer/rover or base")
print(fmt, name, base, sep="\t")
' "$1"
}

# Version a description points to ("base": "v<N>/<layer>"), or nothing.
desc_version() {
  local out base
  out="$(desc_parse "$1" 2>/dev/null)" || return 0
  IFS=$'\t' read -r _ _ base <<<"$out"
  if [[ "$base" =~ ^(v[0-9]+)/[a-z]+$ ]]; then echo "${BASH_REMATCH[1]}"; fi
  return 0
}

# Per-layer history of published versions (oldest first); the rollback target of a layer is the
# latest entry that is not the current version.
history_file() { echo "$TILES_DIR/.history/$1"; }
history_add() {
  local f
  f="$(history_file "$1")"
  mkdir -p "$TILES_DIR/.history"
  [[ "$(tail -n 1 "$f" 2>/dev/null || true)" == "$2" ]] || echo "$2" >> "$f"
}

# One-time seeding of the history of a layer that has none (the layout before .history existed:
# the rollback target was one version in tiles/.previous). When the layer has a description but no
# .history/<layer>, the history becomes "<.previous version> <current version>", provided the
# previous version holds tiles of this layer. Runs before any --prune, --rollback and before a
# description is replaced, so the old target is never lost. Safe to repeat (does nothing once the
# history exists).   $1 layer.
history_seed() {
  local l="$1" desc="$TILES_DIR/$1.json" hist cur prev
  hist="$(history_file "$l")"
  [[ ! -e "$hist" && -f "$desc" ]] || return 0
  cur="$(desc_version "$desc")"
  [[ -n "$cur" ]] || return 0
  prev=""
  if [[ -f "$TILES_DIR/.previous" ]]; then
    prev="$(head -n 1 "$TILES_DIR/.previous" 2>/dev/null | tr -d '[:space:]' || true)"
  fi
  if [[ "$prev" =~ ^v[0-9]+$ && "$prev" != "$cur" && -d "$TILES_DIR/$prev/$l" ]]; then
    history_add "$l" "$prev"
    log "history of $l seeded from .previous: $prev, then $cur"
  fi
  history_add "$l" "$cur"
}

# Validates one layer description BEFORE anything is switched.
#   $1 description file, $2 version, $3 the version directory (v<N>/ with <layer>/ dirs).
# Rules: file name <layer>.json; "base" == "<ver>/<layer>"; format 1: "rover" == <layer>;
# format 2: "layer" == <layer>; the tile directory <ver>/<layer> exists.
validate_one() {
  local f="$1" v="$2" vdir="$3" name l out fmt dname dbase key
  name="${f##*/}"
  [[ "$name" =~ ^[a-z]+\.json$ ]] || { echo "bad description name: $name" >&2; return 1; }
  l="${name%.json}"
  out="$(desc_parse "$f" 2>&1)" || { echo "$name: not a valid description ($out): refusing" >&2; return 1; }
  IFS=$'\t' read -r fmt dname dbase <<<"$out"
  [[ "$dbase" == "$v/$l" ]] || { echo "$name: \"base\" is not \"$v/$l\": refusing" >&2; return 1; }
  if [[ "$fmt" == 2 ]]; then key=layer; else key=rover; fi
  [[ "$dname" == "$l" ]] || { echo "$name: \"$key\" does not match the file name (format $fmt): refusing" >&2; return 1; }
  [[ -d "$vdir/$l" ]] || { echo "$name has no $v/$l/ tiles: refusing" >&2; return 1; }
}

# Validates every description of one version: each one (validate_one), every layer directory in
# $3 has its description and every description has its directory (a missing description would
# leave that layer on the old version while the others switch). $4 (optional): the only layer
# the version may hold (--layer).
#   $1 directory holding <layer>.json files, $2 version, $3 the version directory.
validate_manifests() {
  local mdir="$1" v="$2" vdir="$3" only="${4:-}" f name d count=0
  for f in "$mdir"/*.json; do
    [[ -f "$f" ]] || continue
    name="${f##*/}"
    if [[ -n "$only" && "$name" != "$only.json" ]]; then
      echo "$name is not the layer $only: refusing" >&2; return 1
    fi
    validate_one "$f" "$v" "$vdir" || return 1
    count=$((count + 1))
  done
  while IFS= read -r d; do
    [[ -f "$mdir/${d##*/}.json" ]] || { echo "layer ${d##*/} is in $v/ but has no ${d##*/}.json description: refusing" >&2; return 1; }
    [[ -z "$only" || "${d##*/}" == "$only" ]] || { echo "directory ${d##*/} in $v/ is not the layer $only: refusing" >&2; return 1; }
  done < <(find "$vdir" -mindepth 1 -maxdepth 1 -type d ! -name '.*')
  (( count > 0 )) || { echo "no descriptions for $v" >&2; return 1; }
}

# Versions the descriptions point to now.
active_versions() {
  local f
  for f in "$TILES_DIR"/*.json; do
    [[ -f "$f" ]] || continue
    desc_version "$f"
  done | sort -u
}

# Free inodes of the tiles filesystem in percent (empty when the filesystem reports none).
inode_free_pct() {
  local iavail itotal
  read -r iavail itotal < <(df --output=iavail,itotal "$TILES_DIR" | tail -n 1) || return 0
  [[ "$iavail" =~ ^[0-9]+$ && "$itotal" =~ ^[0-9]+$ ]] && (( itotal > 0 )) || return 0
  echo $(( iavail * 100 / itotal ))
}

# The rollback target of a layer: the latest version in its history that is not the current one
# and whose tiles and saved description are still on disk. Used by --rollback and by --prune (what
# --rollback would choose is exactly what --prune keeps).   $1 layer, $2 current version (or "").
rollback_target() {
  local hist v
  hist="$(history_file "$1")"
  [[ -f "$hist" ]] || return 0
  while IFS= read -r v; do
    [[ "$v" =~ ^v[0-9]+$ && "$v" != "$2" ]] || continue
    [[ -f "$TILES_DIR/$v/.manifests/$1.json" && -d "$TILES_DIR/$v/$1" ]] || continue
    echo "$v"
    return 0
  done < <(tac "$hist")
}

# --- Rollback of one layer ---------------------------------------------------------------------
if [[ -n "$rollback" ]]; then
  desc="$TILES_DIR/$rollback.json"
  history_seed "$rollback"
  marker="$TILES_DIR/.rolled-back.$rollback"
  cur=""
  [[ ! -f "$desc" ]] || cur="$(desc_version "$desc")"
  target="$ver"
  [[ -n "$target" ]] || target="$(rollback_target "$rollback" "$cur")"
  if [[ -z "$target" ]]; then
    if (( unpublish )); then
      if [[ -f "$desc" ]]; then
        rm -f "$desc"
        log "$rollback has no earlier version: $rollback.json deleted (the layer now answers 404; tiles of $cur stay on disk)"
      else
        log "$rollback.json does not exist: nothing to do"
      fi
      exit 0
    fi
    echo "no earlier version of the layer $rollback with saved description and tiles (current: ${cur:-none}); give v<N>, or --unpublish to delete $rollback.json" >&2
    exit 1
  fi
  explicit="$ver"
  [[ "$target" != "$cur" ]] || { log "$rollback already points to $target: nothing to do"; exit 0; }
  src="$TILES_DIR/$target/.manifests/$rollback.json"
  [[ -f "$src" ]] || { echo "no saved description $src: cannot roll back to $target" >&2; exit 1; }
  validate_one "$src" "$target" "$TILES_DIR/$target"
  log "rolling back $rollback: ${cur:-none} -> $target"
  if [[ -z "$explicit" && -f "$marker" && "$(cat "$marker" 2>/dev/null)" == "$target" ]]; then
    log "NOTE: $target is the version this layer was just rolled back from, so this undoes that rollback; to go further back run: ${0##*/} --rollback $rollback v<N> (versions on disk: $(cd "$TILES_DIR" && ls -d v[0-9]* 2>/dev/null | tr '\n' ' '))"
  fi
  tmp="$TILES_DIR/.$rollback.json.new.$$"
  trap 'rm -f "$tmp"' EXIT
  cp "$src" "$tmp"
  chmod 644 "$tmp"
  [[ -z "$cur" ]] || history_add "$rollback" "$cur"
  mv -f "$tmp" "$desc"
  history_add "$rollback" "$target"
  if [[ -n "$cur" ]]; then printf '%s\n' "$cur" > "$marker"; fi
  log "$rollback.json: ${cur:-none} -> $target (other layers untouched). Check: curl -sI https://api.solindex.net/tiles/$rollback.json"
  exit 0
fi

archive="$TILES_INCOMING/tiles-$ver.tar"
manifest="$TILES_INCOMING/MANIFEST.sha256"
stage="${TILES_DIR:?}/.stage-$ver"
mnew=""
namelist="$TILES_DIR/.names.new.$$"
cleanup() {
  "${lowprio[@]}" rm -rf "${stage:?}" "${TILES_DIR:?}"/.*.new.$$
  [[ -z "$mnew" ]] || rm -rf "$mnew"
}
"${lowprio[@]}" rm -rf "${stage:?}"
trap cleanup EXIT
: > "$namelist"

# Checks one tar file before it is unpacked, from ONE listing (tar -tv, numeric owners so that the
# columns never shift): every line must be "<regular file or directory> <uid>/<gid> <size> <date>
# <time> <name>" (a link, FIFO, device or a line that does not parse refuses the upload: a FIFO
# named x.webp would hang Caddy's file_server), no absolute or `..` names. The names of the files
# go to $namelist (a path in two parts would be overwritten silently by the later one) and
# their number to $n_files.
n_files=0
inspect_tar() {
  local f="$1" listing names
  listing="$("${lowprio[@]}" tar -tvf "$f" --numeric-owner)" || { echo "cannot read $f: refusing" >&2; exit 1; }
  if [[ -z "$listing" ]] || grep -Evq '^[-d][-rwxsStT]{9} [0-9]+/[0-9]+ +[0-9]+ [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} .+$' <<<"$listing"; then
    echo "$f has entries that are not regular files or directories (links, FIFO, devices) or that cannot be read: refusing" >&2
    exit 1
  fi
  names="$(sed -E 's#^[^ ]+ [0-9]+/[0-9]+ +[0-9]+ [0-9-]+ [0-9:]+ ##' <<<"$listing")"
  if grep -Eq '(^|/)\.\.(/|$)|^/' <<<"$names"; then
    echo "unsafe member names in $f (absolute path or ..): refusing" >&2
    exit 1
  fi
  grep '^-' <<<"$listing" | sed -E 's#^[^ ]+ [0-9]+/[0-9]+ +[0-9]+ [0-9-]+ [0-9:]+ (\./)*##' >> "$namelist" || true
  n_files=$(( n_files + $(grep -c . <<<"$listing") ))
}

check_dups() {
  local dups
  dups="$(sort "$namelist" | uniq -d | head -n 5 || true)"
  [[ -z "$dups" ]] || { echo "files present in more than one part (or twice in one archive): refusing: $dups" >&2; exit 1; }
}

# Free space and inodes on the target filesystem: the staging copy and the unpacked tree both
# live there. $1: bytes of the upload.
check_space() {
  local size="$1" avail need iavail
  avail="$(df --output=avail -B1 "$TILES_DIR" | tail -n 1 | tr -dc '0-9')"
  need=$(( 2 * size + TILES_RESERVE_MB * 1024 * 1024 ))
  if [[ -z "$avail" ]] || (( avail <= need )); then
    echo "not enough free space in $TILES_DIR: $(( ${avail:-0} / 1048576 )) MB free, need more than $((need / 1048576)) MB (2 x archive + ${TILES_RESERVE_MB} MB): refusing" >&2
    exit 1
  fi
  iavail="$(df --output=iavail "$TILES_DIR" | tail -n 1 | tr -dc '0-9')"
  if [[ -n "$iavail" ]] && (( iavail > 0 )) && (( iavail < n_files + 10000 )); then
    echo "not enough free inodes in $TILES_DIR: $iavail free, the upload has $n_files entries (+ 10000 reserve): refusing" >&2
    exit 1
  fi
}

have_upload=0
part_files=()
if (( parts )); then
  # Parts: tiles-<ver>-<layer>-NN.tar, listed in MANIFEST.sha256 (output of sha256sum, names
  # without a path). Everything is checked before the first part is unpacked.
  shopt -s nullglob
  part_files=("$TILES_INCOMING/tiles-$ver-$layer"-[0-9][0-9].tar)
  shopt -u nullglob
  if (( ${#part_files[@]} == 0 )); then
    [[ -d "$TILES_DIR/$ver/.manifests" ]] || { echo "no parts $TILES_INCOMING/tiles-$ver-$layer-NN.tar and no saved descriptions in $TILES_DIR/$ver/.manifests: nothing to publish" >&2; exit 1; }
  else
    have_upload=1
    [[ -f "$manifest" ]] || { echo "$manifest is missing: refusing (sha256sum tiles-$ver-$layer-*.tar > MANIFEST.sha256)" >&2; exit 1; }
    # The list and the directory must name exactly the same files: a part that is listed but did
    # not arrive, or one that arrived but is not listed, is refused.
    listed_parts="$(awk 'NF >= 2 { n = $2; sub(/^\*/, "", n); print n }' "$manifest" | sort)"
    present_parts="$(printf '%s\n' "${part_files[@]##*/}" | sort)"
    if [[ "$listed_parts" != "$present_parts" ]]; then
      echo "MANIFEST.sha256 and the parts in $TILES_INCOMING differ: refusing" >&2
      echo "(first column: only in MANIFEST.sha256, second column: only on disk)" >&2
      comm -3 <(printf '%s\n' "$listed_parts") <(printf '%s\n' "$present_parts") >&2
      exit 1
    fi
    # Numbering without gaps: 01 ... K.
    k=0
    for f in "${part_files[@]}"; do
      k=$((k + 1))
      want="$(printf 'tiles-%s-%s-%02d.tar' "$ver" "$layer" "$k")"
      [[ "${f##*/}" == "$want" ]] || { echo "gap in the numbering of the parts: expected $want, found ${f##*/}: refusing" >&2; exit 1; }
    done
    log "verifying ${#part_files[@]} parts against MANIFEST.sha256"
    (cd "$TILES_INCOMING" && "${lowprio[@]}" sha256sum --quiet --strict -c MANIFEST.sha256) \
      || { echo "SHA-256 mismatch of a part (upload it again with rsync --partial, README \"Global basemap\"): nothing was unpacked or switched" >&2; exit 1; }
    size=0
    for f in "${part_files[@]}"; do
      inspect_tar "$f"
      size=$(( size + $(stat -c %s "$f") ))
    done
    check_dups
    check_space "$size"
    mkdir -p "$stage"
    for f in "${part_files[@]}"; do
      log "unpacking ${f##*/}"
      "${lowprio[@]}" tar -xf "$f" -C "$stage" --no-same-owner --no-same-permissions
    done
  fi
elif [[ -f "$archive" ]]; then
  have_upload=1
  log "unpacking $archive"
  inspect_tar "$archive"
  check_dups
  check_space "$(stat -c %s "$archive")"
  mkdir -p "$stage"
  "${lowprio[@]}" tar -xf "$archive" -C "$stage" --no-same-owner --no-same-permissions
fi
rm -f "$namelist"

if (( have_upload )); then
  [[ -d "$stage/tiles" ]] && root="$stage/tiles" || root="$stage"
  [[ -d "$root/$ver" && -f "$root/$ver/SHA256SUMS" ]] || { echo "the upload has no $ver/ with SHA256SUMS" >&2; exit 1; }
  # Only what is served: v<N>/ and top-level <layer>.json, nothing else. One pass: no symlinks,
  # no special files (FIFO, socket, device), no hard links.
  odd="$("${lowprio[@]}" find "$root" \( -type l -o \( ! -type f ! -type d \) -o \( -type f -links +1 \) \) -print -quit)"
  [[ -z "$odd" ]] || { echo "the upload contains a symlink, special file or hard link (${odd#"$root"/}): refusing" >&2; exit 1; }
  extra="$(find "$root" -mindepth 1 -maxdepth 1 ! -name "$ver" ! -name '*.json')"
  if [[ -n "$extra" ]]; then echo "unexpected top-level entries in the upload: $extra" >&2; exit 1; fi
  [[ -z "$(find "$root" -maxdepth 1 -name '*.json' ! -type f)" ]] || { echo "a description is not a regular file: refusing" >&2; exit 1; }
  rm -rf "${root:?}/${ver:?}/.manifests"
  # SHA256SUMS is checked as a LIST before `sha256sum -c` reads a single path from it: only
  # "<hash>  <layer>/<z>/<x>/<y>.webp" lines (no /etc/hostname, no ../, no FIFO), and the set of
  # files in v<N>/ (without SHA256SUMS itself) must be exactly the listed set.
  sums="$root/$ver/SHA256SUMS"
  if [[ ! -s "$sums" ]] || grep -Eqv '^[0-9a-f]{64} [ *][a-z]+/[0-9]+/[0-9]+/[0-9]+\.webp$' "$sums"; then
    echo "SHA256SUMS of $ver is empty or has a line that is not '<sha256>  <layer>/<z>/<x>/<y>.webp': refusing" >&2
    exit 1
  fi
  sed -E 's/^.{66}//' "$sums" | sort > "$TILES_DIR/.listed.new.$$"
  [[ -z "$(uniq -d "$TILES_DIR/.listed.new.$$" | head -n 1)" ]] || { echo "SHA256SUMS lists a path twice: refusing" >&2; exit 1; }
  (cd "$root/$ver" && "${lowprio[@]}" find . -type f ! -path ./SHA256SUMS -print | sed 's#^\./##' | sort) > "$TILES_DIR/.present.new.$$"
  if ! cmp -s "$TILES_DIR/.listed.new.$$" "$TILES_DIR/.present.new.$$"; then
    echo "SHA256SUMS and the files of $ver differ: refusing (first column: only in SHA256SUMS, second: only on disk)" >&2
    comm -3 "$TILES_DIR/.listed.new.$$" "$TILES_DIR/.present.new.$$" | head -n 10 >&2
    exit 1
  fi
  log "verifying SHA256SUMS of $ver"
  (cd "$root/$ver" && "${lowprio[@]}" sha256sum --quiet --strict -c SHA256SUMS) || { echo "SHA-256 mismatch: nothing was switched" >&2; exit 1; }
  # All descriptions are checked before v<N>/ moves or any description is replaced.
  validate_manifests "$root" "$ver" "$root/$ver" "$layer"

  if [[ -d "$TILES_DIR/$ver" ]]; then
    if cmp -s "$root/$ver/SHA256SUMS" "$TILES_DIR/$ver/SHA256SUMS"; then
      log "$ver is already in place with the same sums: tiles not copied"
    else
      echo "$TILES_DIR/$ver exists with different SHA256SUMS: versions are immutable, build a new version number" >&2
      exit 1
    fi
    # The saved descriptions are replaced as a whole (a bad old copy must not survive a rerun).
    mnew="$TILES_DIR/$ver/.manifests.new.$$"
    mkdir "$mnew"
    cp "$root"/*.json "$mnew/"
    rm -rf "${TILES_DIR:?}/${ver:?}/.manifests.old"
    [[ ! -e "$TILES_DIR/$ver/.manifests" ]] || mv "$TILES_DIR/$ver/.manifests" "$TILES_DIR/$ver/.manifests.old"
    mv "$mnew" "$TILES_DIR/$ver/.manifests"
    mnew=""
    rm -rf "${TILES_DIR:?}/${ver:?}/.manifests.old"
  else
    mkdir "$root/$ver/.manifests"
    cp "$root"/*.json "$root/$ver/.manifests/"
    "${lowprio[@]}" find "$root/$ver" -type d -exec chmod 755 {} +
    "${lowprio[@]}" find "$root/$ver" -type f -exec chmod 644 {} +
    mv "$root/$ver" "$TILES_DIR/$ver"
    log "$ver moved into $TILES_DIR"
  fi
else
  [[ -d "$TILES_DIR/$ver/.manifests" ]] || { echo "no archive $archive and no saved descriptions in $TILES_DIR/$ver/.manifests: nothing to publish" >&2; exit 1; }
  log "no archive: switching back to the saved descriptions of $ver"
  validate_manifests "$TILES_DIR/$ver/.manifests" "$ver" "$TILES_DIR/$ver" "$layer"
fi

# Descriptions (already validated): copy all to temporary names first, then rename each (atomic
# replace in the same directory), so that only cheap renames remain after the point of no return.
shopt -s nullglob
tmps=()
for src in "$TILES_DIR/$ver/.manifests"/*.json; do
  name="${src##*/}"
  history_seed "${name%.json}"
  if cmp -s "$src" "$TILES_DIR/$name" 2>/dev/null; then
    log "$name unchanged"
    history_add "${name%.json}" "$ver"
    continue
  fi
  tmp="$TILES_DIR/.$name.new.$$"
  cp "$src" "$tmp"
  chmod 644 "$tmp"
  tmps+=("$tmp")
done
for tmp in "${tmps[@]}"; do
  name="${tmp##*/}"; name="${name#.}"; name="${name%.new.*}"
  l="${name%.json}"
  # The version being replaced becomes the rollback target of this layer.
  if [[ -f "$TILES_DIR/$name" ]]; then
    old="$(desc_version "$TILES_DIR/$name")"
    [[ -z "$old" ]] || history_add "$l" "$old"
  fi
  mv -f "$tmp" "$TILES_DIR/$name"
  history_add "$l" "$ver"
  rm -f "$TILES_DIR/.rolled-back.$l"
  log "$name -> $ver"
done
shopt -u nullglob

# The upload is no longer needed once the version is in place.
if (( ${#part_files[@]} > 0 )); then
  if rm -f "${part_files[@]}" "$manifest"; then log "removed ${#part_files[@]} parts and MANIFEST.sha256"; else log "WARNING: could not remove the parts in $TILES_INCOMING; delete them by hand"; fi
elif [[ -f "$archive" ]]; then
  if rm -f "$archive"; then log "removed $archive"; else log "WARNING: could not remove $archive; delete it by hand"; fi
fi

if (( prune )); then
  # Keep: the version just published; every version any description points to now (a version
  # that holds only "mars" must not take the rover versions with it); and, for EVERY layer in
  # .history, its current version and its rollback target, chosen by the same function as
  # --rollback (not by "what this run replaced": another layer's publish or a repeated publish
  # of the same version must not lose the target).
  now_active="$(active_versions)"
  if [[ -z "$now_active" ]]; then
    log "WARNING: no description points to any version: nothing pruned"
  else
    for f in "$TILES_DIR"/*.json; do
      [[ -f "$f" ]] && history_seed "$(basename "$f" .json)"
    done
    keep=" $ver $(tr '\n' ' ' <<<"$now_active") "
    for h in "$TILES_DIR"/.history/*; do
      [[ -f "$h" ]] || continue
      hl="${h##*/}"
      hcur=""
      [[ ! -f "$TILES_DIR/$hl.json" ]] || hcur="$(desc_version "$TILES_DIR/$hl.json")"
      keep+="$hcur $(rollback_target "$hl" "$hcur") "
    done
    for d in "$TILES_DIR"/v[0-9]*; do
      [[ -d "$d" ]] || continue
      v="${d##*/}"
      if [[ "$keep" == *" $v "* ]]; then
        log "keeping $v"
      else
        "${lowprio[@]}" rm -rf "${d:?}"
        log "pruned $v"
      fi
    done
  fi
fi

# Inodes: ~690 thousand files per global version; the volume must stay at least half free.
free_pct="$(inode_free_pct)"
if [[ -n "$free_pct" ]] && (( free_pct < INODE_FREE_MIN_PCT )); then
  log "WARNING: only ${free_pct}% of the inodes are free on the tiles volume (limit ${INODE_FREE_MIN_PCT}%): prune old versions (df -i $TILES_DIR)"
elif [[ -n "$free_pct" ]]; then
  log "inodes: ${free_pct}% free"
fi

# The size is recorded for host-check.sh (it must not walk ~1 million files every 5 minutes).
size_mb="$("${lowprio[@]}" du -sm "$TILES_DIR" | cut -f1)"
printf '%s\n' "$size_mb" > "$TILES_DIR/.size_mb.new.$$" && mv -f "$TILES_DIR/.size_mb.new.$$" "$TILES_DIR/.size_mb"
log "tiles published: $ver (${size_mb} MB in $TILES_DIR). Check: curl -sI https://api.solindex.net/tiles/<layer>.json"
