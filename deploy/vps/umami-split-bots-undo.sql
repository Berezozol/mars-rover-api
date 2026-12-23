-- Reverse of umami-split-bots.sql: every row of the second website goes back to the public one.
-- Plain SQL, no psql commands, no BEGIN/COMMIT: the caller opens the transaction. Returns
-- (what, n).

WITH moved_session AS (
  UPDATE session SET website_id = :'main_id'::uuid WHERE website_id = :'bot_id'::uuid RETURNING 1
),
moved_event AS (
  UPDATE website_event SET website_id = :'main_id'::uuid WHERE website_id = :'bot_id'::uuid RETURNING 1
),
moved_event_data AS (
  UPDATE event_data SET website_id = :'main_id'::uuid WHERE website_id = :'bot_id'::uuid RETURNING 1
),
moved_session_data AS (
  UPDATE session_data SET website_id = :'main_id'::uuid WHERE website_id = :'bot_id'::uuid RETURNING 1
)
SELECT 'session' AS what, count(*) AS n FROM moved_session
UNION ALL SELECT 'website_event', count(*) FROM moved_event
UNION ALL SELECT 'event_data', count(*) FROM moved_event_data
UNION ALL SELECT 'session_data', count(*) FROM moved_session_data;
