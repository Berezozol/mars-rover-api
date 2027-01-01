#!/usr/bin/env bash
# Updates the Mars Rover API on the VPS: pull, build, refresh compose/Caddyfile, backup,
# migrate, restart, health check. Each step must succeed before the next one; nothing is rolled
# back and the database is never restored automatically (README, "Restore").
#
# Usage (as deploy, on the server):  /srv/mars/repo/deploy/vps/update.sh [--skip-pull]
#   --skip-pull   build what is checked out now, without git pull
# Environment: BRANCH (default master), KEEP_IMAGES (default 3).
# Re-exec: bash keeps running the copy of this file (and of lib.sh) it read before the pull, so
# when the pull moves HEAD the script re-executes the freshly pulled update.sh with --skip-pull
# (exec, once; marker MARS_UPDATE_REEXEC=1) and the rest of the run uses the new code. The lock
# (fd 9) is inherited by the exec, not taken again.
#
# Umami (UMAMI_ENABLED=true in .env, README "12. Umami") adds to steps 2, 5 and 6: the website id
# goes into the image build, db-roles.sql creates the database `umami`, the container starts
# before Caddy and umami-harden.sql is applied. Not enabled: nothing of it runs.
#
# Steps:
#   1. git pull --ff-only in /srv/mars/repo
#   2. docker build -t mars-rover-api:<commit>
#   3. copy compose.yml, Caddyfile and db-roles.sql to /srv/mars, validate the Compose file,
#      copy the web interface files out of the new image into /srv/mars/www/<commit> (Caddy
#      serves them; they go live in step 6, together with the app); CSP hash check: every inline
#      script of the staged index.html must be allowed by the Caddyfile being deployed
#   4. start db, fresh backup (backup.sh)
#   5. migrations as the owner role in a one-off container with the NEW image (the old app
#      keeps serving), then db-roles.sql (grants of the restricted role mars_app)
#   6. link www/current -> <commit>, APP_TAG=<commit> in .env, recreate app, start/reload caddy
#   7. wait for /health, check the web interface through Caddy (index.html, an asset, 404), remove old
#      images and their staged web interface files
# Holds the lock $MARS_DIR/.deploy.lock (flock, see mars_deploy_lock in lib.sh) for the whole run,
# the same one publish-frontend.sh takes: they refuse to run together.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

REPO_DIR="${REPO_DIR:-$MARS_DIR/repo}"
BRANCH="${BRANCH:-master}"
KEEP_IMAGES="${KEEP_IMAGES:-3}"
HEALTH_URL="http://127.0.0.1:8000/health"
HEALTH_TIMEOUT=120

# After the re-exec the lock is already held on fd 9 (inherited; flock on the same open file
# description succeeds again). If the marker is set but fd 9 holds no lock, take it normally.
if [[ "${MARS_UPDATE_REEXEC:-}" == "1" ]] && flock -n 9 2>/dev/null; then
  :
else
  mars_deploy_lock
fi

skip_pull=0
[[ "${1:-}" == "--skip-pull" ]] && skip_pull=1

step_name="start"
on_error() {
  echo
  echo "UPDATE FAILED at step: $step_name" >&2
  echo "Nothing was rolled back. Logs: docker compose -p $MARS_PROJECT logs --tail 200 app" >&2
  echo "Previous image tag (rollback): ${prev_tag:-unknown} -- README, \"Update and rollback\"" >&2
  notify "update FAILED at step: $step_name"
}
trap on_error ERR

step() { step_name="$1"; echo; log "== $1"; }

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (copy deploy/vps/.env.example)" >&2; exit 1; }
[[ -s "$MARS_DIR/secrets/pg_owner_password" ]] || { echo "missing $MARS_DIR/secrets/pg_owner_password (README, install step 2)" >&2; exit 1; }
# Secrets stay private to the deploy user (the secret file itself is 0644 inside a 0700
# directory: the containers read it through the bind mount).
chmod 600 "$ENV_FILE"
chmod 700 "$MARS_DIR/secrets"
chmod 644 "$MARS_DIR/secrets/pg_owner_password"
[[ -d "$REPO_DIR/.git" ]] || { echo "missing git clone $REPO_DIR" >&2; exit 1; }
prev_tag="$(env_get APP_TAG)"
# Umami (README, "12. Umami"): checked before anything is built or changed.
umami_on=0
if mars_umami_enabled; then
  umami_on=1
  mars_umami_check_env
  mars_umami_write_prefix
  mars_umami_check_dns
else
  # Umami off, but the Caddyfile still carries the block stats.solindex.net (it answers 404): Caddy
  # asks for its certificate when the block is loaded, so a missing DNS record means ACME retries in
  # the log until it exists. Only a warning here.
  mars_umami_check_dns || echo "WARNING: continuing; Caddy will retry the certificate of the stats host until DNS exists" >&2
fi

step "1/7 git pull --ff-only ($REPO_DIR, $BRANCH)"
if [[ "${MARS_UPDATE_REEXEC:-}" == "1" ]]; then
  echo "already pulled by the first pass of this run (re-executed)"
