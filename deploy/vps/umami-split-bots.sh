#!/usr/bin/env bash
# Separates the automated visitor from real ones in Umami: moves its sessions to a second
# website (UMAMI_BOT_WEBSITE_ID in .env). The rule is umami-split-bots.sql; nothing is deleted.
#   umami-split-bots.sh             move (also run nightly by umami-retention.sh)
#   umami-split-bots.sh --dry-run   print per day (UTC) what would move; changes nothing
#   umami-split-bots.sh --undo      move everything of the second website back
# UMAMI_BOT_WEBSITE_ID empty = off. One transaction; runs as the database role `umami`.
# Exit code: 0 done, off or no Umami database; 1 failed (nothing changed); 2 bad arguments or
# bad website ids (nothing changed). Failures also send a Telegram message.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

usage="usage: ${0##*/} [--dry-run | --undo]"
mode=move
case "$#:${1:-}" in
  0:) ;;
  1:--dry-run) mode=dry-run ;;
  1:--undo) mode=undo ;;
  *) echo "$usage" >&2; exit 2 ;;
esac

fail() {
  local code="$1"
  shift
  log "UMAMI SPLIT BOTS FAILED ($mode): $*" >&2
  notify "umami split bots FAILED ($mode): $*"
  exit "$code"
}

bot_id="$(env_get UMAMI_BOT_WEBSITE_ID)"
bot_id="${bot_id,,}"
if [[ -z "$bot_id" ]]; then
  [[ "$mode" != "undo" ]] || { echo "--undo needs UMAMI_BOT_WEBSITE_ID in $ENV_FILE (the second website)" >&2; exit 2; }
  log "umami split bots: off (UMAMI_BOT_WEBSITE_ID is empty)"
  exit 0
fi
main_id="$(env_get VITE_UMAMI_WEBSITE_ID)"
main_id="${main_id,,}"
uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
[[ "$bot_id" =~ $uuid ]] || fail 2 "UMAMI_BOT_WEBSITE_ID is not a UUID"
[[ "$main_id" =~ $uuid ]] || fail 2 "VITE_UMAMI_WEBSITE_ID is empty or not a UUID"
[[ "$bot_id" != "$main_id" ]] || fail 2 "UMAMI_BOT_WEBSITE_ID equals VITE_UMAMI_WEBSITE_ID"

cid="$(mars_compose ps -q db 2>/dev/null | head -n 1)"
[[ -n "$cid" ]] || fail 1 "the db container is not running"
exists="$(mars_compose exec -T db psql -U mars -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'umami'")" \
  || fail 1 "cannot query the database server"
if [[ "$exists" != "1" ]]; then
  log "no database umami: nothing to do"
  exit 0
fi

# psql as the role `umami`, SQL on stdin, the two ids as psql variables.
umami_psql() {
  mars_compose exec -T db psql -U umami -d umami -q -v ON_ERROR_STOP=1 \
    -v main_id="$main_id" -v bot_id="$bot_id" -At -F '=' -f -
}

sites="$(umami_psql <<'SQL'
SELECT count(*) FROM public.website
WHERE website_id IN (:'main_id'::uuid, :'bot_id'::uuid) AND deleted_at IS NULL;
SQL
)" || fail 1 "cannot read the table website (see above)"
[[ "$sites" == "2" ]] || fail 2 "a website id of .env does not exist in Umami (or was deleted)"

sql_file="$SCRIPT_DIR/umami-split-bots.sql"
[[ "$mode" != "undo" ]] || sql_file="$SCRIPT_DIR/umami-split-bots-undo.sql"
[[ -r "$sql_file" ]] || fail 1 "cannot read $sql_file"

# The whole transaction on stdin. An error stops psql before COMMIT, and the server rolls back.
transaction() {
  # The role has statement_timeout = 10s (db-roles.sql, for the public endpoint): the first
  # run moves everything collected so far and may need longer.
  printf '%s\n' 'BEGIN;' "SET LOCAL statement_timeout = '5min';" "SET LOCAL search_path = public, pg_temp;" \
    'SET LOCAL client_min_messages = warning;'
  cat "$sql_file"
  if [[ "$mode" == "dry-run" ]]; then
    cat <<'SQL'
SELECT 'day ' || (created_at AT TIME ZONE 'UTC')::date
       || ' sessions=' || count(DISTINCT session_id)
       || ' pageviews=' || count(*) FILTER (WHERE event_type = 1)
FROM website_event
WHERE event_id IN (SELECT event_id FROM umami_split_events)
GROUP BY (created_at AT TIME ZONE 'UTC')::date
ORDER BY (created_at AT TIME ZONE 'UTC')::date;
ROLLBACK;
SQL
  else
    printf '%s\n' 'COMMIT;'
  fi
}

out="$(transaction | umami_psql)" || fail 1 "SQL error, nothing was changed (see above)"
summary="$(grep -v '^day ' <<<"$out" | tr '\n' ' ')"
case "$mode" in
  dry-run)
    grep '^day ' <<<"$out" || echo "no day has anything to move"
    log "umami split bots DRY RUN, nothing changed; would move: $summary"
    ;;
  undo) log "umami split bots UNDO done; moved back: $summary" ;;
  move) log "umami split bots OK; moved: $summary" ;;
esac
