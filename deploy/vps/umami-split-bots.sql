-- Moves the sessions of the automated visitor from the public website to a second website of
-- the same Umami ("Sol Index - automated"). Nothing is deleted: only website_id changes, and
-- umami-split-bots-undo.sql puts everything back. Spec: docs/proposals/stage-23-bot-filter.md.
--
-- THE RULE LIVES HERE (and only here). When the robot changes its fingerprint, edit this file.
--   fingerprint: Chrome, Linux, screen 1920x1080, language en-US (a NULL field never matches)
--   behaviour:   no visit of the session has two different pages (page views, event_type 1)
--   not yet:     sessions with a view in the last hour, and new sessions created in the last
--                hour, wait for the next run
-- A session already moved that sends new events (Umami accepts them and records them under
-- the public website, the session row stays on the second one) has those events moved too.
--
-- Plain SQL, no psql commands, no BEGIN/COMMIT: the CALLER opens the transaction
-- (umami-split-bots.sh). Parameters: the ids of the public and of the second website. The last
-- statement does the move and returns (what, n). Tables: the ones Umami fills for page views
-- plus their data tables (deploy/README.md, section 12, "Automated visitor").

DROP TABLE IF EXISTS umami_split_sessions;
DROP TABLE IF EXISTS umami_split_events;

CREATE TEMP TABLE umami_split_sessions ON COMMIT DROP AS
SELECT s.session_id
FROM session s
WHERE (
    (
      s.website_id = :'main_id'::uuid
      AND s.browser = 'chrome'
      AND s.os = 'Linux'
      AND s.screen = '1920x1080'
      AND s.language = 'en-US'
      -- a session written a moment ago may not have its events yet
      AND s.created_at <= now() - interval '1 hour'
      AND NOT EXISTS (
        SELECT 1 FROM website_event e
        WHERE e.session_id = s.session_id AND e.event_type = 1  -- page views only
        GROUP BY e.visit_id
        HAVING count(DISTINCT e.url_path) > 1
      )
    )
    -- moved on an earlier night and back with new events
    OR (
      s.website_id = :'bot_id'::uuid
      AND EXISTS (
        SELECT 1 FROM website_event e
        WHERE e.session_id = s.session_id AND e.website_id = :'main_id'::uuid
      )
    )
  )
  AND NOT EXISTS (
    SELECT 1 FROM website_event e
    WHERE e.session_id = s.session_id AND e.created_at > now() - interval '1 hour'
  );

CREATE TEMP TABLE umami_split_events ON COMMIT DROP AS
SELECT e.event_id
FROM website_event e
JOIN umami_split_sessions m ON m.session_id = e.session_id
WHERE e.website_id = :'main_id'::uuid;

WITH moved_session AS (
  UPDATE session SET website_id = :'bot_id'::uuid
  WHERE website_id = :'main_id'::uuid
    AND session_id IN (SELECT session_id FROM umami_split_sessions)
  RETURNING 1
),
moved_event AS (
  UPDATE website_event SET website_id = :'bot_id'::uuid
  WHERE event_id IN (SELECT event_id FROM umami_split_events)
  RETURNING 1
),
moved_event_data AS (
  UPDATE event_data SET website_id = :'bot_id'::uuid
  WHERE website_id = :'main_id'::uuid
    AND website_event_id IN (SELECT event_id FROM umami_split_events)
  RETURNING 1
),
moved_session_data AS (
  UPDATE session_data SET website_id = :'bot_id'::uuid
  WHERE website_id = :'main_id'::uuid
    AND session_id IN (SELECT session_id FROM umami_split_sessions)
  RETURNING 1
)
SELECT 'session' AS what, count(*) AS n FROM moved_session
UNION ALL SELECT 'website_event', count(*) FROM moved_event
UNION ALL SELECT 'event_data', count(*) FROM moved_event_data
UNION ALL SELECT 'session_data', count(*) FROM moved_session_data;
