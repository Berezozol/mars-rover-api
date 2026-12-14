-- Privacy hardening of the Umami database: keep the country of a visitor, drop region and
-- city. Umami resolves all three from its bundled GeoLite2 City file and has no setting to
-- keep only the country (stand test of 2026-12-13), so a trigger blanks them on every
-- insert/update of a session row. Idempotent.
--
-- Run as the role `umami` (owner of the database and its tables) over the local socket of the db
-- container, NOT as the superuser `mars`: a trigger function that Umami's owner can replace must
-- never run with superuser rights. AFTER Umami has started once (its migrations create the table
-- `session`): update.sh does it. The retention job (umami-retention.sh) also blanks any row that
-- slipped in before the trigger existed.
--
-- Fails loudly (and creates nothing) when `session` has no `region` or `city` column, i.e. after an
-- Umami update that changed the table: a trigger that assigns to a missing column would make
-- every insert fail and collection would stop without a visible error.
\set ON_ERROR_STOP on

DO $$
BEGIN
  IF (SELECT count(*) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'session'
        AND column_name IN ('region', 'city')) <> 2 THEN
    RAISE EXCEPTION 'umami-harden: table session has no region/city columns (Umami schema changed): not applying the trigger, review umami-harden.sql (deploy/README.md, section 12)';
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION public.mars_session_country_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.region := NULL;
  NEW.city := NULL;
  RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS mars_session_country_only ON public.session;
CREATE TRIGGER mars_session_country_only
  BEFORE INSERT OR UPDATE ON public.session
  FOR EACH ROW EXECUTE FUNCTION public.mars_session_country_only();

UPDATE public.session SET region = NULL, city = NULL WHERE region IS NOT NULL OR city IS NOT NULL;
