# Running the tests

Start the test database first: `docker compose up -d db-test` (Postgres 16 on 127.0.0.1:5434, data
in memory, no fsync; gone when the container stops). Do not run two test processes against the
same Postgres at once unless they use xdist (each worker then has its own database).

    uv run pytest -q -p no:cacheprovider            # sequential, database `mars_test`
    uv run pytest -q -p no:cacheprovider -n 12      # parallel (recommended)
    uv run pytest -q -m unit                         # fast layer, no database

Under pytest-xdist every run has an id (`MARS_TEST_RUN_ID`) and every worker its own database
`mars_test_<run id>_<worker>` (`mars_test_65a1b2c3d4_gw0`, ...), cloned with
`CREATE DATABASE ... TEMPLATE mars_test_<run id>_template`. The template is migrated once per run
under a Postgres advisory lock. Worker databases are dropped at the end of the session, the
template by the controller; databases of crashed runs (run id older than 6 hours) are swept when
the next run builds its template. Concurrent `-n` runs do not touch each other's databases. The
Postgres user needs CREATEDB.

Timings (9800 tests, 16 threads, December 2026):

| run | time |
|-----|------|
| `-n 12`, `db-test`, CA bundle loaded once (now) | 304 s (5 min) |
| `-n 10`, database on disk (before) | 1196 s (20 min) |

The CPU is the limit now. Use `127.0.0.1` in `TEST_DATABASE_URL`: on Windows `localhost` adds about
2 s to every connection.
