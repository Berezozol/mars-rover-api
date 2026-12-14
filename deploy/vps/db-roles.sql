-- Application database role `mars_app`: what the running API may do. Idempotent.
--
-- Run by the postgres image on the first start (mounted into docker-entrypoint-initdb.d) and by
-- update.sh / restore.sh through `psql -f -` on an existing volume, after every migration and
-- after a restore (a restored dump does not carry these grants: backups use --no-acl).
-- Connect as the owner `mars` to the database `mars`. The password comes from the environment
-- of the db container (APP_DB_PASSWORD, from .env) via \getenv, so it is on no command line.
--
-- The role may SELECT/INSERT/UPDATE/DELETE on tables and use sequences. It cannot create
-- objects, truncate, change the schema, create roles or databases. A runtime check of app/
-- found no DDL, TRUNCATE, VACUUM/ANALYZE or REFRESH MATERIALIZED VIEW (advisory locks need no
-- privilege).

\set ON_ERROR_STOP on
\getenv app_password APP_DB_PASSWORD

-- Create the role once; refresh its attributes and password every time.
SELECT format('CREATE ROLE mars_app LOGIN PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mars_app')
\gexec

SELECT format(
  'ALTER ROLE mars_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'app_password')
\gexec

-- Connect only through this role; nobody else gets in by PUBLIC.
REVOKE ALL ON DATABASE mars FROM PUBLIC;
GRANT CONNECT ON DATABASE mars TO mars_app;

-- The maintenance databases are not for ordinary roles either: without this any role with a
-- password (`umami`, `mars_app`) could connect to `postgres` and read the catalog (roles, database
-- names, sizes). Only the superuser `mars` uses them (backups, host-check, restores:
-- `-U mars -d postgres`), and a superuser needs no CONNECT privilege.
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO mars_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO mars_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO mars_app;

-- Objects created later by migrations (run as `mars`) are usable by the app at once.
ALTER DEFAULT PRIVILEGES FOR ROLE mars IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mars_app;
ALTER DEFAULT PRIVILEGES FOR ROLE mars IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO mars_app;

-- Alembic's bookkeeping is not the app's business.
SELECT 'REVOKE ALL ON TABLE public.alembic_version FROM mars_app'
WHERE to_regclass('public.alembic_version') IS NOT NULL
\gexec

-- Umami analytics (deploy/README.md, "12. Umami"): role and database `umami`, only when the
-- db container got UMAMI_DB_PASSWORD (compose.yml passes it from .env, empty = skipped). The
-- role owns its database, because Umami applies its own schema migrations at start. It is not
-- granted anything in `mars` (CONNECT on `mars` is revoked from PUBLIC above, so
-- `psql -U umami -d mars` is refused), and `mars_app` cannot connect to `umami`.
\getenv umami_password UMAMI_DB_PASSWORD
\if :{?umami_password}
SELECT (:'umami_password' <> '') AS umami_on \gset
\else
\set umami_on false
\endif

\if :umami_on
SELECT format('CREATE ROLE umami LOGIN PASSWORD %L', :'umami_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'umami')
\gexec

SELECT format(
  'ALTER ROLE umami WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'umami_password')
\gexec

-- Limits of a role that the internet can drive through the public /_s/api/send: at most 20
-- sessions (Umami's pool is smaller; a flood of events cannot exhaust max_connections of the shared
-- Postgres) and no statement longer than 10 s (a slow query cannot pile up behind the pool).
-- Both apply to new sessions. Umami's schema migrations run in the same role and pass (stand test).
ALTER ROLE umami CONNECTION LIMIT 20;
ALTER ROLE umami SET statement_timeout = '10s';

-- CREATE DATABASE cannot run inside a transaction: psql runs each statement on its own here.
SELECT 'CREATE DATABASE umami OWNER umami'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'umami')
\gexec

REVOKE ALL ON DATABASE umami FROM PUBLIC;
GRANT CONNECT ON DATABASE umami TO umami;
\endif