elif [[ "$skip_pull" -eq 1 ]]; then
  echo "skipped (--skip-pull)"
else
  head_before="$(git -C "$REPO_DIR" rev-parse HEAD)"
  git -C "$REPO_DIR" fetch --quiet origin "$BRANCH"
  git -C "$REPO_DIR" checkout --quiet "$BRANCH"
  git -C "$REPO_DIR" merge --ff-only "origin/$BRANCH"
  if [[ "$(git -C "$REPO_DIR" rev-parse HEAD)" != "$head_before" ]]; then
    # The running copy of this script and lib.sh are the old ones: run the new version.
    log "update.sh changed in the pull: re-running the new version"
    MARS_UPDATE_REEXEC=1 exec "$REPO_DIR/deploy/vps/update.sh" --skip-pull
  fi
fi
commit="$(git -C "$REPO_DIR" rev-parse --short=12 HEAD)"
if [[ -n "$(git -C "$REPO_DIR" status --porcelain --untracked-files=no)" ]]; then
  echo "WARNING: the clone has local changes; the image is built from the working tree"
fi
echo "Commit: $commit (previous image tag: ${prev_tag:-none})"

step "2/7 docker build -t mars-rover-api:$commit"
# The web interface build gets the Umami website id only while Umami is enabled (without it the
# build has no tracker tag; an empty value is the same as none). The id is no secret.
build_args=()
if [[ "$umami_on" -eq 1 && -n "$(env_get VITE_UMAMI_WEBSITE_ID)" ]]; then
  build_args=(--build-arg "VITE_UMAMI_WEBSITE_ID=$(env_get VITE_UMAMI_WEBSITE_ID)")
fi
docker build "${build_args[@]}" -t "mars-rover-api:$commit" "$REPO_DIR"
# From here on every compose call (and backup.sh) interpolates the new tag; .env gets it in step 6.
export APP_TAG="$commit"

step "3/7 compose.yml and Caddyfile -> $MARS_DIR"
# Third-party images must be pinned by digest: checked on the file of the clone, before it is
# copied and before anything is started (the app image of this run is the only exception).
mars_require_pinned_images "$SCRIPT_DIR/compose.yml"
# Staging changes nothing the visitors see; a failure stops the update before the database.
# Stage and check BEFORE the Caddyfile is copied: a failed run must leave /srv/mars untouched.
mars_stage_frontend "$commit"
echo "web interface files of $commit staged in $WWW_DIR/$commit"
# The inline theme script is allowed by its hash in the (enforced) Caddyfile policy; a changed
# script without a new hash would be blocked by every browser. Checked on the Caddyfile of the
# clone, which is the one being deployed (mars_check_csp, lib.sh).
step_name="3/7 CSP hash check of the web interface ($commit)"
mars_check_csp "$commit" "$SCRIPT_DIR/Caddyfile"
echo "CSP hashes of the inline scripts match the Caddyfile policy"
step_name="3/7 compose.yml and Caddyfile -> $MARS_DIR"
# Reload is decided by a marker with the hash of the Caddyfile that Caddy last loaded successfully
# (written after the reload below), not by comparing files: a run that failed after the copy
# would otherwise leave the new file in place and never reload it.
caddy_marker="$MARS_DIR/.caddyfile.loaded"
caddy_sum="$(sha256sum "$SCRIPT_DIR/Caddyfile" | cut -d' ' -f1)"
caddy_changed=0
[[ "$(cat "$caddy_marker" 2>/dev/null || true)" == "$caddy_sum" ]] || caddy_changed=1
# cp over the existing file keeps its inode: the Caddyfile is bind-mounted as a single file.
cp "$SCRIPT_DIR/compose.yml" "$MARS_DIR/compose.yml"
cp "$SCRIPT_DIR/db-roles.sql" "$MARS_DIR/db-roles.sql"
cp "$SCRIPT_DIR/Caddyfile" "$MARS_DIR/Caddyfile"
chmod 644 "$MARS_DIR/Caddyfile"
# Basemap tiles directory (compose.yml mounts it into Caddy): created here, as deploy, so that
# Docker does not create it as root; publish-tiles.sh fills it.
mkdir -p "${TILES_DIR:-$MARS_DIR/tiles}"
# Interpolation needs APP_TAG: validate with the new tag, without touching .env yet.
mars_compose config -q
echo "compose.yml valid; Caddyfile changed: $caddy_changed"

step "4/7 database up and backup"
mars_compose up -d --wait db
BACKUP_KIND=pre-update "$SCRIPT_DIR/backup.sh"

step "5/7 migrations: alembic upgrade head (one-off container, new image)"
mars_migrate
echo "Grants of the application role mars_app"
mars_apply_roles

step "6/7 app with the new image, caddy"
if grep -q '^APP_TAG=' "$ENV_FILE"; then
  sed -i "s/^APP_TAG=.*/APP_TAG=$commit/" "$ENV_FILE"
else
  printf '\nAPP_TAG=%s\n' "$commit" >>"$ENV_FILE"
