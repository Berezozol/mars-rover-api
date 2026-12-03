# Deploy

The application image is built from the root `Dockerfile`. Production moves to a Contabo VPS with
Caddy and its own domain (section "VPS (Contabo) + Caddy"); until the move is done and checked,
the owner's laptop behind Tailscale Funnel (section "Laptop + Tailscale Funnel") is the
production, and afterwards the fallback.

Contents:

- [Build](#build), [Run against the local dev database](#run-against-the-local-dev-database),
  [Migrations](#migrations), [Environment variables](#environment-variables)
- [VPS (Contabo) + Caddy](#vps-contabo--caddy): decisions, install, update and rollback, backups
  and restore, admin through an SSH tunnel, monitoring, checks after a rollout, migration from
  the laptop, incidents
- [Laptop + Tailscale Funnel](#laptop--tailscale-funnel) (fallback): install, first data transfer, Funnel,
  autostart, updates, backups and restore, logs
- [Monitoring](#monitoring): external uptime monitor, Telegram alerts, alert test
- [Smoke test](#smoke-test)

## Build

```
docker build -t mars-rover-api .
```

The image: `python:3.13-slim` (pinned), runtime dependencies only (`uv sync --frozen --no-dev`),
non-root user `app` (uid 10001), port 8000, `HEALTHCHECK` on `/health` (unhealthy when the
database is unreachable). It contains `app/`, `migrations/`, `alembic.ini` and the built web
interface (`/app/frontend/dist`); no `.env`, no tests, no Node.

The interface is built inside the image: a `node:26` stage runs `npm ci` and `npm run build` in
`frontend/` and only `dist/` is copied into the runtime stage (`FRONTEND_DIST_DIR`, set to
`/app/frontend/dist` in the image).

## Run against the local dev database

Start Postgres first: `docker compose up -d db` (host port 5433). From a container the host is
`host.docker.internal`.

```
docker run --rm -p 8000:8000 -e DATABASE_URL=postgresql+asyncpg://mars:mars@host.docker.internal:5433/mars mars-rover-api
curl http://localhost:8000/health
```

## Migrations

The container never migrates on start. Apply migrations as a separate step before starting a
new version, with the same image:

```
docker run --rm -e DATABASE_URL=... mars-rover-api alembic upgrade head
```

On the laptop this is step 4 of `update.ps1` (`docker compose run --rm app alembic upgrade head`).

## Environment variables

All settings come from the environment (`app/core/config.py`; defaults and comments in
`.env.example`, for the laptop in `deploy/laptop/.env.example`). The `.env` file is not part of
the image.

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | yes | `postgresql+asyncpg://user:password@host:port/db` |
| `ENVIRONMENT` | no | `dev` / `test` / `prod` |
| `LOG_LEVEL` | no | default `INFO` |
| `SYNC_ENABLED` | no | `true` starts the in-process sync scheduler. With several replicas set it on **one** replica only |
| `SYNC_INTERVAL_MINUTES`, `SYNC_OVERLAP_SOLS`, `SYNC_CHUNK_SOLS` | no | sync tuning |
| `UPSTREAM_*`, `M2020_*`, `MSL_*` | no | upstream feeds; defaults work. `M2020_FEED_URL` / `MSL_FEED_URL` are the feed URLs (used by the alert test) |
| `ADMIN_TOKEN` | no | enables `/api/v2/admin/*`; empty = admin routes return 404. At least 16 characters. Pass as a secret |
| `CORS_ORIGINS` | no | JSON list, default `["*"]` |
| `DB_CONNECT_TIMEOUT_SECONDS` | no | default 5 |
| `FORWARDED_ALLOW_IPS` | no | uvicorn trusts `X-Forwarded-*` only from these addresses (default `127.0.0.1`); set to the reverse proxy address behind a proxy; comma-separated addresses and CIDR networks. Avoid `*` (the client then controls its own IP). Laptop: Docker gateway ranges (see below). VPS: `172.28.0.1,127.0.0.1` (fixed compose subnet, see "VPS (Contabo) + Caddy") |
| `RATE_LIMIT_ENABLED` | no | default `true`: per-IP limit on `/api/v1`, `/mars-photos/api/v1`, `/api/v2` |
| `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_HOUR` | no | defaults 60 and 2000; exceeding either gives `429` with `Retry-After` |
| `ADMIN_AUTH_MAX_FAILURES`, `ADMIN_AUTH_WINDOW_MINUTES` | no | defaults 10 and 15: after that many `401` from one IP in the window, admin answers `429` to that IP until the window ends |
| `SYNC_STALE_HOURS` | no | default 24: `/health/sync` reports a rover stale when its last successful sync is older |
| `HEALTH_SYNC_CACHE_SECONDS` | no | default 30: in-memory cache of the `/health/sync` result (0 = no cache); the answer may lag the database by up to this long |
| `PHOTOS_STALE_DAYS` | no | default 21: stale when the newest photo is older (Perseverance raw images are published with a delay of over 10 days; solar conjunction can pause data for ~2 weeks) |
| `TELEGRAM_BOT_TOKEN` | no | **secret**. Application alerts are on only when both it and `TELEGRAM_CHAT_ID` are set |
| `TELEGRAM_CHAT_ID` | no | chat (user or group) that receives alerts |
| `TELEGRAM_API_BASE` | no | default `https://api.telegram.org` |
| `ALERT_CHECK_INTERVAL_MINUTES` | no | default 60: how often stale data is checked; failed or partial syncs alert at once |
| `MER_IMAGE_CACHE_DIR` | no | default `data/mer-images` (`/app/data/mer-images` in the image, writable by `app`): disk cache of Spirit/Opportunity full-size JPEGs converted from PDS `.img`. Laptop: a named volume is mounted there, keep the default |
| `MER_IMAGE_CACHE_MAX_MB` | no | default 5120 (5 GB): cache size limit. The cache can be deleted at any time, it is rebuilt on demand |
| `MER_CONVERT_CONCURRENCY` | no | default 2: simultaneous conversions (CPU and memory) |
| `MER_CONVERT_TIMEOUT_SECONDS` | no | default 60: time limit of one conversion |
| `MER_CONVERT_QUEUE` | no | default 8: conversions waiting for a free slot; beyond that the request is refused |
| `MER_PDS_MAX_RPS` | no | default 2: requests per second to NASA PDS from all conversions together |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | no | defaults 10 and 5: connection pool of the HTTP engine (at most size + overflow connections). Startup refuses a pool above 50 combined (Postgres `max_connections` is 100; the rest is for the worker, `pg_dump` and admin sessions). The laptop does not set them, the defaults are right |
| `HEAVY_QUERY_CONCURRENCY` | no | default 2: heavy v2 searches running at once; extra ones get `503 service_busy` (`Retry-After: 5`) immediately. Must be at least 1 and below pool size + overflow. Not set on the laptop |

The server runs a single uvicorn process (no `--workers`): the scheduler, the rate-limit counters
and the alert state live in-process.

## VPS (Contabo) + Caddy

Production target after the move off the laptop (owner's decision, 2026-11-22). The laptop
section below stays as the fallback until the VPS has served for a while; `deploy/laptop/` is
not changed. No Tailscale: SSH is open on port 22 (key only), the admin API is reached through
an SSH tunnel.

```
Internet --HTTPS--> Caddy (host network, Let's Encrypt) --HTTP--> 127.0.0.1:8000
    --> Docker port forward --> app container (uvicorn, SYNC_ENABLED) --> db container (Postgres 16)
```

Server: Contabo Cloud VPS 6 (6 vCPU, 12 GB RAM, 200 GB SSD), Ubuntu 24.04, IPv4
`<VPS_IP>`, IPv6 `<VPS_IPV6>` (the real addresses are in the owner's notes, not in the repository). Contabo panel firewall `mars-web`: TCP 22,
80, 443 (UDP 443 is not open, so HTTP/3 is off in the Caddyfile). Domain `solindex.net` (DNS at
Contabo): explicit A/AAAA for the apex, `api` and `www` (no wildcard since 2026-11-23), CAA
`letsencrypt.org`; mail for the domain is forwarded by ImprovMX (MX and SPF records only).

| Host | Serves |
|---|---|
| `api.solindex.net` | the API (v1, v2, `/health`, `/developers`, `/llms.txt`) |
| `solindex.net` | Sol Index (the app serves `frontend/dist` at `/`); the API paths work here too |
| `www.solindex.net` | `301` to `https://solindex.net{uri}` |

Done once by hand on 2026-11-22 and recorded in `deploy/vps/bootstrap.sh` (idempotent): user
`deploy` (key, sudo without password, group `docker`); root login, password login and the
default `ubuntu` user disabled; `ufw` 22/tcp, 80/tcp, 443/tcp, 443/udp; unattended security
updates with a reboot at 05:00 UTC; `fail2ban` for sshd; time zone UTC; 2 GB swap; Docker CE 29
with compose v5 (`json-file` 10 MB x 5, `live-restore`); directory `/srv/mars`.

Layout on the server:

| Path | What |
|---|---|
| `/srv/mars/repo/` | git clone of the project (scripts and units run from here) |
| `/srv/mars/compose.yml`, `Caddyfile`, `db-roles.sql` | live copies; `update.sh` refreshes them from `deploy/vps/` |
| `/srv/mars/.env` | from `deploy/vps/.env.example`, `chmod 600`, never committed |
| `/srv/mars/secrets/pg_owner_password` | password of the schema owner `mars` (file in a `chmod 700` directory); not in `.env`, so the app container never holds it |
| `/srv/mars/backups/` | `mars-<UTC stamp>.dump`, `backup.log` |

Files in `deploy/vps/`:

| File | What |
|---|---|
| `compose.yml` | project `mars`: `db` (Postgres 16 tuned for 12 GB, memory limit 4 GB), `app` (`mars-rover-api:<commit>`, `127.0.0.1:8000`, 3 GB, read-only root file system), `migrate` (one-off Alembic as the owner role), `caddy` (host network, minimal capabilities); fixed subnet `172.28.0.0/24`; volumes `mars_pgdata`, `mars_mer_images`, `mars_caddy_data` |
| `db-roles.sql` | idempotent creation of the restricted role `mars_app` and its grants |
| `Caddyfile` | HTTPS, one upstream for both hosts, `www` redirect, admin closed (404), URL/header/body limits, timeouts, HSTS and protective headers, no `Server`/`Via`, no compression, JSON logs without credentials |
| `.env.example` | all variables of the VPS `.env` |
| `update.sh` | pull, build, copy compose/Caddyfile, backup, migrate, restart, health check |
| `backup.sh`, `restore.sh`, `verify-backup.sh` | weekly dump (4 kept), pre-update dump (3 kept) and pre-import dump (2 kept) with `.sha256`, restore, weekly restore test |
| `pull-backup.ps1` | runs on the owner's Windows computer: downloads the newest verified dump (size and SHA-256 checked), keeps 12 |
| `host-check.sh` | disk, memory, containers, `/health`, HTTPS, backup age -> Telegram |
| `rad-import.sh`, `weather-import.sh`, `rad-sync.sh` | import of an export file (status, backup, import, status), monthly `rad sync` (7a) |
| `systemd/` | timers: `mars-backup` (Sunday 02:30 UTC), `mars-verify-backup` (Sunday 03:30 UTC), `mars-hostcheck` (every 5 min), `mars-rad-sync` (1st of the month, 06:00 UTC; enable after the RAD import, 7a) |
| `bootstrap.sh` | server preparation (already applied), installs the units |
| `lib.sh` | helpers sourced by the scripts |

### Decisions

- **`FORWARDED_ALLOW_IPS=172.28.0.1`** (default in `compose.yml`). Caddy runs on the host
  network and connects to `127.0.0.1:8000`; Docker forwards that to the container. With the
  userland proxy (default) the container sees the connection coming from the gateway of its
  network, `172.28.0.1` (the subnet is fixed for this reason). That is the host itself, so no
  remote client can be mistaken for the proxy, and the list is a single address (the laptop
  trusts whole ranges). This is derived, not yet measured: the rehearsal must show it ("Checks
  after a rollout", real client IP). **If the app log shows another peer** (for example
  `127.0.0.1`, when Docker forwards by iptables instead of the userland proxy): set
  `FORWARDED_ALLOW_IPS=<that exact address>` in `.env`, run `docker compose up -d app`, repeat
  the check. Add a second address only if both really occur; never `*`, never a range.
- **`PUBLIC_BASE_URL=https://api.solindex.net`.** The app builds absolute links from it in v2
  photo `images.*` links, the RSS feed, `/developers` and `/llms.txt`; only one origin can be
  configured. These links are for API clients, so the API host is the right one. Sol Index calls
  the API with same-origin relative URLs (`VITE_API_BASE` empty), so it is unaffected.
  Redirects of the framework (`/api/v1/rovers/curiosity` -> `.../`) keep the host the client
  used, because Caddy passes `Host` through and the `https` scheme comes from
  `X-Forwarded-Proto`.
- **Real client IP.** Caddy replaces `X-Forwarded-For` with the connecting address
  (`header_up X-Forwarded-For {remote_host}`): a client-sent chain is never forwarded. The
  rate limiter is per IP and relies on this.
- **No compression in Caddy.** The app gzips itself, and the rate limit prices v1 responses by
  their compressed size; a second layer would change the price and double-encode.
- **HSTS** is `max-age=31536000` (1 year) since 2026-11-22, raised from 300 s on the owner's
  decision before the quiet week this text first asked for; `includeSubDomains`/`preload` only
  when every subdomain is on HTTPS. To back out, serve `max-age=0` until browsers have
  revisited.
- **Two database roles.** `mars` owns the schema: the db container, migrations (service
  `migrate`, run by `update.sh` and `restore.sh`), backups and restores use it; its password is
  only in `secrets/pg_owner_password`. The running app connects as `mars_app` (password
  `APP_DB_PASSWORD` in `.env`): `LOGIN` only, no superuser/createdb/createrole, `SELECT/INSERT/
  UPDATE/DELETE` on the tables and `USAGE` on sequences of schema `public`, no `CREATE`, no
  `TRUNCATE`, no access to `alembic_version`. `ALTER DEFAULT PRIVILEGES FOR ROLE mars` makes
  tables of future migrations usable at once. `db-roles.sql` does it all, idempotently: the
  postgres image runs it on the first start (empty volume), `update.sh` and `restore.sh` run
  it again after migrations and restores (a restored dump carries no grants: dumps are made
  with `--no-acl`). A check of `app/` found no runtime DDL, `TRUNCATE`, `VACUUM`/`ANALYZE` or
  `REFRESH MATERIALIZED VIEW`; advisory locks need no privilege. Verified locally against
  Postgres 16: `create table` and `truncate` are refused, a table created later by `mars`
  is writable by `mars_app`, the app answers `/health` and `/api/v2/rovers`.
  Consequence: a future release that needs owner rights at runtime (a `CREATE`, a
  `TRUNCATE`) fails with `permission denied` in the app log; the fix belongs in the code or in
  `db-roles.sql`, not in giving the app the owner password.
- **Container hardening.** `app`: read-only root file system (writable: the MER cache volume and
  `/tmp`), all capabilities dropped, `no-new-privileges`, CPU/PID/memory limits. `caddy`:
  read-only, only `NET_BIND_SERVICE`, `no-new-privileges`, writable `/data`, `/config`, `/tmp`.
  `db`: `no-new-privileges`, limits. Caddy runs as root inside its container (with few capabilities); a
  container escape is still a risk (accepted, see below).
- **Protective headers** on both public hosts (Caddy sets them only when the app did not):
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`,
  `Content-Security-Policy: frame-ancestors 'none'`, plus HSTS above. The Caddy access log
  deletes the `X-Admin-Token`, `Authorization` and `Cookie` request headers.
- **Admin API** (`/api/v2/admin*`) answers `404` on both public hosts and is reachable only
  through the SSH tunnel to `127.0.0.1:8000`.
- **One scheduler.** `SYNC_ENABLED=true` in `.env` (read by `compose.yml`) on the only app
  instance. With several replicas it must be `true` on one replica only; migrations are never
  run by a replica at start (separate step in `update.sh`).
- **Subnet.** `172.28.0.0/24` must not clash with other networks on the host
  (`docker network ls`, `ip route`).

### 1. Install from scratch

Server preparation (`bootstrap.sh`) is done. What remains, as `deploy` over SSH:

1. Clone the repository: `git clone <repository URL> /srv/mars/repo`. If it is private, create a
   read-only deploy key on the server (`ssh-keygen -t ed25519 -f ~/.ssh/mars-deploy-key`), add
   the public key to the repository (Settings -> Deploy keys, read-only) and use the SSH URL.
2. Secrets. `cp /srv/mars/repo/deploy/vps/.env.example /srv/mars/.env && chmod 600 /srv/mars/.env`,
   then fill in `APP_DB_PASSWORD`, `ADMIN_TOKEN` (or leave it empty), Telegram variables
   ("Monitoring"); leave `APP_TAG` empty (`update.sh` sets it). Generate each password with
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` (URL-safe: it goes into
   `DATABASE_URL`). The owner password goes into a file, not into `.env`:
   `umask 077; python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" > /srv/mars/secrets/pg_owner_password`
   (`update.sh` then sets the modes the containers need: directory `700`, file `644`).
3. Check DNS from the server: `getent hosts solindex.net api.solindex.net www.solindex.net`
   (must give `<VPS_IP>`). Caddy cannot get certificates before that.
4. `sudo bash /srv/mars/repo/deploy/vps/bootstrap.sh` (idempotent; this time it also installs
   the systemd units from the clone).
5. `/srv/mars/repo/deploy/vps/update.sh` (first run: builds the image, creates the empty
   database with both roles, applies migrations, starts everything; the first backup is of the
   empty schema).
   `cd /srv/mars && docker compose ps` shows three healthy containers (`compose.yml` and `.env`
   are picked up there).
6. Load the data: "Migration from the laptop" below (or let the sync fill the database from the
   feeds; Spirit and Opportunity come only from the one-time PDS import, which is in the dump).
7. Enable the timers:
   `sudo systemctl enable --now mars-backup.timer mars-verify-backup.timer mars-hostcheck.timer`
   and check `systemctl list-timers 'mars-*'`.
8. Run the checks in "Checks after a rollout".

**Pin images** (once, after the first successful start; third-party tags can be re-pushed).
On the server, read the digests of what runs now:
`docker buildx imagetools inspect caddy:2.10-alpine | head -n 3` (the line `Digest: sha256:...`)
and the same for `postgres:16.16-alpine`. Put them into `/srv/mars/.env`:
`CADDY_IMAGE=caddy:2.10-alpine@sha256:<digest>` and
`POSTGRES_IMAGE=postgres:16.16-alpine@sha256:<digest>`, then `update.sh --skip-pull`. Update the
digests deliberately (read the release notes), not by pulling a moving tag. Until then both
images are pinned by tag only. Check the Caddyfile once on the server before the first start:
`docker run --rm -v /srv/mars/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2.10-alpine caddy validate --config /etc/caddy/Caddyfile`.

### 2. Update and rollback

```
/srv/mars/repo/deploy/vps/update.sh            # git pull --ff-only (branch master), build, backup, migrate, restart
/srv/mars/repo/deploy/vps/update.sh --skip-pull
```

Each step must succeed before the next; on failure the script names the step, sends a Telegram
message and rolls nothing back. The old app keeps serving until step 6 (migrations run as the
owner role in a one-off container with the new image, then `db-roles.sql` is applied). Old images are kept: the newest 3.

Rollback of the app (only when the new migrations are backward compatible, otherwise restore
the pre-update backup, "Backups and restore"):

```
cd /srv/mars
docker image ls mars-rover-api                        # pick the previous tag
sed -i 's/^APP_TAG=.*/APP_TAG=<previous-tag>/' .env
docker compose up -d app
```

Changing the Caddyfile alone: edit it in the repository, run `update.sh --skip-pull` (copies it
and reloads Caddy after `caddy validate`), or by hand
`docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`.

### 2a. Auto deploy (GitHub Actions)

Spec: `docs/proposals/ci-cd-auto-deploy.md`. **The pipeline is OFF until the owner has done the
checklist below, and it is switched on by two repository variables as the LAST step:**
`AUTOMERGE_ENABLED=true` (for `automerge.yml`) and `DEPLOY_ENABLED=true` (for `deploy.yml`).
Without them both workflows skip cleanly (green, with a notice): merging this change to `master`
does not start anything. Never turn it on first and protect later.

Flow:

1. A PR from `stage-*`, `fix-*` or `process/*` (same repository). CI (`Lint, migrations, tests`,
   `Frontend`, `Docker build`) and `migration-guard` run.
2. `migration-guard` runs on `pull_request_target`: its workflow file and the guard script come
   from the **default branch**, never from the PR, and it executes no PR code (default branch
   checked out, PR head fetched as git objects only). It fails if the PR does not target the
   default branch. It goes red, with the label `needs-owner` and one comment per head commit, when
   the PR touches a protected path (`.github/**`, `deploy/**`, `Dockerfile*`, `.dockerignore`,
   `alembic.ini`, `pyproject.toml`, `uv.lock`, everything under `app/db/`, anything whose name
   starts with `app/__init__`, `app/core/__init__` or `app/core/config` (file with any suffix, or a
   directory: a package directory or a compiled module shadows the `.py` file), root-level `*.py`,
   any `.so`, `.pyd`, `.pyc`, `.pth`, `.dll` or `.dylib` file anywhere, `migrations/**` other
   than `versions/*.py`, `docs/API.md`, `docs/LEGACY-API.md`) or adds a migration that is not
   **provably additive** (a whitelist, policy in the docstring of
   `.github/scripts/migration_guard.py`: parse-only, never executes, fails closed; the label is
   removed again by a later push that no longer has a reason). Raw SQL in `op.execute` is allowed
   only as ONE statement of these shapes: `CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS]`,
   a single `ALTER TABLE ... ADD COLUMN ...`, or `COMMENT ON TABLE|COLUMN|INDEX ... IS '...'`; raw
   `INSERT`, `CREATE TABLE` and `CREATE SEQUENCE` need the owner (tables go through
   `op.create_table`).
   CODEOWNERS (`.github/CODEOWNERS`) asks the owner to review the same paths, **and every
   migration PR** (`/migrations/**`): decision of 2026-11-30, the guard is the second line. Do not
   expect additive migrations to auto-merge: they wait for the owner's code-owner review.
3. `automerge.yml` (default-branch workflow, triggered by `workflow_run` of CI / `migration-guard`
   and by `pull_request_target` label and ready events) merges (squash) when the PR is open, not a
   draft, same repository, no `needs-owner`, and for each required check name the **most recent**
   check run (by `completed_at`, tie by id) among those with the right provenance is a success on
   the current head commit. Provenance: a GitHub Actions check run whose workflow run is the
   expected file and event, lists this PR, and for `migration-guard` is the **default branch's**
   copy of the workflow (`head_branch` / `@refs/heads/<default>`, PR base = default branch; the
   `@ref` is not stripped), so a PR opened against an attacker's own base branch with a modified
   workflow cannot satisfy it; for CI the run is for this head sha. Runs without that provenance
   are ignored; older failures that a newer right-provenance success has replaced do not block
   (otherwise a PR the guard once flagged could never merge after the owner approves). The base is still the default branch right
   before the merge, and GitHub accepts the merge (ruleset). Then it starts `deploy.yml` with
   `workflow_dispatch` (a merge made with `GITHUB_TOKEN` creates no `push` runs;
   `workflow_dispatch` is the documented exception). If the dispatch fails four times the job goes
   red and says so: start it by hand (Actions -> Deploy -> Run workflow, branch `master`, empty
   sha). It does not use GitHub's "Allow auto-merge". After the owner approves a PR that was not
   flagged, nothing starts the workflow by itself: "Re-run all jobs" of the `migration-guard` run.
4. `deploy.yml` (also on `push` to `master`, for a PR merged by hand): job `deploy` in the
   environment `production` (the only job with the SSH key): SSH to the VPS -> forced command
   `deploy-entry.sh`, which accepts only `deploy <40-hex sha>`, takes the deploy lock and starts the
   worker detached. Then job `verify` (no secrets) runs `smoke.py` against `PUBLIC_URL` (httpx
   pinned, `--exclude-newer`), and job `notify` (environment `notifications`, the only one with the
   Telegram secrets) sends the message.
5. The server deploys **only the current tip of `origin/master`**. A requested older commit that
   is in master deploys the tip; a commit already contained in the running version, or the tip that
   is running and healthy, answers `RESULT OK already deployed` and does nothing (so repeated
   runs by anyone with Actions write cannot restart the app in a loop). A tip that failed and was
   rolled back is refused (`RESULT FAILED ... failed before`) until a new commit arrives; to retry
   the same commit: as `deploy` `rm /srv/mars/deploy-logs/failed-sha`, then re-run Deploy. The marker
   is written only for failures at steps 5-9 (migrations, app start, health, smoke); a failure at
   steps 0-4 (fetch, clone, build, compose files, backup: nothing changed) is treated as transient
   and a plain re-run of Deploy retries. The Telegram message and the `RESULT` line say which case
   it is and how to retry. The update step is limited to 20 minutes and the smoke container to
   3 minutes (`timeout`, then KILL; the smoke container also has `--pids-limit 256`), so a hung
   image cannot hold the deploy lock for ever.
6. The worker (full output to `/srv/mars/deploy-logs/deploy-<time>-<sha>.log`, mode 0600, the 20
   newest kept) fast-forwards the clone, runs `update.sh --skip-pull` (build, backup, migrations,
   restart), waits for `/health` on `127.0.0.1:8000`, then runs `smoke.py` in a container that
   joins the compose network and talks to the `app` service (`--public-url` from `PUBLIC_BASE_URL`;
   no `--network host`: a host-network container of the tested image could reach Caddy's admin API
   on `localhost:2019`). Coverage lost compared with the old host-network run: the checks through
   Caddy (HTTPS, scheme of redirects, headers); the public smoke of the `verify` job does them
   right after. The public Actions log gets only step names and the result line (`RESULT OK ...`,
   `RESULT FAILED ...`, `RESULT ROLLED BACK ...`): no health bodies, paths or error text.
7. One deploy at a time (`concurrency: deploy-prod`, a running one is not cancelled; on the server
   `/srv/mars/.deploy.lock`).

**What a failure does** (the database is never restored automatically; migrations in a PR must be
backward compatible: add first, drop in a later PR; the one thing the rollback does to the database
service is to start its container again with the restored compose file):

| Failed at | Automatic action | Operator |
|---|---|---|
| clone, build, compose files, database/backup (steps 0-4) | clone and `/srv/mars/{compose.yml,Caddyfile,db-roles.sql}` put back to the previous commit; from step 3 on the `db` container is brought up again with the restored compose file; the running app was never touched | read the log, fix, push again |
| migrations (step 5) | clone and files put back and `db` brought up; **no** action on the database or the app (the old app still runs; transactional DDL usually leaves the schema unchanged, `CREATE INDEX CONCURRENTLY` can leave an INVALID index); Telegram alert, result `FAILED ... NO automatic database action` | read the log; fix forward with a new commit, or restore the `preupdate-*` backup (section 3) - only with the owner's decision |
| app restart, `/health`, `smoke.py` (steps 6-9) | previous `APP_TAG`, clone and compose files back, `db` up, `up -d app caddy`, Caddy reload, health wait (`ROLLED BACK ..., health OK` or `HEALTH STILL FAILING`); Telegram; job red | read the log; revert the bad commit through a PR; migrations stay applied |

The rollback accepts a previous tag only if it matches `^[0-9a-f]{12}$` (what `update.sh` writes:
`git rev-parse --short=12`). Residual risk: git may abbreviate longer than 12 characters on a
collision; such a tag would not match and the rollback would stop and alert instead of guessing.
The tag format is deliberately unchanged.

**`RESULT UNKNOWN`** (the job waited 25 minutes and left): the update is still running on the
server by itself. As `deploy`: `ls -t /srv/mars/deploy-logs/ | head`, `tail -f` the newest
`deploy-*.log`, `pgrep -af deploy-entry`; the last `RESULT` line of the matching `status-*` file is
the verdict. Do not start a second update: it exits 1 while the lock is held.

**Survives a dropped SSH session.** The worker runs under `setsid` (own session, no terminal,
SIGHUP and SIGPIPE ignored, stdin closed), not as a child of the SSH session, and holds the lock
through the inherited fd 9; git runs with `gc.auto=0` and without fd 9, so a background gc cannot
hold the lock. A cancelled job or a timeout only stops the waiting side. Needs `setsid` and
`flock` (util-linux, in Ubuntu/Debian), no sudo rule, and the server check in the checklist
(`KillUserProcesses`).

**Lock.** `mars_deploy_lock` (`deploy/vps/lib.sh`) holds `/srv/mars/.deploy.lock` on fd 9.
`update.sh` takes it; `deploy-entry.sh` takes it first with inline code and its worker passes it
on (fd 9 plus the exported `MARS_DEPLOY_LOCK_HELD=1`; the nested call re-locks the inherited fd),
so `update.sh` inside the worker does not deadlock. A manual `update.sh` or `/release` during a
deploy exits 1 at once. The lock file must belong to `deploy`: if root created it (`sudo
update.sh`), opening fails with a message; `sudo chown deploy /srv/mars/.deploy.lock`.

#### What the owner must enable first (nothing here is done by an agent)

Every item is **owner-only** (repository settings, secrets, the server). **Do not turn the
pipeline on (the two variables, the last item) before items 1-9 and the additional checks (i)-(vi) below are done.**

1. **Open agent PRs:** close them or mark them as drafts before merging the first PR, so no stale
   branch is picked up the moment the workflows exist on `master`.
2. **Merge this change (the first PR) yourself, by hand.** GitHub reads CODEOWNERS and the
   workflow files from the base branch: the PR that introduces them is judged by the old rules
   (no guard, no CODEOWNERS yet). Make sure `.github/CODEOWNERS` is in that commit (it is a new
   file).
3. **Create the label `needs-owner`** beforehand (Issues -> Labels; red). The guard also creates it
   if missing, but a PR that is flagged before it exists is labelled late.
4. **Ruleset for `master`** (Settings -> Rules -> Rulesets, a *ruleset*: classic branch protection
   cannot express "0 approvals, but a code owner must review"):
   - require a pull request; required approvals 0; **Require review from Code Owners**; dismiss
     stale approvals when new commits are pushed; **Require approval of the most recent
     reviewable push**;
   - require status checks, **strict (branch up to date)**, exactly: `Lint, migrations, tests`,
     `Frontend`, `Docker build`, `migration-guard` (a check only shows up in the picker after it
     has run in the last 7 days: open a harmless PR first so all four have run);
   - block force pushes, block deletion; bypass list: see "Owner-authored PRs" below.
5. **The agents' credential** (the real control over what an agent can do): a separate GitHub
   account that has **no SSH keys and no OAuth / Git Credential Manager login** (an SSH key or an
   OAuth token carries the account's full push rights, workflow files included) and works only
   over HTTPS with a fine-grained token scoped to this repository, with only *Contents: write* and *Pull requests: write* on this
   repository and **without** Workflows, Actions write, Administration, Secrets, Variables,
   Environments; not a code owner, not an admin. Note: "Workflow permissions: read-only by default"
   does **not** restrict a workflow in a same-repository branch that declares its own
   `permissions:`; without the *Workflows* permission the agent cannot push changes to
   `.github/workflows/`, which is what matters. Agents must never use the owner's account (item
   below, "Owner-authored PRs"). Check: the agent account's Settings -> SSH and GPG keys is
   empty, Settings -> Applications has no authorised OAuth apps (revoke them), and the token's
   permission list shows no Workflows, Actions, Administration, Secrets, Variables or Environments.
6. **Environments** (Settings -> Environments), **before the first Deploy run and before any
   secret is put in**: create `production` and `notifications`; in both, Deployment branches ->
   "Selected branches": `master` only. Then put the secrets **into the environments** (and delete
   repository-level copies): in `production`: `DEPLOY_SSH_KEY`, `DEPLOY_HOST`, `KNOWN_HOSTS`;
   in `notifications`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. Variables (repository):
   `PUBLIC_URL`, `DEPLOY_PAUSED`. Optional "Required reviewers: you" on `production` as a last gate.
7. **Settings -> Actions -> General:** "Allow GitHub Actions to create and approve pull requests"
   off; "Require approval for first-time contributors" (or all outside collaborators); workflow
   permissions read-only by default (hygiene; see item 5 for why it is not the control).
   **"Allow auto-merge" stays OFF** (`automerge.yml` does not use it).
8. **On the VPS:** the deploy key and `authorized_keys` line (below), host key fingerprint compared
   with the provider console before filling `KNOWN_HOSTS`; sshd has no `AcceptEnv` beyond
   `LC_*`/`LANG` and `PermitUserEnvironment no` (`sshd -T | grep -iE 'acceptenv|permituserenvironment'`);
   **logind must not kill the user's processes at logout** (own check:
   `grep -i KillUserProcesses /etc/systemd/logind.conf /etc/systemd/logind.conf.d/*` must say `no`,
   the Ubuntu/Debian default; if `yes`, set `no` or run `loginctl enable-linger deploy` once as
   root). Optionally install the entry script root-owned (below).
9. **Before this step do the checks (i), (ii), (iii) and (vii) below** (no owner credentials in
   the agents' environment, no repository-level secrets, bypass list only "Repository admin, for
   pull requests only", CODEOWNERS valid): the test already switches automerge on.
   **Test with the switches in this order:** set `AUTOMERGE_ENABLED=true` first (with
   `DEPLOY_ENABLED` unset): a harmless README PR from the agent account must merge by itself (the
   deploy job shows "switched off"); a PR that edits `deploy/README.md` or a migration must stay
   red with the label until you approve it and remove the label; a PR whose `needs-owner` label
   you remove without approving must be re-labelled and stay red. Then set `DEPLOY_ENABLED=true`
   and repeat the harmless PR end to end.
10. **LAST: the two variables** `AUTOMERGE_ENABLED=true` and `DEPLOY_ENABLED=true` (if not already
    set by the tests). To stop everything: set either to `false`/delete it; `DEPLOY_PAUSED=true`
    keeps merging but pauses deploys.

Additional checks, all owner-only; (i)-(iii) and (vii) before step 9, the rest before step 10:

- **(i) No credentials of the owner's GitHub account in the agents' environment.** The guard counts a
  PR whose author is the repository owner as approved, so an agent that can act as the owner can
  push a protected change through. On the machine and the OS user the agents run as, check: `gh auth
  status` (must show only the agent account or nothing), the Git Credential Manager / credential
  helper store (`git credential-manager github list`, Windows Credential Manager entries for
  `github.com`), SSH keys in `~/.ssh` that are registered on the owner's account (Settings -> SSH
  keys lists them), a `GH_TOKEN` / `GITHUB_TOKEN` in the environment or in tool settings, and GitHub
  apps or OAuth tokens that act as the user (Settings -> Applications). If any exists, remove it or
  the owner-authored rule is not safe.
- **(ii) No repository-level secrets at all.** Secrets live only in the environments `production`
  and `notifications` (item 6). A `pull_request_target` run started from a PR against a foreign base
  branch would receive repository-level secrets. Settings -> Secrets and variables -> Actions ->
  Repository secrets must be empty.
- **(iii) The ruleset bypass list** contains only "Repository admin, for pull requests only": no
  GitHub Actions, no deploy keys, no apps. The owner account has 2FA and no narrow personal tokens
  (fine-grained or classic) with Contents or Pull requests write; revoke old ones.
- **(vii) CODEOWNERS is valid.** Open `.github/CODEOWNERS` on GitHub (default branch): it must show
  no errors (an invalid line is silently ignored, and the code-owner review then protects
  nothing), and `@Berezozol` must have write access to the repository (a code owner without
  write access is ignored too).
- **(iv) On the test PR** (step 9) open the PR's checks and confirm that the `migration-guard` check is
  on the PR **head sha** (`gh api repos/OWNER/REPO/commits/<head sha>/check-runs --jq
  '.check_runs[].name'`) and that its workflow run lists the PR (`gh api
  'repos/OWNER/REPO/actions/runs?check_suite_id=<id>' --jq '.workflow_runs[0] | {path, event,
  head_branch, pull_requests: [.pull_requests[].number]}'`: `pull_requests` not empty, `event`
  `pull_request_target`, `head_branch` the default branch). If any of that is different the
  automerge never accepts the check and nothing merges: it fails safe, and the workflow's provenance
  filter must be adjusted by the owner after looking at the real output.
- **(v) If the repository ever becomes private**, the guard's `git fetch origin refs/pull/N/head`
  needs a token for the checkout (`persist-credentials: false` is set today; give the fetch an
  explicit read-only token for that step only) and the Actions settings above must be re-checked.
- **(vi) Deferred tasks, put them into `docs/PLAN.md`:** a non-superuser migration role with an
  `env.py` that does not import `app/` (removes the whole "code env.py imports" class of risks
  from the guard); Caddy's admin API on a unix socket instead of `localhost:2019`; image tags that
  are full 40-character shas (the 12-character `APP_TAG` can collide).
- **Strict required checks, no auto-update:** with "branch up to date" required, every other open PR
  waits (checks pending, merge refused) until its branch is updated against the new `master`. The
  pipeline does not update branches by itself: update them by hand or let the agents rebase.

**Owner-authored PRs (decision of 2026-11-30).** Agents always work under the separate account of
item 5. The guard's approval check treats a PR whose **author** (the PR's `user.login` read from
the API, compared with the repository owner; commit authorship is not used) is the repository
owner as approved. This is safe **only because agents never use the owner's account**: anything
pushed or opened with the owner's credentials passes the guard's owner check (the ruleset's
code-owner review still applies). GitHub's own code-owner review cannot be given by the author of
the PR, so the owner's PRs on protected paths need one of two settings, and the owner chooses
which one to pay for:
- *ruleset bypass for the owner* (Repository admin role, "bypass mode: for pull requests only"):
  the owner merges their own PR with the "bypass rules" option; direct pushes stay blocked. Cost:
  that merge can also skip the required checks, so look at them first. This is the setting that
  makes decision 2 work.
- *no bypass*: the owner's PRs on protected paths cannot merge; the owner hands such changes to
  the agent account (and approves them there), or changes the ruleset temporarily and puts it back
  (document it in the PR).

**Owner flow for a flagged PR** (label `needs-owner`, `migration-guard` red): read the comment,
review the diff, **approve first** (Files changed -> Review -> Approve, as a code owner), **then
remove the label** `needs-owner`: the removal runs `migration-guard` again, which goes green when
your approval is on the current head commit (a later push invalidates it); then `automerge` merges
and deploys. In the other order (label removed first) the guard sees no approval, puts the label
back and stays red: approve, then remove the label again.
Do not use the label as a manual hold (the guard removes it when a push no longer has a reason):
use a draft PR.

**Decisions taken (2026-11-30).** (1) Every migration PR needs the owner's review through
CODEOWNERS. (2) Owner-authored PRs: above. (3) CODEOWNERS and the guard also cover everything under `app/db/`,
the prefixes `app/__init*`, `app/core/__init*`, `app/core/config*` (files of any suffix and
directories: a package directory or a compiled `.so` module is preferred by Python over the `.py`
file), `pyproject.toml`, `uv.lock`, and compiled or auto-loaded files anywhere (`*.so`, `*.pyd`,
`*.pyc`, `*.pth`, `*.dll`, `*.dylib`): `migrations/env.py` imports `app.core.config`,
`app.db.models` and `app.db.base` (and Python runs the `__init__` files on the way), and `alembic`
starts from the
repository root, where a new top-level module could shadow a library (root-level `*.py` is
covered). Migrations still run as the Postgres superuser `mars`: a non-superuser migration role
(server change) and an `env.py` that does not import `app/` are a separate later task; until
then anything those modules would import from the rest of `app/` would be unguarded (today they
import nothing else from `app/`). (4) Moving Caddy's admin API from `localhost:2019` to a unix
socket (Caddyfile and `update.sh` reload) is a separate later change.

**Deploy key.** On your computer: `ssh-keygen -t ed25519 -N "" -C mars-deploy -f mars-deploy`;
paste `mars-deploy` into the secret `DEPLOY_SSH_KEY`, then delete both files after the public
one is installed. On the VPS, in `/home/deploy/.ssh/authorized_keys` (one line):

```
command="/usr/local/sbin/mars-deploy-entry",restrict ssh-ed25519 AAAA... mars-deploy
```

(Until the entry script is installed outside the clone, use
`command="/srv/mars/repo/deploy/vps/deploy-entry.sh",restrict`.)

`restrict` turns off forwarding, a TTY and agent use; the forced command ignores whatever the
client asks for and accepts only `deploy <40-hex sha>`. Check: `ssh -i mars-deploy deploy@HOST id`
must print `deploy-entry: refused ...`, and `ssh -i mars-deploy deploy@HOST bash` must not
give a shell.

**Entry script outside the clone (recommended; do it once as root, deliberately).**

```
sudo install -o root -g root -m 0755 /srv/mars/repo/deploy/vps/deploy-entry.sh /usr/local/sbin/mars-deploy-entry
# authorized_keys: command="/usr/local/sbin/mars-deploy-entry",restrict ssh-ed25519 ...
```

It finds `lib.sh` and `update.sh` in the clone. To update it after a reviewed change of
`deploy-entry.sh`: read the diff, then run the same `install` command again. What this protects,
honestly: the **front gate** is code in that one root-owned file and nothing from the clone runs
before it has finished: the accepted command (`deploy <sha>`), the `is-ancestor` and tip checks,
the already-deployed and failed-tip logic, the lock, the detached start (the foreground does not
source `lib.sh`, and uses `git` and `flock` from the system `PATH`, not functions from the clone).
What it does **not** protect: the worker then runs `lib.sh`, `update.sh` and `smoke.py` from the
merged commit as `deploy`, and `deploy` has docker access (root-equivalent). A malicious commit
that gets merged still runs on the server. The real protection against that is the ruleset,
CODEOWNERS, the guard and the agents' credential above.

The root-owned install protects against **"the next commit changes the gate"** (a merged commit
cannot rewrite the front gate that decides the next deploy). It does **not** protect against an
already compromised `deploy` account: code that has run once as `deploy` can plant a git hook or a
`core.*` / `include` setting in the clone's `.git`, an alias or `~/.bashrc` / `~/.profile` entry,
or a file the worker sources later, and the root-owned file still calls `git` and `bash` as
`deploy`. Treat a deploy that ran something unreviewed as a server compromise (rebuild the clone,
check `~/.bashrc`, `~/.ssh`, cron, rotate the secrets), not as something the install undoes.

**Pause.** Repository -> Settings -> Variables -> `DEPLOY_PAUSED=true`: PRs still merge, the
deploy job skips with a notice. Resume: set it to `false` and re-run the last `Deploy` run from
the Actions tab (or run `update.sh` by hand).

**Manual rollback.** As in "Update and rollback" above: set `APP_TAG` to the previous tag in
`/srv/mars/.env` and `docker compose up -d app`. To keep it from being redeployed: set
`DEPLOY_PAUSED=true` first, then revert the bad commit through a PR.

**GitHub is down.** Use `/release` (or run `update.sh` as above on the server): the deploy key is
not needed, nothing else depends on Actions. `deploy-entry.sh` can also be tried by hand on the
server: `SSH_ORIGINAL_COMMAND="deploy <sha>" /srv/mars/repo/deploy/vps/deploy-entry.sh`.

**Logs of a deploy.** `ls -t /srv/mars/deploy-logs/` (as `deploy`): `deploy-<time>-<sha>.log` is
the complete output, `status-*` the public lines, `entry.log` errors of the validation part,
`failed-sha` the tip that was rolled back.

**Migration guard by hand.** `python3 -I .github/scripts/migration_guard.py --base <sha> --head <sha>`
(exit 0 clean, 1 reasons printed, 2 error: the check must fail on 2). File mode:
`--status-file list.txt --root DIR`, list lines like `A migrations/versions/x.py`; the other
migrations in `DIR/migrations/versions` are the base chain. The policy is a whitelist, so false
positives are expected and accepted: of the 21 existing migrations 7 pass (the others use
helpers, seed data, raw `INSERT`, `UPDATE`, `ondelete="CASCADE"`, a column named `role`, `SET
LOCAL`, several actions in one `ALTER TABLE`, `op.alter_column`). A flagged migration costs the owner a look; a
missed `DROP` would cost data. Cases to check:
1. new migration with `op.add_column` / `op.create_index` / `op.create_table` / one
   `ALTER TABLE ... ADD COLUMN`, extending the single head -> exit 0;
2. anything else in `upgrade()` (a helper, `drop_*`, `alter_column`, `get_bind`, `batch_alter_table`,
   a non-literal SQL argument, `op.execute` with anything but ONE `CREATE [UNIQUE] INDEX`,
   `ALTER TABLE ... ADD COLUMN` (one action) or `COMMENT ON`, so no raw `INSERT`, `CREATE TABLE`,
   `CREATE SEQUENCE`; SQL with `SET`, `DO`, `COPY`, `GRANT`, `pg_*`, `lo_*`, `INHERITS`,
   `PARTITION`, `ROW LEVEL`, `AS`, `current_user` ..., a backslash, an `E'..'` string, `||`, an
   unbalanced quote, or a call of a function outside the small allow-list in `CALL_OK`;
   `postgresql_inherits` / `_partition_by` / `_not_valid`, `prefixes`, `listeners`, `info`,
   `sa.Computed`, a callable `default=`, a `depends_on` other than `None`) -> exit 1;
3. a `# coding:` cookie other than utf-8, a file over 200 KB, a repeated revision, a
   `down_revision` that is not the base head -> exit 1;
4. line `M migrations/versions/existing.py`, `D` or `T` -> exit 1;
5. `M docs/API.md`, `docs/LEGACY-API.md`, `pyproject.toml`, `uv.lock`, any path under `.github/`,
   `deploy/`, `app/db/`, `Dockerfile*`, `app/core/config/__init__.py`, `app/core/config.abi3.so`,
   `app/__init__.abi3.so`, `app/core/__init__.cpython-313-x86_64-linux-gnu.so`, any `*.so`,
   `*.pyd`, `*.pyc`, `*.pth`, `*.dll`, `*.dylib` -> exit 1; `M docs/ARCHITECTURE.md` -> exit 0.
6. a migration whose file does not parse or is nested thousands of levels deep -> exit 1 (a
   reason, not a crash).

### 3. Backups and restore

`mars-backup.timer` runs `backup.sh` weekly, Sunday 02:30 UTC (`Persistent=true`: a run missed
while the server was off starts after boot), and `update.sh` runs it before every migration as
`BACKUP_KIND=pre-update`: `pg_dump -Fc` streams from the db container straight to
`/srv/mars/backups/mars-<stamp>.dump.partial`, `pg_restore --list` must read it, then it is
renamed. Rotation is separate per kind: the 4 newest weekly `mars-<stamp>.dump` (about a month)
and the 3 newest `preupdate-<stamp>.dump`, so frequent releases never push out the weekly
copies (data imports use `BACKUP_KIND=pre-import`, 2 newest `preimport-<stamp>.dump`); `pre-restore-*` dumps are not rotated (delete by hand). Weekly means up to a week of
data between copies: the sync can refill recent photos from the feeds, but take an extra
`backup.sh` before risky work; log `backups/backup.log`; on failure a Telegram message
and a failed unit (`systemctl status mars-backup.service`). The backups are on the same disk as
the database: they protect against mistakes and bad migrations, not against losing the server.

**Off-server copy: the owner's computer pulls it** (decision: the computer fetches, the server
never connects out). `backup.sh` writes `mars-<stamp>.dump.sha256` next to each dump, only after
`pg_restore --list` read the archive. `deploy/vps/pull-backup.ps1` (Windows PowerShell 5.1, the
system OpenSSH client with your key in the Windows ssh-agent) downloads the newest dump that is
not yet local to `%USERPROFILE%\mars-backups`, compares size and SHA-256, keeps the newest 12 (about three months),
logs to `pull-backup.log` there and touches `.last-pulled` on the server; `host-check.sh` warns
in Telegram when that mark is older than 9 days (only once the first pull has happened).
Set it up once, in PowerShell on the Windows computer:

```
# 1. The ssh-agent holds the key, and the host key is known (accept the fingerprint after
#    comparing it with the one in the provider's console):
Get-Service ssh-agent | Set-Service -StartupType Automatic; Start-Service ssh-agent
ssh-add $env:USERPROFILE\.ssh\<your-private-key>
ssh deploy@<VPS_IP> exit
# 2. Copy the script (from the repository checkout) and try it by hand:
New-Item -ItemType Directory -Force $env:USERPROFILE\mars-backups | Out-Null
Copy-Item <repo>\deploy\vps\pull-backup.ps1 $env:USERPROFILE\mars-backups\
& $env:USERPROFILE\mars-backups\pull-backup.ps1 -HostName <VPS_IP>
# 3. Scheduled task: weekly on Sunday 09:00 local time and at every logon; a missed run starts
#    when the computer wakes up or the user signs in (StartWhenAvailable), only with a
#    network. -Force replaces an existing MarsPullBackup task:
$a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$env:USERPROFILE\mars-backups\pull-backup.ps1`" -HostName <VPS_IP>"
$t = @((New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 9:00), (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME))
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName MarsPullBackup -Action $a -Trigger $t -Settings $set -Force
```

Check: `Get-Content $env:USERPROFILE\mars-backups\pull-backup.log -Tail 5` and the task's
"Last Run Result" (0x0). The task runs as you, only while you are signed in (no stored
password); the key never leaves the computer. A dump is a full copy of the data: keep that
folder on an encrypted disk (BitLocker). Optionally `BACKUP_REMOTE` (rclone upload to a bucket)
adds a second off-server copy: set it in `.env` after `sudo apt-get install rclone` and
`rclone config` as `deploy`; without it that step is skipped and the log says so.

**Restore** (replaces the whole `mars` database; needs an explicit decision):

```
/srv/mars/repo/deploy/vps/restore.sh mars-<stamp>.dump
```

It asks you to type `restore`, checks the dump with `pg_restore --list`, stops the app, makes a
safety dump of the current state (`pre-restore-*.dump`, ignored by the rotation; delete it
later), drops and creates the database, runs `pg_restore --jobs 4`, `alembic upgrade head`
(owner role), re-applies `db-roles.sql`, starts the app and waits for `/health`. If a step
fails after the database was dropped it says so, sends a Telegram message and names the
safety dump. Options: `--yes`, `--no-safety-dump`, `--jobs N`. A dump
from another machine goes to `/srv/mars/backups/` first (the db container sees that directory
read-only).

**Restore test.** `mars-verify-backup.timer` (Sunday 03:30 UTC) runs `verify-backup.sh`: it
restores the newest dump into a scratch database `mars_verify` in the running db container,
compares row counts of `photos`, `rovers`, `cameras`, `sync_runs` with the live database, drops
the scratch database; a failure sends a Telegram message. Run it by hand any time:
`/srv/mars/repo/deploy/vps/verify-backup.sh`. It needs free disk space of about twice the
database size (checked first).

### 4. Admin API through an SSH tunnel

```
ssh -L 8000:127.0.0.1:8000 deploy@<VPS_IP>
```

While the tunnel is open, on your own machine `http://127.0.0.1:8000/api/v2/admin/...` with the
header `X-Admin-Token` reaches the app directly (port 8000 busy locally: use
`-L 18000:127.0.0.1:8000`). On the public hosts the same path answers `404`.

### 5. Monitoring on the VPS

- `mars-hostcheck.timer` runs `host-check.sh` every 5 minutes: disk >= 85%, available memory
  < 10%, containers `db`/`app`/`caddy` running and healthy, `/health` on `127.0.0.1:8000`,
  `https://api.solindex.net/health` through Caddy with certificate validation (resolved to
  localhost, `HEAD` only), newest weekly backup older than 8 days. A Telegram message when the set of
  problems changes, a reminder every 6 h, "OK again" when it clears. Uses `TELEGRAM_BOT_TOKEN`
  and `TELEGRAM_CHAT_ID` from `.env` (the same bot as the application alerts).
- The external monitor (UptimeRobot, "Monitoring" below) watches what the server cannot report
  about itself: monitors for `https://api.solindex.net/health` (5 min) and
  `https://api.solindex.net/health/sync` (60 min).
- Application alerts (failed sync, stale data): "Monitoring" below; the alert test works the
  same, with the admin request sent through the tunnel.
- Test the host alert on purpose: `DISK_WARN_PCT=1 /srv/mars/repo/deploy/vps/host-check.sh`
  (a message about the disk), or `HOSTCHECK_TEST=1 ...host-check.sh` (a fake problem; the next
  normal run sends "OK again"). A real breakage: `docker compose stop app`, wait up to 5 min
  for the message, `docker compose up -d app`.
- Logs: `docker compose logs --tail 200 app|db|caddy` (Caddy: JSON, one line per request).

### 6. Checks after a rollout

Run once after the first install (the "rehearsal") and after any Caddyfile or compose change.
From a machine outside the server, repeated for IPv4 and IPv6 (`curl -4`, `curl -6`) where the
machine has both.

| Check | Command | Expected |
|---|---|---|
| Real client IP | `curl -4 -s https://api.solindex.net/health`, then on the server `docker compose logs --tail 5 app` | the access log shows your public address (not `172.28.0.1`, not `127.0.0.1`); same for `curl -6` and for the Caddy log field `request.remote_ip`. If it shows the gateway, the peer is not trusted: see "Decisions", `FORWARDED_ALLOW_IPS` |
| Forged `X-Forwarded-For` | `curl -s -H 'X-Forwarded-For: 6.6.6.6' https://api.solindex.net/health`, then the logs | still your address, never `6.6.6.6` |
| Rate limit | `for i in $(seq 1 70); do curl -s -o /dev/null -w '%{http_code}\n' https://api.solindex.net/api/v2/rovers; done \| sort \| uniq -c` | about 60 x `200`, then `429` (with `Retry-After`). Then check from a second address (mobile network) that it is NOT limited: a limit shared by all clients means the proxy address is counted |
| HSTS and headers | `curl -sI https://api.solindex.net/health` and `curl -sI https://solindex.net/` | `strict-transport-security: max-age=31536000`, `x-content-type-options: nosniff`, `referrer-policy`, `content-security-policy: frame-ancestors 'none'`; no `Server`, no `Via` |
| One compression layer | `curl -sI -H 'Accept-Encoding: gzip' https://api.solindex.net/api/v1/rovers` | a single `content-encoding: gzip` (from the app) |
| Long URL | `curl -s -o /dev/null -w '%{http_code}\n' "https://api.solindex.net/x?$(head -c 5000 /dev/zero \| tr '\0' a)"` | `414` |
| Big header / body | `curl -s -o /dev/null -w '%{http_code}\n' -H "X-Big: $(head -c 30000 /dev/zero \| tr '\0' a)" https://api.solindex.net/` and a `POST` of 100 KB | `431` and `413` |
| `www` redirect | `curl -sI 'https://www.solindex.net/foo?a=1'` | `301`, `location: https://solindex.net/foo?a=1` |
| HTTP -> HTTPS | `curl -sI http://api.solindex.net/health` | `308` to `https://...` |
| Admin closed | `curl -s -o /dev/null -w '%{http_code}\n' https://api.solindex.net/api/v2/admin/sync/runs` (also `//api/v2/ADMIN/...`) | `404`; through the tunnel with the token `200` |
| Redirect scheme | `curl -sI https://api.solindex.net/api/v1/rovers/curiosity` | `307`, `Location` starts with `https://api.solindex.net/` |
| Admin token not logged | `curl -s -o /dev/null -H 'X-Admin-Token: probe-token-1234567' https://api.solindex.net/api/v2/admin/x`, then `docker compose logs --tail 3 caddy \| grep -c probe-token` | `0` |
| API key not logged (app down) | `docker compose stop app`, `curl -s -o /dev/null 'https://api.solindex.net/api/v2/rovers/?api_key=si_probe0123456789'`, `docker compose start app` | `502`; the Caddy error log and access log show `api_key=REDACTED` |
| API key not logged (query) | `curl -s -o /dev/null 'https://api.solindex.net/api/v2/rovers/?api_key=si_probe0123456789'` (trailing slash: the app redirects, `Location` carries the query) | `Location` in the log has `api_key=REDACTED` |
| API key not logged (`www`) | `curl -sI 'https://www.solindex.net/api/v2/rovers?api_key=si_probe0123456789'` | `301`; then `docker logs caddy 2>&1 \| grep -c si_` prints `0` (run it after all three checks; also with `API_KEY=` in upper case) |
| Database role | `docker compose exec app python -c "import os;print(os.environ['DATABASE_URL'].split(':')[1])"` and `docker compose exec db psql -U mars -d mars -c '\du mars_app'` | `//mars_app`; not superuser, no create role/db; the app container has no owner password (`env \| grep -i owner` is empty) |
| Read-only containers | `docker compose logs --tail 100 app \| grep -i 'read-only'`; `docker compose ps` | no `Read-only file system` errors, all healthy. If the app needs another path, add a tmpfs/volume in `compose.yml` |
| Ports | `ss -tlnp` on the server | 8000 on `127.0.0.1` only, nothing on 5432; Docker port publishing bypasses `ufw`, so this check matters |
| Certificate | `curl -vI https://solindex.net 2>&1 \| grep -i issuer` | Let's Encrypt, valid for `solindex.net`, `api.solindex.net`, `www.solindex.net` |
| Smoke test | `uv run python deploy/smoke.py https://api.solindex.net` | all pass (`/llms.txt` contains `https://api.solindex.net`) |

The Caddyfile was exercised locally against a stub upstream (admin `404` in three spellings,
`414` at 5000 characters and `200` at 4000, `431`, `413`, forged `X-Forwarded-For` replaced,
no `Server`/`Via`, no `content-encoding`); real addresses, certificates and the peer address
seen by uvicorn can only be checked on the server.

### 7. Migration from the laptop

The new domain means no DNS cut-over: the laptop keeps answering on its Funnel URL until the
owner turns it off, while the VPS is prepared and checked. What must be carried over is the
database (it holds the one-time Spirit/Opportunity import, locations and samples); everything
else the sync fetches again.

1. VPS: install and check (steps 1-5 above and "Checks after a rollout"), with the empty
   database. `SYNC_ENABLED=true` is fine: the VPS syncs from the feeds into its own database;
   the two servers do not share anything.
2. Laptop (PowerShell, `mars-server`): `.\backup.ps1` makes `backups\mars-<stamp>.dump`
   (`pg_restore --list` already checked). Copy it to the machine you work from if it is not that
   one.
3. Upload, from that machine (Windows OpenSSH has `scp`):
   `scp mars-<stamp>.dump deploy@<VPS_IP>:/srv/mars/backups/` (the file name keeps to
   letters, digits, `.`, `_`, `-`).
4. VPS: `/srv/mars/repo/deploy/vps/restore.sh mars-<stamp>.dump` (type `restore`; a safety dump
   of the empty database is made, delete it afterwards). It also runs `alembic upgrade head`
   if the laptop schema is older, and re-applies the grants of `mars_app` (the laptop dump has
   none).
5. Compare: `curl -s https://api.solindex.net/api/v2/rovers` against the laptop's
   `total_photos`; `/health/sync` after the first sync (it fills the gap since the dump,
   `SYNC_OVERLAP_SOLS`).
6. Switch clients: v1 clients change only the host; Sol Index and links move to `solindex.net`.
   Update the UptimeRobot monitors. Keep the laptop stack for a few weeks as a fallback, but
   stop its `app` container (`docker compose stop app`) so that two schedulers do not hit NASA;
   its data then ages, so fall back by restoring a fresh VPS dump there.
7. Later: raise HSTS, remove the Funnel (`tailscale funnel reset`), archive the laptop stack.

### 7a. Loading data by hand on the VPS (RAD export, Curiosity thumbnails)

Both jobs change the database, so take a fresh backup first (`update.sh` makes one; otherwise
run `backup.sh` and check the `.sha256`). Neither needs a code deploy or a migration, but the
running image must already contain the command (`rad`, `thumbnails` in `python -m app.cli`).

**Windows: use the Windows OpenSSH client.** The key lives in the Windows ssh-agent, so call
`C:\Windows\System32\OpenSSH\ssh.exe` and `scp.exe`. The `ssh` of Git for Windows does not see
the agent and fails with `Permission denied (publickey)`. The host key must be accepted once by
hand (compare the fingerprint with the provider's console). Do not put the server address into
files; pass it on the command line.

**RAD export.** On the development machine: `uv run python -m app.cli rad export` writes
`data/export/rad-<date>.jsonl.gz`. Then:

```
scp data\export\rad-<date>.jsonl.gz deploy@<host>:/srv/mars/     # not into backups/ (rotation)
ssh deploy@<host> sha256sum /srv/mars/rad-<date>.jsonl.gz         # compare with Get-FileHash locally
ssh deploy@<host>
/srv/mars/repo/deploy/vps/rad-import.sh /srv/mars/rad-<date>.jsonl.gz
rm /srv/mars/rad-<date>.jsonl.gz
```

`rad-import.sh [--no-backup] [--force] PATH` checks that the file exists and is world-readable
(the container runs as uid 10001: `chmod 644` it otherwise), starts the db (`up -d --wait`),
prints `rad status`, takes a backup (`BACKUP_KIND=pre-import`: its own rotation, the 2 newest
`preimport-<stamp>.dump`, so pre-update rollback points are not evicted; `--no-backup` skips it),
runs `rad import` in a one-off container with the file mounted read-only (the root file system
of the `app` container is read-only), then prints `rad status` again. Repeating it is safe: an
identical file changes nothing. Exit codes: 0 done (also `--help`); 1 the app refused the file
because it has far fewer sols than the database (output says "use --force"; add `--force` only
after checking it is the right file); 2 bad arguments, invalid file, unreadable file or the lock
is taken; 4 a step failed before the app could judge the file (db did not start, backup, docker
or compose; nothing was imported). Check `GET /api/v2/rovers/curiosity/radiation`
(`source_max_sol`, `items`). Done by hand on 2026-11-24: 5351 files, 4625 sols, the server was
empty, no `--force`.

**Weather export (REMS, MEDA).** The same way, with `weather export` on the development machine
and `deploy/vps/weather-import.sh /srv/mars/weather-<date>.jsonl.gz` on the server (same options
and exit codes; it prints `weather status` before and after).

**Monthly RAD update: `mars-rad-sync.timer`.** Enable it only after the RAD import. As a guard,
`rad-sync.sh` reads `rad status` first and, when the database holds no sols, sends an alert and
exits 2 without downloading (a first full load of ~230-340 GB is deliberate only with
`rad-sync.sh --initial`, which is not what the timer does). It runs `rad-sync.sh` on the
1st of each month at 06:00 UTC (+ up to 1 h random delay, after the 05:00 reboot;
`Persistent=true`: a run missed while the server was off starts after boot): `rad sync` in a
one-off container, files are streamed through the parser and not stored on disk. The import
carries the md5 of every file and the `ETag`/`Last-Modified` of the listings, so a run only
loads new or changed sols. With nothing new: 2 conditional requests (`CHECKSUMS.TXT`,
`TIMING_ERRORS.TXT`, normally `304`, about 0 bytes; without validators about 1.2 MB for the two
listings, still no file). A new PDS release (every 4-5 months): about 130 files, about 9 GB,
about 30 minutes (2 s pause between requests). Exit code 0 is success; 1 (some files stay
unloaded) and 3 (server unavailable) send a Telegram message from the app (its `rad sync: ...`
summary line is the marker; without it the failure was in docker/compose and the script sends
the message); other codes (2 refused or lock taken, 4 status unreadable, 143 stopped by systemd:
timeout, `systemctl stop`, reboot) are sent by the script, which names the container
`mars-rad-sync`, stops it on SIGTERM so no lock stays held, and removes a stale one at the start;
the unit then shows `failed`. Rerun by hand: `sudo systemctl start mars-rad-sync.service`
(or `rad-sync.sh`); a rerun continues where it stopped. Log: `/srv/mars/backups/rad-sync.log`
(trimmed to the last 10000 lines at each start),
state: `docker compose run --rm --no-deps -T app python -m app.cli rad status`.

**Curiosity thumbnails (`photos.img_small`).** The command asks the JPL feed (about 900
requests for sols 0-5100) and runs in about 4-5 minutes per 1700 sols. Run it in chunks so one
SSH session stays short, and take the upper sol from `SELECT max(sol) FROM photos`:

```
cd /srv/mars
docker compose run --rm -T app python -m app.cli thumbnails --rover curiosity --from-sol 0    --to-sol 1700
docker compose run --rm -T app python -m app.cli thumbnails --rover curiosity --from-sol 1701 --to-sol 3400
docker compose run --rm -T app python -m app.cli thumbnails --rover curiosity --from-sol 3401 --to-sol <latest sol>
```

Each run ends with `batches=... matched=... updated=... skipped=... failed_batches=0`; a rerun
of a range is safe. Only Mastcam, MAHLI and MARDI frames have thumbnails (on 2026-11-24:
MAST_LEFT 96.7 %, MAST_RIGHT 98.2 %, MAHLI 99.5 %, MARDI 84.5 %). Check
`GET /api/v2/rovers/curiosity/photos?sol=<sol>&camera=MAST_LEFT` shows `images.small`.

### Accepted risks and TODO (owner's decisions, from the security review)

- Branch `master` is not protected: whoever can push there controls what `update.sh` builds
  and runs as root-equivalent (docker group). TODO: branch protection, signed commits.
- `deploy` has `sudo` without a password and is in the `docker` group (root-equivalent): the
  SSH key of the owner is the single point of trust. Keep it in the ssh-agent, protected.
- DNS has no wildcard (removed 2026-11-23): only the apex, `api` and `www` resolve. A future
  subdomain needs its own A/AAAA record and a Caddy site block.
- HSTS is one year (`max-age=31536000`, raised on 2026-11-22). TODO: `includeSubDomains`/`preload`
  only when all subdomains are on HTTPS.
- Caddy and the containers run with the default Docker isolation (no user namespaces, no
  seccomp tuning); the images are pinned by digest only after "Pin images" is done.

### 8. Incidents (quick reference)

| Symptom | First look | Notes |
|---|---|---|
| Telegram "container X is ..." | `docker compose ps`, `docker compose logs --tail 200 X` | restart only after the cause is read: `docker compose up -d X` |
| Disk >= 85% | `df -h /`, `docker system df`, `du -sh /srv/mars/backups`, size of volume `mars_mer_images` | the MER image cache can be deleted at any time; old images: `docker image prune -a` (keeps the running one) |
| Certificate or HTTPS fails | `docker compose logs --tail 100 caddy` | DNS must still point here and TCP 80/443 must be open in the panel and `ufw` |
| Backup is stale | `systemctl status mars-backup.service`, `journalctl -u mars-backup -n 50`, `tail backups/backup.log` | run `backup.sh` by hand after fixing the cause |
| Wrong client IPs (everyone limited together) | app access log | fix `FORWARDED_ALLOW_IPS` to the peer address seen there |
| App log: `permission denied for ...` | `docker compose logs --tail 100 app` | the restricted role lacks a grant: run `update.sh --skip-pull` (re-applies `db-roles.sql`); if it persists, the new code needs owner rights: a code or `db-roles.sql` change, not the owner password |
| Deploy job red: `RESULT FAILED` / `RESULT ROLLED BACK` | `ls -t /srv/mars/deploy-logs/`, then `less` the newest `deploy-*.log` (full output; the public job log has only step names) | step 5 `migrations`: NOT rolled back, the database may be partly migrated; read the log, fix forward or restore the `preupdate-*` backup with the owner's decision (section 2a). `another deployment or update is running`: wait, or `ls -l /srv/mars/.deploy.lock` and `pgrep -af 'deploy-entry|update.sh'` |
| Deploy `RESULT FAILED refused: a migration container is still running or left over`, or `... the migration container did not stop` (Telegram names `mars-migrate`) | `docker ps -a --filter name=^mars-migrate$` (State, Created), `docker logs --tail 100 mars-migrate`, `pgrep -af 'deploy-entry\|update.sh'` | The one-off Alembic container `mars-migrate` is alive or left over from a killed or timed-out deploy. The deploy refuses on purpose (a second `alembic upgrade` in parallel could corrupt the schema); nothing was changed and no `failed-sha` was written. Safe to remove by hand (`docker rm -f mars-migrate`) only when no deploy or update is running (`pgrep` shows nothing; the lock is free: `flock -n /srv/mars/.deploy.lock true`) and the logs show it finished, failed or hangs with no database activity (`docker compose -p mars exec db psql -U mars -d mars -c "select pid,state,query from pg_stat_activity where datname='mars' and pid<>pg_backend_pid()"`). If it still runs a migration, wait for it. Then check the schema before re-running: `docker compose -p mars run --rm --no-deps migrate alembic current` shows the revision (compare with the head of the commit); a partly applied migration (for example an INVALID index left by `CREATE INDEX CONCURRENTLY`) is handled as a failed step 5 above, with the owner's decision. Re-run Deploy only when `alembic current` is a known revision and nothing runs |

## Laptop + Tailscale Funnel

**Fallback.** This was the production setup until the move to the VPS (section above); it stays
documented and untouched in `deploy/laptop/` as the way back. The scheduled task
`MarsServerBackup` on the laptop is disabled: after the move the laptop data is stale, so
its backups are of no use (a fallback restores a fresh VPS dump there, see "Migration from the
laptop", step 6).

Owner's decision (2026-11-18): free start on a home laptop. Windows 11 Home, Docker Desktop
(WSL2), Wi-Fi. Tailscale Funnel gives the public HTTPS address
`https://mars-api.sungrazing-menkent.ts.net` and proxies it to `http://127.0.0.1:8000`.

```
Internet --HTTPS--> Tailscale Funnel (TLS, on the laptop) --HTTP--> 127.0.0.1:8000
    --> Docker Desktop port forward --> app container (uvicorn) --> db container (Postgres 16)
```

Names: `mars-server` is only the directory on the laptop; the Compose project is `mars`
(`name: mars` in `compose.yml`, `-ProjectName mars` in the scripts) and the database volume is
`mars_pgdata` (explicit `name:`). Neither may be changed.

Files (templates in `deploy/laptop/`, live copy outside the repository in
`C:\Users\<user>\mars-server\`):

| File | What |
|---|---|
| `compose.yml` | project `mars`: `db` (Postgres 16, volume, no published ports), `app` (`mars-rover-api:local`, `127.0.0.1:8000`), restart `unless-stopped`, log rotation 5 x 10 MB |
| `.env` | from `.env.example`: `POSTGRES_PASSWORD`, `PUBLIC_BASE_URL`, `ADMIN_TOKEN`, Telegram, optional tuning. Never committed |
| `backup.ps1` | `pg_dump -Fc` in the db container, `pg_restore --list` check, keeps 7 copies in `backups\`, log `backups\backup.log` |
| `update.ps1` | pull, build, backup, migrate, restart, `/health` check |

Fixed in `compose.yml`: `ENVIRONMENT=prod`, `SYNC_ENABLED=true` (the only instance, so the only
scheduler), `FORWARDED_ALLOW_IPS=127.0.0.1,172.16.0.0/12,192.168.65.0/24`.

Why that list: requests arrive through Docker Desktop's port forwarding, so uvicorn sees the
gateway of the compose network as the peer (`172.19.0.1` in a test on Docker Desktop 29.9,
WSL2), not `127.0.0.1`; with the default `127.0.0.1` it would ignore `X-Forwarded-Proto` and
redirects would point to `http://`. `192.168.65.0/24` is Docker Desktop's own VM network. The
list is deliberately not `*`: with a list uvicorn takes the right-most `X-Forwarded-For` entry
that is not a trusted address (the one the proxy added), while with `*` it takes the left-most
entry, which the client can send itself. The port is published on `127.0.0.1` only, so the sole
peer in these ranges is the local Tailscale proxy. Never publish it on `0.0.0.0`.

All commands below are PowerShell, run in `C:\Users\<user>\mars-server` unless stated otherwise
(`docker compose` there picks up `compose.yml` and `.env`).

### 1. Install

1. Docker Desktop (WSL2 backend). Settings -> General: "Start Docker Desktop when you sign in".
2. Git, and a clone of the repository (for example `C:\Users\<user>\PycharmProjects\mars-rover-api`).
3. Create the server directory and copy the templates:
   ```
   mkdir $env:USERPROFILE\mars-server
   cd $env:USERPROFILE\mars-server
   copy <repo>\deploy\laptop\compose.yml, <repo>\deploy\laptop\backup.ps1, <repo>\deploy\laptop\update.ps1 .
   copy <repo>\deploy\laptop\.env.example .env
   notepad .env
   ```
   Both secrets are empty in the template. `POSTGRES_PASSWORD` is required (compose refuses
   to start without it); `ADMIN_TOKEN` stays empty unless you want the admin API (empty = off).
   Generate each value separately (PowerShell 5.1, one line):
   ```
   $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b).TrimEnd('=').Replace('+','-').Replace('/','_')
   ```
4. Build the image and start the database:
   ```
   docker build -t mars-rover-api:local <repo>
   docker compose up -d --wait db
   ```
5. Either restore the data (step 2) or start from an empty database:
   `docker compose run --rm app alembic upgrade head`, then `docker compose up -d app`.
   An empty database fills only from the sync window onward; full history needs
   `python -m app.cli backfill` / `import-mer` (hours of upstream requests), so prefer the dump.

PowerShell may refuse to run local scripts; run them as
`powershell -NoProfile -ExecutionPolicy Bypass -File .\backup.ps1` or allow signed/local scripts
once with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### 2. First data transfer (dump from the development database)

On the development machine (dev stack from the root `docker-compose.yml`, container
`mars-rover-db`):

```
docker exec mars-rover-db pg_dump -U mars -d mars -Fc -f /tmp/mars-initial.dump
docker exec mars-rover-db pg_restore --list /tmp/mars-initial.dump > $null; $LASTEXITCODE   # 0 = archive is readable
docker cp mars-rover-db:/tmp/mars-initial.dump .
docker exec mars-rover-db rm /tmp/mars-initial.dump
```

The full database (about 1.7 million photos) gives a dump of a few GB; this one-off copy goes
through the container's `/tmp` (the dev stack has no backups mount), so it needs that much free
space in Docker Desktop's disk image for a moment, and the image file does not shrink by itself
afterwards. Copy the dump to the laptop into `mars-server\backups\` (mounted into the db
container as `/backups`), then restore it as in "Restore" below with
`/backups/mars-initial.dump` (it drops and recreates the empty `mars` database). `--no-owner --role=mars` makes every restored object belong to the
`mars` role whatever the owner was in the source. Then bring the schema up to the code and start
the app:

```
docker compose run --rm app alembic upgrade head
docker compose up -d app
```

### 3. Tailscale Funnel

Already set up on the laptop; for a reinstall:

1. Install Tailscale for Windows and sign in. It runs as a Windows service, so it starts at boot
   without a login.
2. Machine name `mars-api`: admin console https://login.tailscale.com/admin/machines -> the
   machine -> "Edit machine name" (or `tailscale set --hostname=mars-api`).
3. Admin console -> DNS (https://login.tailscale.com/admin/dns): enable MagicDNS and
   "HTTPS Certificates".
4. Funnel must be allowed for the node in the tailnet policy (Access controls):
   ```
   "nodeAttrs": [{"target": ["autogroup:member"], "attr": ["funnel"]}]
   ```
   The first `tailscale funnel` command prints a link that adds this for you if it is missing.
5. Start Funnel in the background (the setting survives reboots):
   ```
   tailscale funnel --bg 8000
   tailscale funnel status
   ```
   Expected: `https://mars-api.sungrazing-menkent.ts.net (Funnel on)` -> `proxy http://127.0.0.1:8000`.
   Turn it off: `tailscale funnel --https=443 off` (or `tailscale funnel reset`).
6. Check from a device outside the tailnet (phone on mobile data):
   `https://mars-api.sungrazing-menkent.ts.net/health`, then the smoke test (below).

The first request after a while may take a few seconds (DNS and certificate). Funnel serves only
ports 443, 8443 and 10000 and has bandwidth limits; that is enough for a JSON API.

**Client IP for the rate limit.** The limit is per client IP taken from `X-Forwarded-For`, so
check two things from a machine outside the tailnet (verified on Tailscale 1.104.7, 2026-11-19:
Funnel replaces a client-sent `X-Forwarded-For` with the real address; **repeat this check after
every Tailscale update**):

1. Real address: after any external request, `docker compose logs --tail 20 app` shows the
   client's public IP in the access lines, not a `172.x`/`192.168.65.x`/`127.0.0.1` address.
   If it shows the gateway, the peer is outside `FORWARDED_ALLOW_IPS`: add the shown address to
   that line in `compose.yml` and `docker compose up -d app`. If it shows `127.0.0.1`, Funnel
   sent no `X-Forwarded-For` and all users share one counter: raise
   `RATE_LIMIT_PER_MINUTE`/`RATE_LIMIT_PER_HOUR` or set `RATE_LIMIT_ENABLED=false` in `.env`.
2. No spoofing:
   ```
   curl -H "X-Forwarded-For: 203.0.113.7" https://mars-api.sungrazing-menkent.ts.net/api/v2/rovers
   ```
   The access line of this request must show the real public IP, never `203.0.113.7`. If it
   shows `203.0.113.7`, any client can pick its own rate-limit key: report it and set
   `RATE_LIMIT_ENABLED=false` until it is solved.

**Public base URL (production checklist).** Set `PUBLIC_BASE_URL=https://<funnel-host>` in `.env`
(no trailing slash, the exact Funnel URL), then `docker compose up -d app`. Without it the app
trusts the `Host` header for links in `/developers`, `/llms.txt`, v2 image links and RSS (cache
poisoning, container address leaks). Verify from outside the tailnet:

```
curl -H "Host: evil.example" https://<funnel-host>/llms.txt
```

The links in the output must show `<funnel-host>`, never `evil.example`. The smoke test also
checks that `/llms.txt` contains the base URL it was called with.

### 4. Autostart and keeping the laptop up

The chain after a reboot: Windows auto sign-in -> Docker Desktop starts -> containers with
`restart: unless-stopped` start (db first, the app waits for its healthcheck) -> the screen
locks. Tailscale and Funnel start as a service on their own.

1. Automatic sign-in (Windows 11 Home): Settings -> Accounts -> Sign-in options -> turn off
   "For improved security, only allow Windows Hello sign-in", then `netplwiz` -> clear
   "Users must enter a user name and password". Alternative: Sysinternals Autologon (stores the
   password encrypted in LSA).
2. Lock right after sign-in: Task Scheduler -> Create Task -> Trigger "At log on" of your user,
   Action `rundll32.exe user32.dll,LockWorkStation`, delay 1 minute.
3. Power: plugged in -> never sleep, never hibernate; Control Panel -> Power Options -> "Choose
   what closing the lid does" -> "Do nothing" (plugged in). Wi-Fi: "Connect automatically".
4. Windows Update: set active hours; after an update reboot the chain above brings everything
   back. Check with the external monitor (it will report the downtime).

### 5. Update

From the repository checkout (scripts there are the reviewed versions):

```
powershell -NoProfile -ExecutionPolicy Bypass -File <repo>\deploy\laptop\update.ps1 -RepoDir <repo>
```

`-ComposeDir` defaults to `%USERPROFILE%\mars-server`. Steps: `git pull --ff-only` ->
`docker build -t mars-rover-api:local` -> start db if needed and run a fresh backup ->
`docker compose run --rm app alembic upgrade head` (the old version keeps serving) ->
`docker compose up -d app` -> wait for `200` on `http://127.0.0.1:8000/health` (120 s).
Any failed step stops the script with `UPDATE FAILED at step: ...`; nothing is rolled back.
`-SkipPull` builds what is checked out.

If the new version does not start: `docker compose logs --tail 200 app`. To go back, check out
the previous commit and run `update.ps1 -SkipPull`. Migrations are not downgraded automatically;
if a migration broke the data, restore the backup made by this run (step 3 of the script).

When `compose.yml` itself changes in the repository, apply the change to the live copy in `mars-server`
(for the MER stage not by copying the whole file, see "MER image cache") and run
`docker compose up -d` (it recreates only the changed services; the database volume stays).
Stage 9 changes it: the db service gets the `./backups:/backups` mount that `backup.ps1` needs,
and `FORWARDED_ALLOW_IPS` is no longer `*`. Run the client-IP checks of section 3 afterwards.

#### Release 18B-2: migration 0013 and `backfill-meta`

Migration 0013 adds `photos.local_time_s`, `width`, `height` and three partial indexes
(`CREATE INDEX CONCURRENTLY`). The columns are then filled once from `extra` by
`python -m app.cli backfill-meta` (~1.3M rows, no network; ~2 min on dev, but ~33 min on the laptop).

1. Before updating: check free disk on the laptop. The backfill rewrites ~1.3M rows once, so the
   `photos` table may grow by ~1-1.5 GB of dead tuples until autovacuum reuses the space
   (do not run `VACUUM FULL`: it locks the table). Keep at least ~5 GB free (indexes + the backup of step 3).
2. Run `update.ps1` as usual: `alembic upgrade head` is its step 4 (index builds take a while; the old version keeps serving).
3. Pause the scheduler for the backfill: concurrent sync upserts can deadlock with the backfill
   or rewrite overlapping sols once. Simplest: `docker compose -p mars stop app` (the API is down
   for the whole run: ~33 min on the laptop, measured at the 18B-2 release). Alternative: skip the pause, run the backfill right after the update
   and accept a possible retry. Note `docker compose run` containers do not start the scheduler, so
   only the running `app` matters; `SYNC_ENABLED` is fixed to `"true"` in `compose.yml`.
4. Run the backfill in a one-off container (rerun is idempotent: the second run reports 0 updates):
   ```
   docker compose -p mars run --rm app python -m app.cli backfill-meta
   ```
   Optional `--rover`, `--from-sol`, `--to-sol`, `--batch-sols N` to run it in pieces. If it fails
   on a deadlock, just run it again.
5. Refresh statistics (`max_parallel_maintenance_workers=0` because of the small Docker `/dev/shm`):
   ```
   docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "SET max_parallel_maintenance_workers=0" -c "VACUUM ANALYZE photos"
   ```
   (Separate `-c` options share one session, so the `SET` applies, and `VACUUM` is not wrapped in a transaction.)
6. Re-enable the scheduler: `docker compose -p mars up -d app` and check `GET /health/sync`.

#### Release 18B-3: migration 0014 (near-search index)

Migration 0014 builds `ix_photos_near_cover` (`CREATE INDEX CONCURRENTLY`, ~8 s and ~79 MB on dev,
1.7M rows), then drops `ix_photos_rover_id_site_drive` (`DROP INDEX CONCURRENTLY`). It is
rerun-safe: an INVALID leftover is dropped and rebuilt, a VALID index is never rebuilt, and the old
index is dropped only after the new one is valid. The API keeps serving during the build (no pause
needed); only sync and the scheduler must be stopped, because `CREATE INDEX CONCURRENTLY` waits for
older transactions and with `lock_timeout = 5s` it can fail late (then just rerun). Expect ~50 MB
more disk for the index; the old one is freed at the end.

`update.ps1` starts the new app right after the migration, but the `VACUUM` must come between them,
so run the steps by hand (same commands as the script), from `%USERPROFILE%\mars-server`:

1. Prepare: `git pull --ff-only` in the repository, then `docker build -t mars-rover-api:local <repo>`
   (the old container keeps running on the old image) and a backup:
   `powershell -NoProfile -ExecutionPolicy Bypass -File <repo>\deploy\laptop\backup.ps1 -ComposeDir %USERPROFILE%\mars-server`.
2. Pause the scheduler: `docker compose -p mars stop app` (the API is down from here to step 6, a few
   minutes). `docker compose run` containers do not start the scheduler.
3. Migrate: `docker compose -p mars run --rm app alembic upgrade head` (head becomes `0014`). If it
   fails on the lock timeout, run it again.
4. Visibility map for index-only scans (`PARALLEL 0` avoids the small Docker `/dev/shm`; the db has
   `shm_size: 256m`; the `-c` options share one session and `VACUUM` is not in a transaction):
   ```
   docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "VACUUM (ANALYZE, PARALLEL 0) photos"
   ```
5. Check the index:
   ```
   docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "SELECT indexrelid::regclass, indisvalid FROM pg_index WHERE indrelid='photos'::regclass"
   ```
   `ix_photos_near_cover` is `t`, `ix_photos_rover_id_site_drive` is absent.
6. Start the new version: `docker compose -p mars up -d app`, wait for `200` on
   `http://127.0.0.1:8000/health`, check `GET /health/sync`.
7. Smoke test (section 3) plus the near check, on `http://127.0.0.1:8000`:
   - `GET /api/v2/photos?rovers=perseverance&near=18.4447,77.4508&radius_km=1` -> `200`, `total > 0`;
   - `GET /api/v2/photos?rovers=spirit&near=18.4447,77.4508&radius_km=1` -> `422` (no site data).

Rollback: `docker compose -p mars stop app`, then
`docker compose -p mars run --rm app alembic downgrade 0013` (rebuilds the old index, also
rerun-safe, with the new image still tagged `:local`), check out the previous commit (`4768f5c`),
`docker build -t mars-rover-api:local <repo>`, `docker compose -p mars up -d app`. Run the
`pg_index` check of step 5 again (the old index valid, `ix_photos_near_cover` gone). The data is
not touched by either direction.

#### Release: overload protection (migration 0015)

Migration 0015 rebuilds `ix_photos_near_cover` with
`INCLUDE (sol, taken_at, id, sample_type, camera_id)` (+2 columns; same key and predicate), so counts
by stop and near searches with `sample_type` or a camera run as index-only scans. It builds
`ix_photos_near_cover_swap` with `CREATE INDEX CONCURRENTLY`, drops the old index, renames the swap
(~4 s and ~102 MB on dev, +23 MB over the old index; keep ~150 MB free until the old one is dropped).
Rerun-safe: the state is read from the catalog, a valid finished index is left alone, the table is never
without an index, and a leftover INVALID swap index is rebuilt. Same constraints as 18B-3: the API keeps
serving during the build, but sync and the scheduler must be stopped (`lock_timeout = 5s` can fail
late: just rerun).

New settings (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `HEAVY_QUERY_CONCURRENCY`, see the table above) have
defaults that suit the laptop: the live `.env` and `compose.yml` need no change. API connections now
carry `application_name` `mars-api`, the sync worker `mars-worker`.

Same manual sequence as 18B-3 (`update.ps1` would start the app before the `VACUUM`), from
`%USERPROFILE%\mars-server`:

1. Prepare: `git pull --ff-only`, `docker build -t mars-rover-api:local <repo>` (the old container
   keeps running), and a backup:
   `powershell -NoProfile -ExecutionPolicy Bypass -File <repo>\deploy\laptop\backup.ps1 -ComposeDir %USERPROFILE%\mars-server`.
   Note the current commit (`3f3c02f`) for rollback.
2. Pause the scheduler: `docker compose -p mars stop app` (API down until step 6).
3. Migrate: `docker compose -p mars run --rm app alembic upgrade head` (head becomes `0015`).
4. Visibility map (needed for index-only scans):
   ```
   docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "VACUUM (ANALYZE, PARALLEL 0) photos"
   ```
5. Check the index (valid, 5 INCLUDE columns, no `_swap`):
   ```
   docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "SELECT indexrelid::regclass, indisvalid, indnatts - indnkeyatts AS include_cols FROM pg_index WHERE indrelid='photos'::regclass"
   ```
   `ix_photos_near_cover` is `t` with `5`; `ix_photos_near_cover_swap` is absent.
6. Start the new version: `docker compose -p mars up -d app`, wait for `200` on
   `http://127.0.0.1:8000/health`, check `GET /health/sync`.
7. Post-deploy checks:
   - connection labels (expect `mars-api` up to 15 connections and `mars-worker`):
     ```
     docker compose -p mars exec db psql -U <db-user> -d <db-name> -c "SELECT application_name, count(*) FROM pg_stat_activity GROUP BY 1"
     ```
   - smoke test (section "Smoke test") and the 18B-3 near check;
   - `GET http://127.0.0.1:8000/api/v2/rovers/curiosity/photos?date_min=2012-08-06&sample_type=full` -> `200`;
   - one heavy request per address: send three such requests in parallel from one machine; at least
     one must answer `503` with body `{"error": {"code": "service_busy", ...}}` and `Retry-After: 5`. Run it
     from outside the laptop to also pass Funnel, or from the laptop on `127.0.0.1`; mind the per-IP
     limit of 60/min and wait a minute before repeating;
   - `GET /api/v2/rovers/nosuch/photos` -> `404`.

Rollback: `docker compose -p mars stop app`, then
`docker compose -p mars run --rm app alembic downgrade 0014` (rebuilds the old 3-column INCLUDE
index, rerun-safe, with the new image still tagged `:local`), check out `3f3c02f`,
`docker build -t mars-rover-api:local <repo>`, `docker compose -p mars up -d app`. Rerun the
`pg_index` check of step 5 (`include_cols` is `3`, no `_swap`). Data is not touched in either direction.

### MER image cache

`GET /api/v2/photos/{id}/image?size=full` for Spirit and Opportunity converts the PDS3 `.img`
from NASA PDS to JPEG on the fly and keeps the result on disk.

- Where: named volume `mer_images` (`mars_mer_images`), mounted in the `app`
  container at `/app/data/mer-images`. It survives container recreation and `update.ps1`
  (which never touches volumes). The image creates the directory owned by `app` (uid 10001);
  a named volume, unlike a Windows bind mount, keeps that owner.
- Limit: `MER_IMAGE_CACHE_MAX_MB` (default 5120 = 5 GB), see `.env.example`.
- Size: `docker compose exec app du -sh /app/data/mer-images`, or
  `docker system df -v` (look for the volume `mars_mer_images`).
- Clear: the cache is only a copy, deleting it loses nothing (images are converted again on
  request, so the first request of each image is slow):
  `docker compose exec app sh -c "rm -rf /app/data/mer-images/*"`, or stop the app and remove the
  volume: `docker compose down` then `docker volume rm mars_mer_images`
  (never `docker compose down -v`: it would also delete `mars_pgdata`).
- The cache is not part of the backups.

Move to the laptop for this stage:

1. `git pull` in the repository.
2. Do not copy `compose.yml` over the live one. Carry over only two blocks from
   `deploy\laptop\compose.yml`: in `app`, `volumes: - mer_images:/app/data/mer-images`, and in the
   top-level `volumes:`, `mer_images: {name: mars_mer_images}`. The live file keeps `name: mars`
   and `pgdata: {name: mars_pgdata}`: with another project name or volume name Compose creates an
   empty database volume. Optional `MER_*` lines go to `.env` (see `.env.example`).
3. Check before `update.ps1`, in `mars-server`:
   `docker compose ls` (project `mars`), `docker volume ls` (`mars_pgdata` exists, no new
   `*_pgdata`), `docker compose config` (volumes `mars_pgdata` and `mars_mer_images`, no errors).
4. `update.ps1 -SkipPull` (build, backup, migrate, restart).

### 6. Backups and restore

Scheduled task `MarsServerBackup`, daily 03:30. To (re)create it:

```
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$env:USERPROFILE\mars-server\backup.ps1`""
$trigger = New-ScheduledTaskTrigger -Daily -At 03:30
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName MarsServerBackup -Action $action -Trigger $trigger -Settings $settings
```

`backup.ps1` parameters: `-ComposeDir` (default: its own directory), `-ProjectName`
(`mars`), `-Service` (`db`), `-BackupDir` (`<ComposeDir>\backups`), `-ContainerBackupDir`
(`/backups`), `-Keep` (7). `compose.yml` bind-mounts `.\backups` into the db container as
`/backups`, and `pg_dump` writes `mars-<yyyyMMdd-HHmmss>.dump` straight there: no temporary copy
inside Docker Desktop's disk image (which would need twice the space and never shrinks). Free
space needed: one dump on the Windows disk on top of the kept copies. A `-BackupDir` that is not
the mounted directory fails with a clear message. On any error the script exits `1` and logs
`BACKUP FAILED: ...`. Check:
`Get-Content backups\backup.log -Tail 5` and the task's "Last Run Result" (0x0). The backups
live on the same disk as the database: copy one to another disk or cloud storage now and then.

**Restore** (also used for the first transfer). It replaces the whole `mars` database:

```
docker compose stop app
docker compose exec -T db dropdb -U mars --if-exists mars
docker compose exec -T db createdb -U mars -O mars mars
docker compose exec -T db pg_restore -U mars -d mars --no-owner --role=mars --exit-on-error /backups/mars-<stamp>.dump
docker compose run --rm app alembic upgrade head
docker compose up -d app
```

The dump is read from the `/backups` mount, so it must be in `mars-server\backups\`. For a big
dump add `--jobs 4` to `pg_restore`. Check:
`Invoke-RestMethod http://127.0.0.1:8000/health` and
`Invoke-RestMethod http://127.0.0.1:8000/api/v2/rovers | % items | ft id,total_photos`.

Practice the restore now and then into a scratch project so it is known to work:
copy `compose.yml` to another directory, change `name:` and the host port, and run the steps
there (then `docker compose down -v`). Set `SYNC_ENABLED` to `"false"` in that copy, otherwise
it starts syncing from the upstream feeds.

### 7. Logs

```
docker compose ps                       # state and health of db and app
docker compose logs -f --tail 200 app   # application and access log
docker compose logs --since 24h app | Select-String "Sync finished|ERROR|WARNING"
docker compose logs --tail 100 db
```

Logs rotate at 5 x 10 MB per container (they survive restarts, not `docker compose down`).
Docker Desktop shows the same in Containers -> `mars`. Sync runs are also visible via
admin: `GET /api/v2/admin/sync/runs` with the `X-Admin-Token` header.

### 8. Database tuning (shm_size, temp_file_limit)

The `db` service in `deploy/laptop/compose.yml` sets two things:

- `shm_size: 256m`: Docker gives containers 64 MB of `/dev/shm` by default. Heavy parallel
  queries use it for dynamic shared memory and fail with `could not resize shared memory
  segment ... No space left on device`. 256 MB removes that failure.
- `-c temp_file_limit=2GB`: caps temporary files (sorts, hashes spilling to disk) per
  session, so one runaway query errors out instead of filling the disk.

Apply: copy the updated `compose.yml` to `%USERPROFILE%\mars-server`, then
`docker compose up -d db`. This recreates the db container (a few seconds of downtime, the
app reconnects); the `pgdata` volume is untouched. Check:
`docker compose exec db psql -U mars -d mars -c "show temp_file_limit"` and
`docker compose exec db df -h /dev/shm`.

The root `docker-compose.yml` (local development) is not changed here; it needs the same
`shm_size` if the problem shows up locally (owner: backend-dev).

## Monitoring

(Laptop addresses below; on the VPS use `https://api.solindex.net/health` and `/health/sync`, and
see "Monitoring on the VPS" above for the host checks.)

Two independent channels, both to Telegram:

1. **External monitor** (UptimeRobot): notices when the laptop, Wi-Fi, Docker, Tailscale or the
   app is down, which the app itself cannot report.
2. **Application alerts** (`TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`): failed or partial sync
   runs (at once) and stale data (checked every `ALERT_CHECK_INTERVAL_MINUTES`).

   Repeats: a scheduled sync that keeps failing alerts after every run, that is once per
   `SYNC_INTERVAL_MINUTES` (6 h by default) per rover, until a run succeeds. Stale data alerts
   only when a rover's state changes (and once more after an app restart). Syncs started from
   the CLI (`python -m app.cli sync` / `backfill`) send no alerts: watch their output.

### External monitor: UptimeRobot (free plan)

1. Sign up at https://uptimerobot.com.
2. Alert contact: My Settings / Integrations -> Telegram -> follow the link it shows, which opens
   the UptimeRobot bot in Telegram; press Start (or add the bot to a group). Send a test
   notification. If Telegram is not offered on the free plan at that moment, use e-mail as the
   contact; the application alerts still go to Telegram.
3. Monitors (type HTTP(s), alert contact = the Telegram contact):

   | Name | URL | HTTP method | Interval | Up when |
   |---|---|---|---|---|
   | mars-api health | `https://mars-api.sungrazing-menkent.ts.net/health` | GET or HEAD | 5 min | `200` (`503` = database down) |
   | mars-api data freshness | `https://mars-api.sungrazing-menkent.ts.net/health/sync` | GET or HEAD | 60 min | `200` (`503` = sync or photos stale) |

   Both endpoints answer `HEAD` with the same status as `GET`, so whichever method the monitor
   uses (UptimeRobot's default or the one set in the monitor's advanced settings) works.

   Neither path is rate limited; `/health/sync` is `no-store`, so no cache hides a change.
4. Test: `docker compose stop app`, wait for the "down" message (up to 5 minutes plus
   confirmation), `docker compose up -d app`, wait for "up".

### Application alerts in Telegram

1. In Telegram open @BotFather -> `/newbot` -> name and username -> it replies with the bot
   token (`123456789:AA...`). The token is a secret: whoever has it controls the bot.
2. Send any message to the new bot (or add it to a group and write there): a bot cannot write
   first.
3. Get the chat id (PowerShell, so the token does not end up in browser history):
   ```
   $token = Read-Host 'Bot token'
   (Invoke-RestMethod "https://api.telegram.org/bot$token/getUpdates").result.message.chat | ft id,type,username,title
   ```
   A private chat id is a positive number, a group id is negative. Empty result: send the bot
   another message and repeat.
4. Put both into `mars-server\.env` (uncomment the lines):
   ```
   TELEGRAM_BOT_TOKEN=<token>
   TELEGRAM_CHAT_ID=<id>
   ```
   then `docker compose up -d app` (recreates the container with the new environment).
   Changing `.env` needs `up -d`, a plain `restart` keeps the old environment.

Messages start with `[mars-rover-api]`. The bot token never appears in the logs (redacted).

### Alert test (deliberate breakage)

Break the Perseverance feed so a sync fails, check the message, repair:

1. In `.env` add `M2020_FEED_URL=https://feed.invalid/rss/api/` (`.invalid` never resolves).
2. `docker compose up -d app`.
3. Start a sync instead of waiting for the scheduler (on the laptop):
   ```
   $h = @{ 'X-Admin-Token' = '<ADMIN_TOKEN>' }
   Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v2/admin/sync -Headers $h -ContentType 'application/json' -Body '{"rover": "perseverance"}'
   ```
   `202` with a `run_id`. After the retries (a minute or two) the run ends `failed`
   (`GET /api/v2/admin/sync/runs?rover=perseverance`), and Telegram gets a message about the
   failed Perseverance sync.
4. Repair: remove the `M2020_FEED_URL` line, `docker compose up -d app`, run the same `POST`
   again; the run must end `success`.

The stale-data path (`/health/sync` -> `503`, freshness alert) needs no breakage to check:
temporarily set `SYNC_STALE_HOURS=1` while the last success is older than an hour, or just
watch it after a missed day. Revert afterwards.

## Web interface (Sol Index)

`update.ps1` rebuilds the image together with the interface (`docker build` runs the npm build
stage), so Node is not needed on the laptop. The npm layer is cached while
`frontend/package.json` and `package-lock.json` are unchanged; a frontend-only change rebuilds
just the `npm run build` step.

Addresses: `/` is the interface, `/developers` the page for developers (API links, examples),
`/docs` the Swagger UI; `/api/*`, `/mars-photos/*`, `/health` are unchanged.

Check after a rollout: `uv run python deploy/smoke.py <url>` (covers `/` and `/developers`), then
open `/` in a browser and load a sol. If `/` answers 404 or the old developers page, the image
has no `dist/`: `docker compose exec app ls /app/frontend/dist` must show `index.html` and
`assets/`.

## Smoke test

From any machine with the repository and uv (outside the laptop is best: it also checks Funnel):

```
uv run python deploy/smoke.py https://mars-api.sungrazing-menkent.ts.net
```

17 requests (13 count against the per-IP limit of 60/min), redirects are not followed. Checks:
`/health` 200; `/` 200 HTML containing `id="app"` (the Sol Index interface, not the old
developers page) and one `/assets/*.js` from it with `Cache-Control: immutable`; `/developers`
200 HTML without `id="app"`; `/llms.txt` 200 containing the base URL (`PUBLIC_BASE_URL` is set); `/health/sync` 200 or 503 (body printed, 503 is a warning, not a
failure); v1 photos Curiosity sol 1000 FHAZ = 2 photos dated 2015-05-30; v1 rovers = 4; v1
Perseverance manifest; v2 rovers = 4; v2 photo `per_page=1` and its `/image` redirect `302`;
`/api/v1/rovers/curiosity/` -> `307` with an `https://` `Location` (proves `X-Forwarded-Proto`
is trusted); `If-None-Match` -> `304`; unknown rover -> `400 {"errors": "Invalid Rover Name"}`;
an Opportunity sol 1 photo whose `images.full` points to our `/api/v2/photos/{id}/image?size=full`.
The flag `--with-mer-image` adds a `GET` of that image (`200 image/jpeg`): it makes the server
download and convert a PDS file, so use it after deploying the MER stage, not routinely.
Exit code 0 when all pass, 1 otherwise.
