#!/usr/bin/env bash
# Retention of the Umami database: deletes events (and their data) older than
# UMAMI_RETENTION_DAYS (.env, default 400), then sessions that have no event left, and blanks
# region and city of any session row (the trigger in umami-harden.sql does it for new rows).
# Umami has no retention setting of its own. Idempotent: a second run deletes nothing. Before
# that it runs umami-split-bots.sh (moves the automated visitor to a second website). The SQL
# runs as the role `umami` (owner of its database, local socket of the db container), never as
# the superuser `mars`.
# Run by the systemd timer mars-umami-retention.timer (daily) as the deploy user; a failure is
# a failed unit and a Telegram message. Does nothing when the db container or the umami
# database does not exist (Umami never enabled).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

days="$(env_get UMAMI_RETENTION_DAYS)"
days="${days:-400}"
if ! [[ "$days" =~ ^[0-9]+$ ]] || (( days < 30 )); then
  log "UMAMI_RETENTION_DAYS must be a whole number of at least 30 (got '$days')" >&2
  notify "umami retention FAILED: bad UMAMI_RETENTION_DAYS '$days'"
  exit 2
fi

fail() { log "UMAMI RETENTION FAILED: $*" >&2; notify "umami retention FAILED: $*"; exit 1; }

cid="$(mars_compose ps -q db 2>/dev/null | head -n 1)"
[[ -n "$cid" ]] || fail "the db container is not running"
exists="$(mars_compose exec -T db psql -U mars -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'umami'")" \
  || fail "cannot query the database server"
if [[ "$exists" != "1" ]]; then
  log "no database umami: nothing to do"
  exit 0
fi

# First separate the automated visitor (umami-split-bots.sh; off without UMAMI_BOT_WEBSITE_ID).
# Its failure sends its own Telegram message, does not stop the retention below, and leaves the
# unit failed. `bash` so that the executable bit does not matter.
split_failed=0
bash "$SCRIPT_DIR/umami-split-bots.sh" || split_failed=1

# One transaction: either everything or nothing. Tables: those Umami fills for page views.
out="$(mars_compose exec -T db psql -U umami -d umami -q -v ON_ERROR_STOP=1 -v days="$days" -At -f - <<'SQL'
BEGIN;
CREATE TEMP TABLE r (what text, n bigint) ON COMMIT DROP;
WITH d AS (DELETE FROM public.event_data WHERE created_at < now() - make_interval(days => :days) RETURNING 1)
  INSERT INTO r SELECT 'event_data', count(*) FROM d;
WITH d AS (DELETE FROM public.website_event WHERE created_at < now() - make_interval(days => :days) RETURNING 1)
  INSERT INTO r SELECT 'website_event', count(*) FROM d;
WITH d AS (DELETE FROM public.session_data WHERE created_at < now() - make_interval(days => :days) RETURNING 1)
  INSERT INTO r SELECT 'session_data', count(*) FROM d;
-- A session lives up to a month (salt rotation): keep it while any of its events is kept.
WITH d AS (
  DELETE FROM public.session s
  WHERE s.created_at < now() - make_interval(days => :days)
    AND NOT EXISTS (SELECT 1 FROM public.website_event e WHERE e.session_id = s.session_id)
  RETURNING 1)
  INSERT INTO r SELECT 'session', count(*) FROM d;
WITH d AS (UPDATE public.session SET region = NULL, city = NULL
           WHERE region IS NOT NULL OR city IS NOT NULL RETURNING 1)
  INSERT INTO r SELECT 'session_geo_blanked', count(*) FROM d;
SELECT what || '=' || n FROM r ORDER BY what;
COMMIT;
SQL
)" || fail "SQL error (see above)"
log "umami retention OK (older than $days days): $(tr '\n' ' ' <<<"$out")"
[[ "$split_failed" -eq 0 ]] || exit 1