fi
# The link first (atomic), then the app: Caddy never serves a half-updated interface.
mars_activate_frontend "$commit"
mars_compose up -d app
# Umami before Caddy: Caddy's /_s/ and stats. sites proxy to it. Its first start applies its own
# schema migrations (as the owner of the database `umami`, which db-roles.sql created in step 5).
# Off: the container is stopped and removed, the database and its data stay.
if [[ "$umami_on" -eq 1 ]]; then
  mars_compose --profile analytics up -d --wait --wait-timeout 240 umami
  mars_umami_harden
  echo "Umami is up (127.0.0.1:3001), country-only trigger applied"
else
  mars_compose --profile analytics rm -sf umami >/dev/null 2>&1 || true
fi
mars_compose up -d caddy
if [[ "$caddy_changed" -eq 1 ]]; then
  mars_compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile
  mars_compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
  printf '%s\n' "$caddy_sum" >"$caddy_marker"
fi

step "7/7 waiting for $HEALTH_URL (up to $HEALTH_TIMEOUT s)"
deadline=$((SECONDS + HEALTH_TIMEOUT))
until body="$(curl -fsS -m 5 "$HEALTH_URL" 2>/dev/null)"; do
  if (( SECONDS >= deadline )); then
    false  # triggers the ERR trap with this step name
  fi
  sleep 3
done
echo "Health: $body"

# Keep the newest KEEP_IMAGES tags of the app image (the running one and rollback targets).
mapfile -t stale < <(docker image ls mars-rover-api --format '{{.Tag}} {{.CreatedAt}}' \
  | grep -v '^<none>' | sort -k2 -r | awk '{print $1}' | tail -n +"$((KEEP_IMAGES + 1))")
for tag in "${stale[@]}"; do
  [[ "$tag" == "$commit" || "$tag" == "$prev_tag" ]] && continue
  docker image rm "mars-rover-api:$tag" >/dev/null 2>&1 || true
done
docker image prune -f >/dev/null
mars_prune_frontend

# Web interface after the switch (site-404 spec, AC-10). Caddy serves assets and top-level
# files from www/current; the pages (index.html) are the app's, from the same directory, and the
# app answers 200 for a route of the build and 404 for any other path. Checked through Caddy
# (--resolve to this host) after the clean-up above. Kept from the old check: the index.html
# from the app and through Caddy must be identical (the proxy changes nothing in the page). The
# site keeps working whatever the result, so this only warns (log and Telegram).
edge() { curl -sk -m 10 --resolve solindex.net:443:127.0.0.1 "$@"; }
code() { edge -o /dev/null -w '%{http_code}' "https://solindex.net$1" || true; }
site_problems=""
# The app adds page data to `/` from the database under a time limit and falls back to the plain
# index.html when it runs out (a cold cache right after the restart): one of two requests may get
# the fallback. So compare up to 3 times, and warn only if they never match.
for attempt in 1 2 3; do
  app_index="$(curl -fsS -m 10 http://127.0.0.1:8000/ 2>/dev/null || true)"
  edge_index="$(edge -f https://solindex.net/ || true)"
  [[ -n "$app_index" && "$app_index" == "$edge_index" ]] && break
  (( attempt == 3 )) || sleep 2
done
if [[ -z "$app_index" || "$app_index" != "$edge_index" ]]; then
  site_problems+=" index.html differs between the app and Caddy, or one did not answer;"
fi
asset="$(printf '%s' "$edge_index" | grep -oE 'src="/assets/[^"]+\.js"' | head -n 1 | sed -e 's/^src="//' -e 's/"$//' || true)"
if [[ -z "$asset" || "$(code "$asset")" != "200" ]]; then
  site_problems+=" the asset referenced by index.html (${asset:-none found}) is not 200;"
fi
# routes.json is looked for on disk: the app answers 200 with index.html for ANY missing
# top-level file, so its HTTP status says nothing about whether the build has it.
if [[ -f "$WWW_DIR/current/routes.json" ]]; then
  # The build lists its routes: an unknown path must be a real 404, a route a 200.
  [[ "$(code /nope)" == "404" ]] || site_problems+=" /nope is not 404 (is the app older than the build's routes.json?);"
  [[ "$(code /rovers/curiosity/timeline)" == "200" ]] || site_problems+=" /rovers/curiosity/timeline is not 200;"
else
  log "NOTE: $WWW_DIR/current has no routes.json: the 404 checks are skipped (every unknown path answers 200 by design; README, \"Site 404 release\"). Expected until the frontend with routes.json is published."
fi
if [[ -z "$site_problems" ]]; then
  echo "Web interface: pages, asset and (when routes.json exists) 404 checks are fine"
else
  log "WARNING: web interface check:$site_problems check $WWW_DIR/current, the app log and the Caddy log"
  notify "update: web interface check after $commit failed:$site_problems"
fi

trap - ERR
echo
log "UPDATE OK: mars-rover-api:$commit is serving (previous: ${prev_tag:-none})"
