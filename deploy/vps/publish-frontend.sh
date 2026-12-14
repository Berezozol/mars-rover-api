#!/usr/bin/env bash
# Makes Caddy AND the app serve the web interface of an app image: copies /app/frontend/dist out
# of mars-rover-api:<tag> into /srv/mars/www/<tag> (if not there yet), points www/current at it
# and recreates the app container so that it reads that build. update.sh does the first two by
# itself (and recreates the app); run this by hand after a ROLLBACK of the app (README, "Update
# and rollback"), so that the site serves the files of the image that is running.
#
# Usage (as deploy, on the server):  /srv/mars/repo/deploy/vps/publish-frontend.sh <tag>
# Without arguments it shows the staged releases and the active one.
# Takes the lock $MARS_DIR/.deploy.lock (flock, see mars_deploy_lock in lib.sh) that update.sh
# holds for its whole run: started during an update, it refuses and exits 1.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

if [[ $# -eq 0 ]]; then
  echo "usage: ${0##*/} <image-tag>   (docker image ls mars-rover-api; APP_TAG in $ENV_FILE is $(env_get APP_TAG))" >&2
  echo "active: $(readlink "$WWW_DIR/current" 2>/dev/null || echo none)" >&2
  ls -1 "$WWW_DIR" 2>/dev/null | grep -v '^current$' >&2 || true
  exit 2
fi
[[ $# -eq 1 ]] && mars_valid_tag "$1" || { echo "usage: ${0##*/} <image-tag>" >&2; exit 2; }
mars_deploy_lock
mars_stage_frontend "$1"
# A rollback must not be blocked: only warn when an old release's inline script is not allowed by
# the live Caddyfile (its theme script would be blocked until the hash is added).
mars_check_csp "$1" || log "WARNING: CSP hash check failed for $1; publishing anyway (the inline theme script may be blocked by browsers)"
mars_activate_frontend "$1"
log "Caddy now serves the web interface of mars-rover-api:$1 ($WWW_DIR/current -> $1)"
# TEMPORARY, until the app re-reads the www/current link by itself (site-404 spec, AC-8): the app
# resolves the link once, at start, and keeps serving (and later, after a prune, losing) that
# directory. Recreating it here makes the link and the running app agree. Remove this block when
# AC-8 is released. Chosen over "prune skips the directory the app holds": recreating is a
# few seconds of 502 (the shell page of Caddy answers 503 meanwhile), while the prune rule would
# need to ask Docker which directory a running process resolved, and the page would still be
# the old release's.
mars_compose up -d --force-recreate --no-deps app
log "App recreated: it now serves the web interface of $1"
