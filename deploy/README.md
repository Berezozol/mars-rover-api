# Deploy

The application image is built from the root `Dockerfile`. Production is a Contabo VPS with
Caddy and its own domain (section "VPS (Contabo) + Caddy"). The owner's laptop behind Tailscale
Funnel (section "Laptop + Tailscale Funnel") is a switched-off fallback: its Funnel is off and
its admin API is disabled, see that section before turning anything back on.

Contents:

- [Build](#build), [Run against the local dev database](#run-against-the-local-dev-database),
  [Migrations](#migrations), [Environment variables](#environment-variables)
- [VPS (Contabo) + Caddy](#vps-contabo--caddy): decisions, install, update and rollback, backups
  and restore, admin through an SSH tunnel, monitoring, checks after a rollout, migration from
  the laptop, incidents, edge limits (nftables, concurrency ceiling), Content-Security-Policy
- [Laptop + Tailscale Funnel](#laptop--tailscale-funnel) (switched-off fallback): install, first
  data transfer, Funnel, autostart, updates, backups and restore, logs
- [Monitoring](#monitoring): external uptime monitor, Telegram alerts, alert test
- [Smoke test](#smoke-test)

## Build

```
docker build -t mars-rover-api .
```

The image: `python:3.15.3-slim-trixie` (pinned by digest), runtime dependencies only (`uv sync --frozen --no-dev`),
non-root user `app` (uid 10001), port 8000, `HEALTHCHECK` on `/health` (unhealthy when the
database is unreachable; uvicorn's own saturation 503 does not count, see "Edge limits"). Base
images are pinned by digest; how to update one is in "Pin images" and the comment at the top of the
`Dockerfile`. It contains `app/`, `migrations/`, `alembic.ini` and the built web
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
| `SITE_BASE_URL` | VPS: set | canonical address of the web interface, `https://solindex.net` (scheme and host only; an invalid value stops the start). The VPS `compose.yml` sets it (override in `.env`); elsewhere (laptop, development) leave it unset: no canonical links, no `Sitemap` line, `/sitemap.xml` answers 404. Not `PUBLIC_BASE_URL` (the API host) |
| `FORWARDED_ALLOW_IPS` | no | uvicorn trusts `X-Forwarded-*` only from these addresses (default `127.0.0.1`); set to the reverse proxy address behind a proxy; comma-separated addresses and CIDR networks. Avoid `*` (the client then controls its own IP). Laptop: Docker gateway ranges (see below). VPS: `172.28.0.1`, the default in `compose.yml` (gateway of the fixed compose subnet; see "Decisions" under "VPS (Contabo) + Caddy"); change it in `.env` only to the exact peer address the rollout check shows |
| `UVICORN_LIMIT_CONCURRENCY` | no | default 384 (image and VPS `compose.yml`): server-wide safety-net ceiling of open connections plus requests in flight; above it uvicorn answers `503 Service Unavailable` (text/plain) before the application sees the request. Read by uvicorn itself, not by `Settings`. See "Edge limits" |
| `RATE_LIMIT_ENABLED` | no | default `true`: per-IP limit on `/api/v1`, `/mars-photos/api/v1`, `/api/v2` (and nothing else: the web interface, `/docs`, `/health` are free of it) |
| `RATE_LIMIT_IPV6_SITE_FACTOR` | no | default 8: IPv6 clients are counted per `/64` and, with a budget this many times larger than one client's, per `/48` (a request counts in both); wrong tokens/keys, e-mails and heavy searches are counted per `/48` |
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
and the alert state live in-process, so a second replica would double the counters and needs
`SYNC_ENABLED=true` on one replica only.

## VPS (Contabo) + Caddy

Production, after the move off the laptop (owner's decision, 2026-11-22). The laptop section
below is the switched-off fallback; `deploy/laptop/` is kept as it was. No Tailscale: SSH is
open on port 22 (key only), the admin API is reached through an SSH tunnel.

```
Internet --HTTPS--> Caddy (host network, Let's Encrypt) --HTTP--> 127.0.0.1:8000
    --> Docker port forward --> app container (uvicorn, SYNC_ENABLED) --> db container (Postgres 16)
```

Server: Contabo Cloud VPS 6 (6 vCPU, 12 GB RAM, 200 GB SSD), Ubuntu 24.04, IPv4
`<VPS_IP>`, IPv6 `<VPS_IPV6>` (the real addresses are in the owner's notes, not in the repository). Contabo panel firewall `mars-web`: TCP 22,
80, 443 (UDP 443 is not open, so HTTP/3 is off in the Caddyfile; HTTP/2 is off as well, see "Edge limits"). Domain `solindex.net` (DNS at
Contabo): explicit A/AAAA for the apex, `api` and `www` (no wildcard since 2026-11-23), CAA
`letsencrypt.org`; mail for the domain is forwarded by ImprovMX (MX and SPF records only).

| Host | Serves |
|---|---|
| `api.solindex.net` | the API (v1, v2, `/health`, `/developers`, `/llms.txt`) |
| `solindex.net` | Sol Index (assets and top-level files are served by Caddy from `/srv/mars/www`; the pages, `index.html`, by the app from the same directory: `200` for a route of the build, a real `404` for any other path); the API paths work here too |
| `www.solindex.net` | `301` to `https://solindex.net{uri}` |
| `stats.solindex.net` | Umami panel (basic auth + Umami login); `404` while Umami is off; section 12 |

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
| `/srv/mars/www/<tag>/`, `www/current` | web interface files of each release (copied out of the image `mars-rover-api:<tag>`), `current` is a relative link to the active one; mounted read-only into Caddy at `/srv/www` |

Files in `deploy/vps/`:

| File | What |
|---|---|
| `compose.yml` | project `mars`: `db` (Postgres 16 tuned for 12 GB, memory limit 4 GB), `app` (`mars-rover-api:<commit>`, `127.0.0.1:8000`, 3 GB, read-only root file system), `migrate` (one-off Alembic as the owner role), `caddy` (host network, minimal capabilities, 2 CPUs), `umami` (profile `analytics`, `127.0.0.1:3001`, 768 MB, only when `UMAMI_ENABLED=true`, on its own network `mars_analytics` shared only with `db`); fixed subnet `172.28.0.0/24` for the app; volumes `mars_pgdata`, `mars_mer_images`, `mars_caddy_data` |
| `db-roles.sql` | idempotent creation of the restricted role `mars_app` and its grants; with `UMAMI_DB_PASSWORD` also the role and database `umami` |
| `umami-harden.sql`, `umami-retention.sh` | Umami database: country-only trigger; deletion of events older than `UMAMI_RETENTION_DAYS` (section 12); both run as the database role `umami`, never as the superuser |
| `umami-split-bots.sh`, `.sql`, `-undo.sql` | Umami database: moves the sessions of the automated visitor to a second website, and back (section 12, "Automated visitor") |
| `Caddyfile` | HTTPS, one upstream for both hosts, `www` redirect, admin closed (404), `/docs`, `/redoc`, `/openapi.json` of the site host redirected to the API host, unknown Host aborted (`strict_sni_host` and catch-all sites), URL/header/body limits, timeouts, HSTS, Content-Security-Policy per kind of response, no `Server`/`Via`, the web interface assets and top-level files served by Caddy itself (compressed there; nothing else is compressed by Caddy, the pages come from the app), JSON logs without credentials |
| `.env.example` | all variables of the VPS `.env` |
| `update.sh` | pull, build, copy compose/Caddyfile, stage the web interface files, backup, migrate, activate the files, restart, health check |
| `weekly-release.sh` | `weekly-release.sh [--dry-run]`: releases a safe commit of `origin/master` once a week, rolls back when it misbehaves (section 2, "Weekly release") |
| `publish-frontend.sh` | `publish-frontend.sh <tag>`: Caddy and the app serve the web interface of that image, and the app is recreated to read it (after a rollback of the app); without arguments it lists the staged releases |
| `backup.sh`, `restore.sh`, `verify-backup.sh` | weekly dump (4 kept; plus `umami-<stamp>.dump` when Umami exists), pre-update dump (3 kept) and pre-import dump (2 kept) with `.sha256`, restore, weekly restore test |
| `pull-backup.ps1` | runs on the owner's Windows computer: downloads the newest verified dump (size and SHA-256 checked), keeps 12 |
| `host-check.sh` | disk, memory, containers, `/health`, HTTPS, backup age -> Telegram |
| `rad-import.sh`, `weather-import.sh`, `rad-sync.sh` | import of an export file (status, backup, import, status), monthly `rad sync` (7a) |
| `systemd/` | timers: `mars-backup` (Sunday 02:30 UTC), `mars-verify-backup` (Sunday 03:30 UTC), `mars-hostcheck` (every 5 min), `mars-umami-retention` (daily 04:10 UTC; section 12), `mars-rad-sync` (1st of the month, 06:00 UTC; enable after the RAD import, 7a), `mars-weekly-release` (Wednesday 10:00 UTC; section 2); `mars-limits.service` (loads the nftables limits at boot, enabled by `limits.sh apply`) |
| `limits.sh` | per-client connection and new-connection limits on TCP 80/443 in nftables (`mars-limits.service` loads them at boot); `apply`, `check`, `status`, `remove`; see "Edge limits" |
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
  a `Content-Security-Policy` that depends on the kind of response ("Content-Security-Policy"
  below), plus HSTS above. The Caddy access log deletes the `X-Admin-Token`, `Authorization`
  and `Cookie` request headers.
- **Unknown Host.** Caddy used to answer a made-up `Host` with an empty `200` and `Server:
  Caddy`. Now `strict_sni_host` answers `421` when the `Host` header differs from the TLS server
  name (a real name in the SNI with a made-up `Host`). A request by IP address or with a made-up
  SNI normally fails in the TLS handshake (no certificate for that name), so the catch-all site
  `:443 { abort }` is only a backstop and almost unreachable. Plain HTTP with a made-up `Host`
  is what the `:80 { abort }` site closes. The automatic `http -> https` redirect and ACME of
  the three real names should be matched first; that could not be tried without Caddy, so
  check the redirect right after the reload ("Rolling out"); if it broke, remove the `:80`
  block. `Server: Caddy` still shows on the automatic port-80 redirects and on the `421`:
  Caddy adds it before any route can remove it.
- **`/docs`, `/redoc`, `/openapi.json` live on the API host only.** FastAPI's pages load scripts
  from `cdn.jsdelivr.net`, which must not run on the origin of the web interface. Sol Index
  links to `/docs` ("API docs"), so the site host answers `302` to `https://api.solindex.net`
  instead of `404`; `/openapi.json` is redirected too (plain JSON, but one canonical copy).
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

**Pin images.** All images are pinned by digest of the multi-arch index (the same digest works
on amd64 and arm64), with the readable tag kept. Where they live:

- `deploy/vps/compose.yml`: `caddy:2.10-alpine@sha256:...` and `postgres:16.16-alpine@sha256:...`
  as the defaults of `CADDY_IMAGE` and `POSTGRES_IMAGE`; `.env` on the server may override them;
- `deploy/laptop/compose.yml`: postgres, the same way;
- `Dockerfile`: python, uv, node (literal `FROM` lines) and the `# syntax=` frontend;
- `.github/workflows/ci.yml`: the postgres service of the test job.

**Who updates them.** The `Dockerfile` `FROM` lines are written literally so that Dependabot
(`docker` ecosystem) can propose updates; whether it really does is to be confirmed on GitHub:
Insights -> Dependency graph -> Dependabot. Dependabot does not read the `# syntax=` line, and it
is not known to read `${VAR:-default}` in the compose files or the service image in `ci.yml`
(not configured). Treat Caddy, Postgres, the `# syntax=` line and the CI postgres as updated BY
HAND: once a month check `docker buildx imagetools inspect <image:tag> | head -n 3` for the
tags in use and read the release notes (a Postgres tag change: the database notes first). Compare
the new digest with an independent source where one exists: for the official images (python,
node, postgres, caddy) the `docker-library/official-images` repository (file per image, commit of
the tag) and `docker-library/repo-info`; for uv the GitHub attestations of the release. Keep
the Postgres tag the same in `deploy/vps/compose.yml`, `deploy/laptop/compose.yml` and `ci.yml`.

**How to update a digest deliberately.** Get the new `Digest: sha256:...` (metadata only, no
pull) and change tag and digest together:

- in git (preferred): edit the file in your own checkout, commit, push, then run the normal
  `update.sh` on the server; it copies `compose.yml` to `/srv/mars`. Do not edit the clone on the
  server;
- or override on the server only: `CADDY_IMAGE=...` / `POSTGRES_IMAGE=...` in `/srv/mars/.env`,
  then `update.sh --skip-pull`. Short path for one image: after editing `.env`, run
  `bash -c '. /srv/mars/repo/deploy/vps/lib.sh && mars_require_pinned_images && mars_compose up -d caddy'`
  (or `db`; the subshell keeps the `APP_TAG` that `lib.sh` exports out of your shell). A plain `docker compose up -d caddy` bypasses the digest check; if you use it, run
  the check first by hand: `cd /srv/mars && docker compose --profile '*' config --images`, and
  every line except `mars-rover-api:<APP_TAG>` must contain `@sha256:`.

A changed Postgres digest recreates the `db` container in step 4 of `update.sh`, BEFORE the
backup of that run: take a manual `backup.sh` first. Caddy is recreated in step 6.
`update.sh` (step 3, on the file of the clone, before it is copied) stops before starting any
container when a service other than the locally built app image resolves to an image without
`@sha256:`, or when `docker compose config` itself fails (`mars_require_pinned_images` in
`lib.sh`; the app image is recognised per service, so `CADDY_IMAGE=mars-rover-api:<tag>` is
caught). `restore.sh` and the import scripts (`rad-import.sh`, `weather-import.sh`) run the same
check in warn-only mode: they print the problem and carry on, because a false stop must never
block an emergency restore or an import (exit code 4 of the imports does not include it). Not
covered: a hand-typed `docker compose` with other options, and `update.sh` does not stop by
itself when the Postgres digest changes without a fresh backup (take the manual backup above).

**Rollback.** Put the previous `tag@sha256` back (`git log -p` of `compose.yml`, or the old
`.env` value) and run `update.sh --skip-pull`. The old image may no longer be on the server:
`update.sh` runs `docker image prune -f`, and an image pulled by digest can lose its tag; then
compose pulls it again (needs network). For the app `Dockerfile`, revert the commit and rebuild;
`update.sh` keeps the newest 3 app images.

Check the Caddyfile once on the server before the first start (after install step 2, when
`.env` has `APP_DB_PASSWORD`; `/srv/mars/compose.yml` does not exist before the first
`update.sh`, so take the file of the clone and a dummy `APP_TAG`), with the Caddy image of the
`caddy` service as compose resolves it (the pinned one; by service name, so an override such as
`docker.io/library/caddy:...` is found too):
`cd /srv/mars && IMG=$(APP_TAG=x docker compose -f repo/deploy/vps/compose.yml --project-directory /srv/mars config | awk '/^  caddy:/{f=1;next} f&&/^  [^ ]/{f=0} f&&/^    image:/{print $2}') && docker run --rm -v /srv/mars/repo/deploy/vps/Caddyfile:/etc/caddy/Caddyfile:ro "$IMG" caddy validate --config /etc/caddy/Caddyfile`.

### 2. Update and rollback

```
/srv/mars/repo/deploy/vps/update.sh            # git pull --ff-only (branch master), build, backup, migrate, restart
/srv/mars/repo/deploy/vps/update.sh --skip-pull
```

Each step must succeed before the next; on failure the script names the step, sends a Telegram
message and rolls nothing back. The old app keeps serving until step 6 (migrations run as the
owner role in a one-off container with the new image, then `db-roles.sql` is applied). Old images are kept: the newest 3.
When the pull brings a new commit, `update.sh` re-executes itself (`exec`, `--skip-pull`, once) so
that the new `update.sh` and `lib.sh` run, not the copies bash had already read; the deploy lock is
inherited by the new process, not taken again.

**The web interface and releases.** The Sol Index build lives in `/srv/mars/www/current`, a
relative link to `/srv/mars/www/<tag>/`: the copy of `/app/frontend/dist` taken out of the image
`mars-rover-api:<tag>`. The directory is mounted read-only into BOTH Caddy and the app
(`FRONTEND_DIST_DIR=/srv/www/current`, fixed in `compose.yml`). Caddy serves `/assets/*` and the
top-level files (`favicon.svg`, `robots.txt`, `routes.json`) itself; every page path (`/` and any
other path of the site) goes to the app, which answers `200` with `index.html` for a route listed in
the build's `routes.json` and `404` (same `index.html`) for anything else. `update.sh` copies the
new release into `www/<commit>` in step 3 (nothing changes for visitors, a failure stops the update
before the database is touched), and in step 6 renames the link to it just before the app is
recreated. The rename is atomic and Caddy needs no reload; `index.html` and `/assets` always
come from one directory, so a release cannot leave the site serving assets of another version than
its `index.html`. Step 7 checks the result through Caddy: `index.html` from the app and through
Caddy identical, the asset that `index.html` references answers `200`, and, when the build has a
`routes.json`, `/nope` answers `404` and `/rovers/curiosity/timeline` `200`; a failure warns (log
and Telegram) and does not roll anything back. Directories whose image has been deleted (the
newest 3 images are kept) are removed at the end of the update; the active one never is.
If `www/current/index.html` is missing (nothing published yet, a broken link), Caddy passes
everything to the app, which serves the interface itself from the build it finds at its start (or
the developer page when there is none). The app looks for the build when it STARTS: on a first
install `update.sh` links `current` before it starts the app, so the order is right; after a
`publish-frontend.sh` run, until the app follows a changed link by itself (see "Site 404 release"),
`publish-frontend.sh` recreates it for you (temporary, until AC-8).
A browser that holds an `index.html` of the previous release and asks for one of its old hashed
files after the switch gets the app's 404 for that file until it reloads the page (the same as
before this change: only the running release's files exist).

Rollback of the app (only when the new migrations are backward compatible, otherwise restore
the pre-update backup, "Backups and restore"). **Two steps, both needed**: the app image and the
web interface files of the same tag:

```
cd /srv/mars
docker image ls mars-rover-api                        # pick the previous tag
sed -i 's/^APP_TAG=.*/APP_TAG=<previous-tag>/' .env
/srv/mars/repo/deploy/vps/publish-frontend.sh <previous-tag>   # links the build and recreates the app
docker compose up -d app                                       # (a no-op after the script; explicit for the image tag)
/srv/mars/repo/deploy/vps/weekly-release.sh --skip <bad-commit> # the timer must not release it again
```

The last line matters when the weekly release is enabled: without it the next run would release
the bad commit again ("Weekly release").

Forgetting the `publish-frontend.sh` line is not an outage (the site keeps serving a complete newer
release of the interface, which talks to the older API), but the two then differ; `publish-frontend.sh` without
arguments shows the active release, `curl -s http://127.0.0.1:8000/ | cmp - <(curl -sk --resolve solindex.net:443:127.0.0.1 https://solindex.net/)`
must print nothing.

Changing the Caddyfile alone: edit it in the repository, run `update.sh --skip-pull` (builds
the image again, which is fast from the cache; copies the Caddyfile and reloads Caddy after
`caddy validate`), or by hand
`docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`.

**Site 404 release (unknown site paths answer a real HTTP 404).** The app decides `200` or `404`
for every page path from the build's `routes.json`; Caddy passes page paths to the app and keeps
serving `/assets/*` and top-level files (`routes.json` among them: it only lists public routes, so
it is public, cached for 1 hour like `favicon.svg`). Three parts, in THIS order, each a normal
`update.sh` run of a commit; every step is safe to stop after, and each has its own check and
rollback. (All three in one commit is also safe: `update.sh` links the new build and recreates the
app in step 6, before it reloads Caddy; the visitor sees old Caddy + new app for a few seconds,
which is the state of step 1.) Run the checks on the server as `deploy`.

Where each part lives in git: step 1 is the commit of the backend change (`routes.json` support in
`app/api/frontend.py`) TOGETHER with the `compose.yml` mount and `FRONTEND_DIST_DIR`; step 2 is the
commit whose `frontend/` emits `routes.json`; step 3 is the commit with the new `Caddyfile`. If the
deploy files (mount, Caddyfile) reach the server BEFORE the backend change, the app is still the old
one: it ignores `routes.json`, every page path answers `200` (as before this release), the
`update.sh` step 7 and `smoke.py` 404 checks skip or warn, and nothing breaks. If the new Caddyfile
runs with an app that has no `routes.json` support, all pages are `200` and `/nope` is `200`: the
state before the release.

1. **App.** `/srv/mars/repo/deploy/vps/update.sh`. The app is recreated (Caddy is not). The build
   still has no `routes.json`.
   Check: `cd /srv/mars && docker compose exec app printenv FRONTEND_DIST_DIR` prints
   `/srv/www/current`; `docker compose exec app ls /srv/www/current` shows `index.html`, `assets`
   (the files are `go+rX`, the app runs as uid 10001); `docker compose logs app | grep "Serving the web interface"`;
   `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/nope` prints `200` (no
   `routes.json` yet: the old behaviour, by design); `update.sh` step 7 logs a visible "NOTE: ...
   no routes.json: the 404 checks are skipped" and no warning; `python deploy/smoke.py https://solindex.net`
   passes and reports the 404 check as skipped.
   Rollback: `git revert` the commit (or check out the previous one) and `update.sh --skip-pull`.
2. **Frontend with `routes.json`.** `update.sh` after the commit whose `frontend/dist` has
   `routes.json`. Check, bypassing Caddy: `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/nope`
   prints `404`, `.../rovers/curiosity/timeline` prints `200`, `.../Search` prints `404`; `curl -s
   http://127.0.0.1:8000/nope | cmp - <(curl -s http://127.0.0.1:8000/)` prints nothing (same
   `index.html`); `curl -s https://solindex.net/routes.json` is JSON with `"version": 1`. Through
   Caddy `https://solindex.net/nope` is still `200` here (the old Caddyfile serves `index.html` itself):
   expected until step 3. Step 7 of `update.sh` runs the 404 checks (the file is on disk now) and
   warns "/nope is not 404" while Caddy is still the old one: expected in this staged order, not in
   the single-commit one.
   Rollback: `publish-frontend.sh <previous-tag>` (it also recreates the app, which reads the build
   at its start), or the previous commit and `update.sh --skip-pull`.
   **Before step 3: the client address must be real.** From step 3 on every page navigation reaches
   the app and falls under `RATE_LIMIT_PAGE_CONCURRENT` (16 concurrent requests PER ADDRESS). If the
   app sees the proxy address instead of the visitors (wrong `FORWARDED_ALLOW_IPS`), the whole site
   shares one counter of 16 and visitors get a JSON `429`. Read-only check, on the server as `deploy`:
   `cd /srv/mars && docker compose exec app printenv FORWARDED_ALLOW_IPS` prints `172.28.0.1` (or the
   exact peer address you set), then `curl -s https://api.solindex.net/health >/dev/null` from your
   own machine and `docker compose logs --tail 5 app`: the access log must show YOUR public address,
   not `172.28.0.1` or `127.0.0.1`. If it shows the proxy address, fix `FORWARDED_ALLOW_IPS` first
   ("Decisions", "Checks after a rollout") and do not do step 3. Visitors behind one NAT or one
   company address share the 16 (they count as one address); that is the limit working as designed.
3. **Caddy.** A normal `update.sh` (it pulls the commit with the new `Caddyfile`, then copies it, runs
   `caddy validate` and `caddy reload`; `--skip-pull` would NOT bring it).
   Check from outside: `curl -sI https://solindex.net/nope` `404`, `curl -sI
   https://solindex.net/rovers/curiosity/timeline` `200`, both with `Content-Type: text/html`,
   `Cache-Control: no-cache`, `ETag`, `Content-Encoding: gzip` when you send `Accept-Encoding: gzip`,
   and HSTS, `X-Content-Type-Options`, `Referrer-Policy` and the full `Content-Security-Policy` on both; `curl -sI https://solindex.net/assets/<file from index.html>`
   `200` with `immutable`; `https://api.solindex.net/nope` the same as the site host (the API host
   serves the interface too); `curl -sI https://solindex.net/api/v2/admin/sync/runs` `404`;
   `python deploy/smoke.py --require-site-404 https://solindex.net` passes with the 404 check
   running (it also sends three raw path-traversal probes, `/assets/../../etc/passwd`, `/%2e%2e/%2e%2e/etc/passwd`,
   `/assets/..%2f..%2fetc%2fpasswd`: never file content, and `404` once `routes.json` is published or with the flag). From this step on ALWAYS use `--require-site-404` (also in later routine smoke runs): a
   frontend that stops emitting `routes.json` then fails the check instead of being skipped. The
   Caddy log should show the page requests proxied (`/nope` with `status` 404 from the app).
   Rollback: the previous `Caddyfile` (`git revert`, `update.sh --skip-pull`) or, at once, `cp` the
   old file over `/srv/mars/Caddyfile` and
   `docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`; the site is back on Caddy
   serving `index.html` with `200` for every path.

**The shell when the app is down.** `update.sh` recreates the app (step 6), and the app can crash
or reach the uvicorn ceiling: page navigations then reach nobody. For a page path (GET/HEAD, not
reserved by the app, not `/assets`, no file extension) and a connection error or a 502/503/504 from
Caddy itself, the Caddyfile (`handle_errors`) serves the build's `index.html` from Caddy's own files
with status `503`, `Cache-Control: no-store`, `Retry-After: 5` and the site's security headers
(repeated there, because the site-level `header` rules do not run in the error route). API,
`/docs`, `/health`, `/assets` and file-name paths keep Caddy's empty `502`. NOT covered: a `503` that
uvicorn itself sends above its ceiling is a response of the upstream, not an error in Caddy; visitors
get uvicorn's plain-text `503` then. Stand check (stub upstream, Caddy 2.10): upstream stopped, a
page path gives `503` + the shell, `/api/...`, `/assets/missing.js`, `/health` give `502`; upstream
up, `404` and `200` pass through untouched.

Accepted behaviours: `/index.html` is no longer a `200` once the app has `routes.json` (it is not a
route: `404` with the same page). `@top` in the Caddyfile serves ANY top-level file of the build, so
`frontend/public` must not contain dotfiles or other files that should not be public. What is lost:
the pages are compressed by the app (gzip), no longer by Caddy (zstd): a client that accepts zstd
and gzip gets gzip, a few KB bigger; one that accepts only zstd gets the page uncompressed. The page
paths cost an app connection each (see "Edge limits", "Concurrency"). Until the app follows a
changed `www/current` link by itself (AC-8 of the site 404 spec, backend) `publish-frontend.sh`
recreates the app for you (temporary, marked in the script), and a build published when the app
started without one is seen only after such a restart.

#### Weekly release

`mars-weekly-release.timer` (Wednesday 10:00 UTC, no catch-up after a downtime) runs
`weekly-release.sh`. The manual release (`/release`, `update.sh`) works as before and at any time.

What one run does: `git fetch`; nothing to do when `origin/master` is `APP_TAG`. Otherwise it
checks everything below (including `smoke.py` against the running version), fast-forwards the clone
to exactly the checked commit, runs `update.sh --skip-pull`, then checks `/health` and runs
`smoke.py` (inside the new app image, through Caddy).
A Telegram message reports the commit and the list of changes. If the release fails after the
switch, it does the rollback of this section (`APP_TAG`, `publish-frontend.sh`), reports "ROLLED
BACK" and leaves the unit failed; after the rollback `smoke.py` runs against the previous version,
and if that fails too the message is "ROLLBACK FAILED". A rolled-back commit is not tried again:
its SHA is in `/srv/mars/.weekly-release-skip`, and the runs skip it until `master` moves (or
`/release`). `weekly-release.sh --skip <commit>` writes the same marker by hand; to let the timer
try the commit again, delete the file.

Time limits: `update.sh` 45 min (`WEEKLY_UPDATE_TIMEOUT`, seconds), each smoke test 5 min
(`WEEKLY_SMOKE_TIMEOUT`), the unit 2 h. A run that is stopped (`systemctl stop`, reboot) sends a
message and, if the switch has already happened, rolls back within the unit's 10 min stop
timeout. Whenever the unit fails, `mars-weekly-release-failed.service` sends one more message (the
only one after a SIGKILL: then check `APP_TAG` and `/health` by hand).

It refuses (nothing is released, a message says why):

| Reason | What to do |
|---|---|
| `migrations/`, `alembic.ini`, `deploy/` or `.env.example` changed since `APP_TAG` (also a root `.env.example` only) | `/release`: there may be manual steps |
| a CI job (`Lint, migrations, tests`, `Frontend`, `Docker build`) of that commit is not green or missing, or GitHub does not answer | wait for CI or fix it |
| disk `/` 85 % full or more, or `/health` not `ok` | fix the server first |
| another `update.sh` or publish holds the deploy lock (and they refuse while this runs) | nothing |
| the smoke test already fails on the running version | fix that first |
| the head of `master` was rolled back or marked with `--skip` | a new commit, or `/release` |
| `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` empty (reason in the log only) | fill them in `.env` |
| local changes or untracked files in the clone, `master` does not continue `APP_TAG`, `APP_TAG` is not a commit, its image is gone | `/release` |

The first release that brings these files changes `deploy/`, so it is a manual `/release`.

Enable (once, after that release):

```
sudo install -m 644 /srv/mars/repo/deploy/vps/systemd/mars-weekly-release* /etc/systemd/system/
sudo systemctl daemon-reload
/srv/mars/repo/deploy/vps/weekly-release.sh --dry-run   # as deploy; prints "DECISION: ..."
git -C /srv/mars/repo status --porcelain                # must print nothing
printf '\nWEEKLY_RELEASE=on\n' >> /srv/mars/.env         # or edit the existing line
sudo systemctl enable --now mars-weekly-release.timer
systemctl list-timers mars-weekly-release.timer
sudo systemctl start mars-weekly-release-failed.service # test: a "unit failed" message arrives
```

Pause: set `WEEKLY_RELEASE=off` in `/srv/mars/.env` (or `sudo systemctl disable --now
mars-weekly-release.timer`). Dry run: `--dry-run` changes nothing except `git fetch` and sends no
message; it works while switched off. Run now: `sudo systemctl start mars-weekly-release.service`.
Log: `journalctl -u mars-weekly-release`. Another day or hour: `sudo systemctl edit
mars-weekly-release.timer` with an empty `OnCalendar=` line followed by the new one.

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

### Basemap tiles (route map)

The orbital basemap under the route map is static files: `/tiles/v<N>/<rover>/<z>/<x>/<y>.webp`
(immutable, cached for a year, not compressed) and the layer descriptions `/tiles/<rover>.json`
(`no-cache` + `ETag`, zstd/gzip). Caddy serves them from `/srv/mars/tiles` (compose.yml mounts
`./tiles` read-only at `/srv/tiles`); the app never sees `/tiles/`. They are not in git and not in
the image: the archive `tiles-v<N>.tar` is built on the owner's machine
(`data/basemap/<out-dir>/tiles-v<N>.tar`, e.g. `out-v5` for v5) and published by `deploy/vps/publish-tiles.sh`. Only two URL
shapes are served (the `@tiles` block of the Caddyfile); everything else under `/tiles/`
(listings, `SHA256SUMS`, `..`) is Caddy's own 404, other methods get 405.

**Order against `update.sh`.** `compose.yml` (the `./tiles` mount) and the `Caddyfile` (`@tiles`)
reach the server only through `update.sh`, which also creates `/srv/mars/tiles`. So the release
that contains this change goes first (`/release`, which recreates the Caddy container: a few
seconds without HTTPS), then the tiles are published. Publishing before it works too (the files
land in `/srv/mars/tiles`), but nothing serves them until the release. Later versions need no
release: copy, publish. `update.sh` runs `docker compose up -d caddy`, and Compose recreates a
container whose configuration (here the volumes) changed, so the release that adds the mount
recreates Caddy by itself.

If `/srv/mars/tiles` was created by Docker (root-owned, empty; this happens when a stack starts
before `update.sh` has made the directory), remove it with `rmdir /srv/mars/tiles` (as `deploy`,
who owns `/srv/mars`; it refuses a non-empty directory) and let `update.sh` recreate it as `deploy`.

**Publishing a version** (from Windows, PowerShell; the archive is not secret but large, about
580 MB for both rovers in v5):

```
C:\Windows\System32\OpenSSH\scp.exe data\basemap\out\tiles-v1.tar deploy@api.solindex.net:/srv/mars/incoming/
C:\Windows\System32\OpenSSH\ssh.exe deploy@api.solindex.net "/srv/mars/repo/deploy/vps/publish-tiles.sh v1"
```

(`/srv/mars/incoming` is created by the script; if `scp` complains the directory is missing, run
`ssh ... "mkdir -p /srv/mars/incoming"` once. The repository clone must be up to date: the first
time, after the release above.) The script unpacks to a staging directory, checks `SHA256SUMS`
before anything is switched. It refuses, with the site unchanged: archive entries that are not
plain files or directories (symlinks, hard links, FIFOs, devices), free space below 2 x archive
size + 1 GB (`TILES_RESERVE_MB`), a bad sum or an unlisted file, and any description that does not
fit (`base` must be `v1/<rover>`, `rover` the file name, every rover in `v1/` needs its
`<rover>.json`; all are checked before `v1/` moves, so rovers never end up on different versions).
Then it moves `v1/` into place, replaces `/srv/mars/tiles/<rover>.json` by rename (atomic), keeps
the descriptions inside `v1/.manifests/` (replaced as a whole on every run with an archive), and
does not touch Caddy. A repeated run changes nothing. A version is immutable: if `v1/` exists with
different sums the script refuses; build a new version number. It takes the same lock as
`update.sh` and refuses while an update runs. On success it deletes the archive from
`/srv/mars/incoming/`; `host-check.sh` alerts on a file left there for more than a day.

**Rollback** to the previous version: run the script for the older version WITHOUT its archive
(the directory and the saved descriptions are still there while the version is not pruned):

```
ssh deploy@api.solindex.net "/srv/mars/repo/deploy/vps/publish-tiles.sh v1"
```

Browsers hold the old descriptions only until they revalidate (`no-cache`), and tiles of both
versions live at different URLs, so nothing is stale.

**Large archives (hundreds of MB).** Windows OpenSSH has `scp` only (no `rsync`), so use `scp` as
above. An interrupted copy is simply repeated from the start: the script deletes the archive from
`/srv/mars/incoming/` only after a successful publish, and a half-copied file is rejected (bad
tar or sums) with the site unchanged. Before publishing, compare the hashes:

```
Get-FileHash -Algorithm SHA256 data\basemap\out\tiles-v2.tar
C:\Windows\System32\OpenSSH\ssh.exe deploy@api.solindex.net "sha256sum /srv/mars/incoming/tiles-v2.tar"
```

Run `publish-tiles.sh v2` only when the two values are equal (case aside).

**Cleanup.** `publish-tiles.sh v<N> --prune` removes every version directory except: the published
one; every version that any description (`/tiles/*.json`) points to now; and, for each layer in
`tiles/.history/<layer>`, its current version and its rollback target (exactly the version
`--rollback <layer>` would pick: the latest earlier one whose tiles and saved description are still
on disk). So publishing v2 with `--prune` while v1 is live keeps v1 (the rollback target of the
rovers); publishing a rover version or repeating a publish never takes away the rollback target of
another layer (`mars` v3 survives `--prune` of a rover v5 and of a repeated `mars` v4). v1 is
removed by a later publish with `--prune` once it is neither published nor a rollback target (after
the rovers move to v5, `publish-tiles.sh v5 --prune` keeps v5, v2 and both `mars` versions and
deletes v1). To free
a version earlier, accept losing the rollback and delete it by hand: `rm -rf /srv/mars/tiles/v1`.
`publish-tiles.sh` writes the size of `tiles/` to `tiles/.size_mb` after each publish. `host-check.sh`
reads that file (it does not walk the million files every 5 minutes; once a day it refreshes it with
`du` after the alert logic, under `timeout 90`) and raises an alert when it exceeds `TILES_MAX_MB`
(40960 MB: two versions of the global layer `mars`, 7-9 GB each, plus the rovers and headroom; override it
in the environment of the check), or when fewer than `INODE_FREE_MIN_PCT` (50) percent of the inodes of
that volume are free. Tools needed on the server: `python3` (stock on Ubuntu; `bootstrap.sh` installs
it; the script parses the descriptions with `python3 -I`).

**Checks** (from outside; `<z>/<x>/<y>` of an existing tile from `v1/SHA256SUMS`): tile `200`,
`content-type: image/webp`, `cache-control: public, max-age=31536000, immutable`, no
`content-encoding`; `curl -sI -H 'Accept-Encoding: gzip' https://api.solindex.net/tiles/curiosity.json`
`200`, `application/json`, `cache-control: no-cache`, `etag`, `content-encoding` (for bodies over
512 bytes); `/tiles/`, `/tiles/v1/`, a missing tile `404` with `content-type: text/plain` (not
`text/html`); `curl --path-as-is -s -o /dev/null -w '%{http_code}\n' 'https://api.solindex.net/tiles/%2e%2e/'`
does not serve a file from `/srv/tiles` (Caddy normalises the path and the app answers, so the code may
be `200` with the index page: check that the response has no `content-type: image/webp` and is not
tiles JSON); `curl -s -o /dev/null -w '%{http_code}\n' -X POST https://api.solindex.net/tiles/curiosity.json` `405`; every `/tiles/*`
answer carries `content-security-policy: default-src 'none'; frame-ancestors 'none'`.

### Global basemap (layer `mars`, parts, rollback)

The global Mars basemap (docs/proposals/global-basemap-a.md) is one more layer in the same tile
tree: `/tiles/mars.json` (description, `"format": 2`, field `"layer": "mars"`) and
`/tiles/v<N>/mars/<z>/<x>/<y>.webp`. Caddy needs no change: the `@tiles` patterns take any layer
name `[a-z]+`, so `mars` is served with the same headers as a rover (tiles `immutable`, not
compressed; description `no-cache` + `ETag`, zstd/gzip; everything else 404, other methods 405).
The version holds ONLY the layer `mars`: the rover versions (`v1`, `v2`, ...) and their
descriptions are not touched, and `--prune` keeps every version that any description
(`/tiles/*.json`) points to and each layer's rollback target. Version numbers are shared by all layers (v1, v2 and v5 are rover versions, v3 and v4 are `mars`),
so `v<N>` below is the number of the `mars` version being published. Size on the server: ~690
thousand files, 7-9 GB per version (v4: parts 6.76 GiB, 7.6 GiB unpacked); two versions side by
side during a replacement fit under `TILES_MAX_MB` = 40960 (`host-check.sh`).

**Order of a release that brings new tiles** (the tiles first, the code second):

1. Check the space, upload and publish the `mars` version (`publish-tiles.sh v<N> --layer mars
   --parts`), then the rover version (`publish-tiles.sh v<N>`), without `--prune`: the previous
   versions are the rollback targets.
2. Run the checks below.
3. Release the code (`/release`).

Rollback: `publish-tiles.sh --rollback mars`, `--rollback curiosity`, `--rollback perseverance`
(one layer at a time, instant, no upload). The description format is the same, so the layers and
the code are rolled back independently. To publish the version again after a rollback, run the same
publish command: the unpacked version is still on disk, so with no parts (archive) in `incoming/`
the script only switches the descriptions back.

**Before an upload** (one command each, as `deploy`):

```
df -h /srv/mars; df -i /srv/mars        # free space > 3 x upload + 1 GiB (about 22 GiB for v4); inodes: >= 50 % free (IFree% in df -i)
```

Before it unpacks, `publish-tiles.sh` requires more free space than 2 x the upload + 1 GiB
(`TILES_RESERVE_MB`) and enough inodes, and refuses otherwise. At that moment the parts already sit
in `incoming/`, so before the upload the volume needs more than 3 x the upload + 1 GiB:

| Upload | Size | Free at publish time | Free before the upload | `--check-space` |
| --- | --- | --- | --- | --- |
| `mars` v4 (parts) | 6.76 GiB | > 14.5 GiB | > 21.3 GiB | `7` |
| rovers v5 (`tiles-v5.tar`) | 581 MB (0.54 GiB) | > 2.1 GiB | > 2.6 GiB | `1` |

`publish-tiles.sh --check-space <GB>` runs BEFORE the upload (read-only, no lock), so a full disk
is found at the start and not after hours of copying. It takes the real upload size in whole
gigabytes, rounded up (`7` for v4), and requires 3 x that + `TILES_RESERVE_MB` (parts in
`incoming/`, the unpacked copy and the publish margin), minus the archives already in `incoming/`,
plus about 800 thousand free inodes. Put it in the same ssh command as the transfer (below). The peak use measured for
v4 was 14.5 GiB above the state before the upload; 7.6 GiB stay after publishing.

**Upload in parts.** `scripts/global_basemap_build.py` writes
`tiles-v<N>-mars-01.tar` ... `-NN.tar` (~1 GB each; plain slices of one tree `tiles/mars.json`, `tiles/v<N>/SHA256SUMS`,
`tiles/v<N>/mars/...`, in any split, no path in two parts) and `MANIFEST.sha256`
(`sha256sum tiles-v<N>-mars-*.tar`) in `data/basemap/global/<out-dir>/parts/` (`out4` for v4). Copy all of them to
`/srv/mars/incoming/`. Windows OpenSSH has no `rsync`: use it from WSL (`rsync` over ssh, resumable)
or fall back to `scp` per part:

```
# WSL (rsync resumes an interrupted part: --partial keeps the half-copied file)
# --rsync-path runs the space check on the server first; rsync does not start when it fails
rsync -av --partial --progress -e ssh --rsync-path='/srv/mars/repo/deploy/vps/publish-tiles.sh --check-space 7 && rsync' /mnt/c/.../data/basemap/global/out<N>/parts/ deploy@api.solindex.net:/srv/mars/incoming/
# Without rsync: check the space, then scp the parts one by one (and MANIFEST.sha256); after an interruption repeat only the broken part
C:\Windows\System32\OpenSSH\ssh.exe deploy@api.solindex.net "/srv/mars/repo/deploy/vps/publish-tiles.sh --check-space 7" && C:\Windows\System32\OpenSSH\scp.exe data\basemap\global\out<N>\parts\tiles-v<N>-mars-07.tar deploy@api.solindex.net:/srv/mars/incoming/
```

Repeat the same command after an interruption: `rsync` continues the part, and a part that is
still wrong is found by the sum check below. Check the upload on the server before publishing (a
failure prints the bad part):

```
ssh deploy@api.solindex.net "cd /srv/mars/incoming && sha256sum --quiet -c MANIFEST.sha256 && ls tiles-v<N>-mars-*.tar | wc -l"
```

Parts older than a day raise the `host-check.sh` alert for `incoming/`: if the upload takes longer,
expect it (or `touch` the files).

**Publish** (not interactive; reads every part and every unpacked file for the checks, so allow
tens of minutes; on the rehearsal stand v4 took 13 minutes, 11 of them in `SHA256SUMS`):

```
ssh deploy@api.solindex.net "/srv/mars/repo/deploy/vps/publish-tiles.sh v<N> --layer mars --parts"
```

Before it unpacks anything the script refuses (the site and `mars.json` stay as they were): a part
whose sum differs from `MANIFEST.sha256`, a part listed but missing, a part present but not listed,
a gap in the numbering, a path that sits in two parts, entries that are not plain files or
directories (one `tar -tv` listing per part decides), too little space or too few inodes. After
unpacking, `SHA256SUMS` of the version is checked as a list first: every line must be
`<sha256>  <layer>/<z>/<x>/<y>.webp` (a path like `/etc/hostname` or `../x` is refused) and the
files in `v<N>/` must be exactly the listed ones (a stray file, a FIFO, a missing file: refused);
only then `sha256sum -c` reads the files. Then the descriptions, parsed as JSON (`"format": 2` ->
`"layer"` must be `mars`, `"base"` must be `v<N>/mars`; a key given twice, such as two `"base"`, is
refused because a browser would take the last one). The heavy steps (`tar`, `sha256sum`, `find`,
`du`, `rm -rf`) run under `ionice -c3 nice -n 19`, so Postgres on the same volume keeps its I/O
(the idle class helps only with an I/O scheduler that honours it, e.g. `bfq`; check with
`cat /sys/block/<disk>/queue/scheduler`; with `none` or `mq-deadline` only `nice` works). Only then
`v<N>/` moves into place and `mars.json` is replaced by rename. The parts and `MANIFEST.sha256` are
deleted on success. Add `--prune` to delete old versions that no description points to (each layer's
rollback target stays, see "Cleanup"). It ends with the inode check:
a warning when less than half of the inodes are free (`INODE_FREE_MIN_PCT`).

**Checks after publishing** (from outside; `<z>/<x>/<y>` of an existing tile from `v<N>/SHA256SUMS`):

```
curl -sI -H 'Accept-Encoding: zstd, gzip' https://api.solindex.net/tiles/mars.json    # 200, cache-control: no-cache, etag, content-encoding
curl -sI https://api.solindex.net/tiles/v<N>/mars/8/<x>/<y>.webp                     # 200, image/webp, immutable, no content-encoding
curl -sI https://api.solindex.net/tiles/v<N>/mars/8/0/0.webp                         # 404 if that tile does not exist
curl -sI https://api.solindex.net/tiles/curiosity.json; curl -sI https://api.solindex.net/tiles/v<R>/curiosity/<z>/<x>/<y>.webp   # rovers still 200 (R: their version)
df -i /srv/mars                                                                       # IFree% >= 50
/srv/mars/repo/deploy/vps/host-check.sh                                               # no tiles / inodes problem
```

Browsers hold the old `mars.json` only until they revalidate (`no-cache`).

**Rollback of one layer.** `publish-tiles.sh --rollback mars` switches only `mars.json` to the
previous version of that layer (kept in `tiles/.history/mars`; its tiles and saved description must
still be on disk, i.e. not pruned). Nothing else changes: rover descriptions and tiles are not
touched. `--rollback mars v<N>` names the target; running it again goes back. If `mars` has no
earlier version the script refuses; `--rollback mars --unpublish` then deletes `mars.json` (the
layer answers 404 and the web interface shows the rover layer only; the tiles stay on disk until
deleted by hand: `rm -rf /srv/mars/tiles/v<N>`). Check with `curl -sI .../tiles/mars.json`.

**Load check before the public release of `mars`.** The tiles are served by Caddy from the same disk
and CPU as Postgres and the app, and `/tiles/` has no request rate limit (see below). One map view
fetches dozens to hundreds of tiles; a crawler or many viewers can multiply that. Measure on the
server BEFORE the web interface starts offering the layer (`mars.json` is the switch: keep it
unpublished, or `--rollback mars --unpublish` it, while measuring; the tiles are reachable by their
URLs either way):

1. Baseline: `curl -s -o /dev/null -w '%{time_total}\n' http://127.0.0.1:8000/health` ten times (note
   the median and the worst), and `iostat -x 5 3` (`await`, `%util` of the data disk; package `sysstat`).
2. Load: from the server itself, request random existing tiles for a few minutes over 6 parallel
   connections, like a browser: take the paths with
   `shuf -n 3000 <(sed -E 's/^.{66}//' /srv/mars/tiles/v<N>/SHA256SUMS)` and feed them to
   `xargs -P 6 -I{} curl -sk -o /dev/null -w '%{http_code} %{time_total}\n' --resolve api.solindex.net:443:127.0.0.1 https://api.solindex.net/tiles/v<N>/{}`
   (random paths defeat the page cache, the worst case; repeat once with the cache warm).
3. During the load, in a second session: the `/health` loop from step 1, `iostat -x 5`, and
   `docker compose logs --tail 20 app` for slow requests.
4. **Stop criteria** (any one): the median `/health` time more than doubles or the worst exceeds 1 s;
   `await` of the data disk over 50 ms for a minute or `%util` over 90 % while the load runs; any
   `5xx` or a Postgres error in the logs; the `host-check.sh` alert fires. If it stops: do not
   publish (or unpublish) `mars`, and write down the numbers.
5. What to do when the disk or CPU does not hold: limit `/tiles/v*` in `limits.sh` (a per-address
   request or bandwidth limit for that path, next to the connection limits), or put a CDN in front
   of `/tiles/` (the tiles are immutable and cacheable for a year, so a CDN takes nearly all the
   load). Both are a separate task with its own rehearsal, not part of the publish.

**Edge limits and HTTP/2.** The public TLS listener offers HTTP/1.1 only (Caddyfile, `h1_only`), so a
map view loads its tiles over up to 6 keep-alive connections per browser, not over one HTTP/2
connection. The nftables limits (`limits.sh`: 500 open connections per IPv4 address, 100 new
connections per second with a burst of 300) count connections, not requests, and Caddy has no
request rate limit on `/tiles/` (the app's limiter sits behind the reverse proxy and never sees it).
A stand test with 300 consecutive tile requests over one keep-alive connection returned 300 x 200.
To repeat it against the server: `curl --http1.1 -s -o /dev/null -w '%{http_code}\n' $(for i in $(seq 300); do printf 'https://api.solindex.net/tiles/v<N>/mars/8/<x>/<y>.webp '; done) | sort | uniq -c`
(one `curl` reuses the connection): expect `300 200`, no 429, no reset.

### 6. Checks after a rollout

Run once after the first install (the "rehearsal") and after any Caddyfile or compose change.
From a machine outside the server, repeated for IPv4 and IPv6 (`curl -4`, `curl -6`) where the
machine has both.

| Check | Command | Expected |
|---|---|---|
| Real client IP | `curl -4 -s https://api.solindex.net/health`, then on the server `docker compose logs --tail 5 app` | the access log shows your public address (not `172.28.0.1`, not `127.0.0.1`); same for `curl -6` and for the Caddy log field `request.remote_ip`. If it shows the gateway, the peer is not trusted: see "Decisions", `FORWARDED_ALLOW_IPS` |
| Forged `X-Forwarded-For` | `curl -s -H 'X-Forwarded-For: 6.6.6.6' https://api.solindex.net/health`, then the logs | still your address, never `6.6.6.6` |
| Rate limit | `for i in $(seq 1 70); do curl -s -o /dev/null -w '%{http_code}\n' https://api.solindex.net/api/v2/rovers; done \| sort \| uniq -c` | about 60 x `200`, then `429` (with `Retry-After`). Then check from a second address (mobile network) that it is NOT limited: a limit shared by all clients means the proxy address is counted |
| HSTS and headers | `curl -sI https://api.solindex.net/health` and `curl -sI https://solindex.net/` | `strict-transport-security: max-age=31536000`, `x-content-type-options: nosniff`, `referrer-policy`; `/health` has `content-security-policy: default-src 'none'; frame-ancestors 'none'`; `/` has the enforced full `content-security-policy` (row "Enforced CSP of the web interface"); no `Server`, no `Via` |
| Enforced CSP of the web interface | `curl -sI https://solindex.net/` and `curl -sI https://api.solindex.net/rovers/curiosity` | one `content-security-policy` header with the full policy (`default-src 'self'; script-src 'self' 'sha256-...' 'wasm-unsafe-eval'; ...; frame-ancestors 'none'`) with `img-src 'self' data: blob: https://api.solindex.net https://mars.nasa.gov https://mars.jpl.nasa.gov https://planetarydata.jpl.nasa.gov` (no `*.nasa.gov`) and `style-src 'self' 'unsafe-inline'`, and no `content-security-policy-report-only`; `/api/*` still `default-src 'none'; frame-ancestors 'none'` |
| No client address in Caddy runtime/error entries | `docker compose logs --since 10m caddy \| grep -E 'reverse_proxy\|http.log.error' \| grep -cE 'remote_ip\|client_ip\|remote_port'` (after a reload; older lines still carry them) | `0`. The access log (entries with `"msg":"handled request"`) is unchanged and still has `request.remote_ip` |
| Unknown Host | `curl -sk --resolve evil.example:443:<VPS_IP> https://evil.example/ -o /dev/null -w '%{http_code}\n'`; `curl -sk https://<VPS_IP>/ -o /dev/null -w '%{http_code}\n'` (fails in the TLS handshake); `curl -s -H 'Host: evil.example' http://<VPS_IP>/ -o /dev/null -w '%{http_code}\n'`; `curl -sk --resolve solindex.net:443:<VPS_IP> -H 'Host: evil.example' https://solindex.net/ -o /dev/null -w '%{http_code}\n'` | `000` (connection closed, curl exit 52 or a handshake error), `000` (handshake error, curl exit 35), `000`, `421`; never `200` |
| Real hosts still work | `curl -sI http://api.solindex.net/health` and `curl -sI http://solindex.net/`, then `curl -sI https://api.solindex.net/health` | `308` to `https://...`, then `200`; no new certificate is requested (`docker compose logs caddy \| grep -i obtain` shows nothing new) |
| Docs only on the API host | `curl -sI https://solindex.net/docs`, `.../redoc`, `.../openapi.json`; then `curl -sI https://api.solindex.net/docs` | `302` with `location: https://api.solindex.net/...`; `200` with a `content-security-policy` that names `cdn.jsdelivr.net`. Open `https://api.solindex.net/docs` and `/redoc` in a browser: both render and "Try it out" works (a blank page means the policy blocks something: the console names it; `Caddyfile`, blocks `@csp_docs`/`@csp_redoc`) |
| One compression layer | `curl -sI -H 'Accept-Encoding: gzip' https://api.solindex.net/api/v1/rovers` | a single `content-encoding: gzip` (from the app) |
| Web interface: assets from Caddy, pages from the app | `curl -sI -H 'Accept-Encoding: gzip' https://solindex.net/assets/<file>.js` (name from `docker compose exec caddy ls /srv/www/current/assets`), `curl -sI https://solindex.net/rovers/curiosity/timeline`, `curl -sI https://solindex.net/nope` (`404` once the build has `routes.json`), `curl -sI https://solindex.net/favicon.svg`; `docker compose logs --tail 5 app` after them | assets: `cache-control: public, max-age=31536000, immutable`, `content-encoding: gzip` (or `zstd`), `content-type: text/javascript; charset=utf-8`; `/sol/100` (not a route: since the site 404 release a `404`; use `/rovers/curiosity/timeline` for a `200`): `content-type: text/html; charset=utf-8`, `cache-control: no-cache`, an `etag` (a second request with `If-None-Match` gets `304`), plus the CSP headers of "Content-Security-Policy"; `favicon.svg`: `max-age=3600`. The asset and `favicon.svg` requests do not appear in the app log; the page requests do (the app answers them, gzip, no zstd) |
| Web interface: app routes untouched | `curl -s -o /dev/null -w '%{http_code}\n' https://solindex.net/api/v2/nope`, `.../assets/nope.js`, `.../assets/`, `https://api.solindex.net/developers`, `.../llms.txt`, `.../health` | the app's answers (JSON `404` for the first three, `200` for the rest: they do appear in the app log) |
| Active release | `readlink /srv/mars/www/current`; `curl -s http://127.0.0.1:8000/ \| cmp - <(curl -sk --resolve solindex.net:443:127.0.0.1 https://solindex.net/)` | the tag of `APP_TAG` in `.env`; `cmp` prints nothing (the page from the app and through Caddy is the same `index.html`) |
| HTTP/1.1 only | `curl -sI --http1.1 https://api.solindex.net/health \| head -1`; `curl -sIv --http2 https://api.solindex.net/health 2>&1 \| grep -i -E 'ALPN|HTTP/'` (a curl built with HTTP/2) | `HTTP/1.1 200`; ALPN `http/1.1` (the client offers h2, the server picks http/1.1), response `HTTP/1.1`. `openssl s_client -alpn h2 -connect api.solindex.net:443 </dev/null 2>&1 \| grep -i -E 'ALPN\|alert'` shows no accepted protocol / a `no application protocol` alert |
| No h2c on port 80 | `printf 'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n' \| nc -w 3 api.solindex.net 80 \| head -c 20 \| xxd` | no bytes come back (HTTP/2 `SETTINGS` bytes `00 00 .. 04` mean `servers :80 { protocols h1 }` is missing) |
| Client address and TLS state intact | `curl -s https://api.solindex.net/health`, then `docker compose logs --tail 2 caddy` and `docker compose logs --tail 2 app` | the Caddy access entry has `"tls":{"version":772,...,"server_name":"api.solindex.net"}` (not `version:0`, not an empty `server_name`) and your address; the app log shows the same address. `version:0` means h1-only mode (`protocols h1`) crept in: revert |
| Long URL | `curl -s -o /dev/null -w '%{http_code}\n' "https://api.solindex.net/x?$(head -c 5000 /dev/zero \| tr '\0' a)"` | `414` |
| Big header / body | `curl -s -o /dev/null -w '%{http_code}\n' -H "X-Big: $(head -c 30000 /dev/zero \| tr '\0' a)" https://api.solindex.net/` and a `POST` of 100 KB | `431` and `413` |
| `www` redirect | `curl -sI 'https://www.solindex.net/foo?a=1'` | `301`, `location: https://solindex.net/foo?a=1` |
| HTTP -> HTTPS | `curl -sI http://api.solindex.net/health` | `308` to `https://...` |
| Admin closed | `curl -s -o /dev/null -w '%{http_code}\n' https://api.solindex.net/api/v2/admin/sync/runs` (also `//api/v2/ADMIN/...`) | `404`; through the tunnel with the token `200` |
| Redirect scheme | `curl -sI https://api.solindex.net/api/v1/rovers/curiosity` | `307`, `Location` starts with `https://api.solindex.net/` |
| No access log for key and account paths | `curl -s -o /dev/null -X POST -H 'Content-Type: application/json' -d '{}' https://api.solindex.net/api/v2/keys/requests` (any answer, also `4xx`), then `curl -s -o /dev/null https://api.solindex.net/health`, then `docker compose logs --tail 5 caddy` | the `/health` request has an access entry; the `POST /api/v2/keys/requests` one has none (nor `/api/v2/account...`); the app log shows `-` instead of the client address for it. A line with the key path means `log_skip @no_access_log` in the Caddyfile is not in effect |
| Admin token not logged | `curl -s -o /dev/null -H 'X-Admin-Token: probe-token-1234567' https://api.solindex.net/api/v2/admin/x`, then `docker compose logs --tail 3 caddy \| grep -c probe-token` | `0` |
| API key not logged (app down) | `docker compose stop app`, `curl -s -o /dev/null 'https://api.solindex.net/api/v2/rovers/?api_key=si_probe0123456789'`, `docker compose start app` | `502`; the Caddy error log and access log show `api_key=REDACTED` |
| API key not logged (query) | `curl -s -o /dev/null 'https://api.solindex.net/api/v2/rovers/?api_key=si_probe0123456789'` (trailing slash: the app redirects, `Location` carries the query) | `Location` in the log has `api_key=REDACTED` |
| API key not logged (`www`) | `curl -sI 'https://www.solindex.net/api/v2/rovers?api_key=si_probe0123456789'` | `301`; then `docker logs caddy 2>&1 \| grep -c si_` prints `0` (run it after all three checks; also with `API_KEY=` in upper case) |
| Database role | `docker compose exec app python -c "import os;print(os.environ['DATABASE_URL'].split(':')[1])"` and `docker compose exec db psql -U mars -d mars -c '\du mars_app'` | `//mars_app`; not superuser, no create role/db; the app container has no owner password (`env \| grep -i owner` is empty) |
| Read-only containers | `docker compose logs --tail 100 app \| grep -i 'read-only'`; `docker compose ps` | no `Read-only file system` errors, all healthy. If the app needs another path, add a tmpfs/volume in `compose.yml` |
| Ports | `ss -tlnp` on the server | 8000 on `127.0.0.1` only, nothing on 5432; Docker port publishing bypasses `ufw`, so this check matters |
| Certificate | `curl -vI https://solindex.net 2>&1 \| grep -i issuer` | Let's Encrypt, valid for `solindex.net`, `api.solindex.net`, `www.solindex.net` |
| Smoke test | `uv run python deploy/smoke.py https://api.solindex.net` (and once against `https://solindex.net`) | all pass (`/llms.txt` contains the base URL; `/openapi.json` has no `admin`; the admin path answers `404`) |
| Page limiter sees real clients | `docker compose logs --tail 20 app` after a few requests to `/openapi.json` from your own address; `docker compose exec app printenv FORWARDED_ALLOW_IPS` | the app log shows real client addresses. With a wrong `FORWARDED_ALLOW_IPS` every request seems to come from the proxy and the page limiter (`RATE_LIMIT_PAGE_CONCURRENT`, 16) becomes ONE counter for the whole site: do not rely on it until this row is right |
| Smoke test on both hosts | `uv run python deploy/smoke.py https://api.solindex.net` and `uv run python deploy/smoke.py https://solindex.net` | both pass: the static handler answers on the site host and on the API host, the app routes on both |
| Concurrency ceiling | `docker compose exec app printenv UVICORN_LIMIT_CONCURRENCY` (not `env`: it prints secrets) | `384` (or the value set in `.env`); Caddy sets no cap of its own (no `max_conns_per_host` in the `Caddyfile`) |
| Edge limits | "Edge limits" below | `limits.sh status` shows the table, counters at 0 |

The Caddyfile was exercised locally against a stub upstream (admin `404` in four spellings,
`414` at 5000 characters and `200` at 4000, `431`, `413`, forged `X-Forwarded-For` replaced,
no `Server`/`Via`, no `content-encoding` on the app's answers; the web interface files from a
mounted build, a slow-read attack on them); real addresses, certificates and the peer address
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
  Recommendation (not applied, the owner decides): protect the private key with a passphrase,
  or move it to a hardware key (`ssh-keygen -t ed25519-sk`, needs a FIDO2 token and OpenSSH on
  both sides; `bootstrap.sh` would then install that public key). A password for `sudo`
  (replacing `NOPASSWD: ALL`) adds little while the account is in the `docker` group, which is
  root already, so the key is what counts: keep it on as few machines as possible.
- DNS has no wildcard (removed 2026-11-23): only the apex, `api` and `www` resolve. A future
  subdomain needs its own A/AAAA record and a Caddy site block.
- HSTS is one year (`max-age=31536000`, raised on 2026-11-22). TODO: `includeSubDomains`/`preload`
  only when all subdomains are on HTTPS.
- Caddy and the containers run with the default Docker isolation (no user namespaces, no
  seccomp tuning); the images are pinned by digest ("Pin images").

### 8. Incidents (quick reference)

| Symptom | First look | Notes |
|---|---|---|
| Telegram "container X is ..." | `docker compose ps`, `docker compose logs --tail 200 X` | restart only after the cause is read: `docker compose up -d X` |
| Disk >= 85% | `df -h /`, `docker system df`, `du -sh /srv/mars/backups`, size of volume `mars_mer_images` | the MER image cache can be deleted at any time; old images: `docker image prune -a` (keeps the running one) |
| Certificate or HTTPS fails | `docker compose logs --tail 100 caddy` | DNS must still point here and TCP 80/443 must be open in the panel and `ufw` |
| Backup is stale | `systemctl status mars-backup.service`, `journalctl -u mars-backup -n 50`, `tail backups/backup.log` | run `backup.sh` by hand after fixing the cause |
| Wrong client IPs (everyone limited together) | app access log | fix `FORWARDED_ALLOW_IPS` to the peer address seen there |
| Clients get `503 Service Unavailable` as plain text; `docker compose logs app` shows "Exceeded concurrency limit" | `docker compose logs --tail 200 app`; `docker compose exec db psql -U mars -d mars -c "SELECT state, count(*) FROM pg_stat_activity GROUP BY 1"`; `ss -tn state established '( sport = :443 )' \| awk '{print $4}' \| sort \| uniq -c \| sort -rn \| head` | uvicorn's ceiling (`UVICORN_LIMIT_CONCURRENCY`) is reached: slow readers or a flood. Find the source address in the Caddy log; `limits.sh status` shows whether the nftables counters rise. `host-check.sh` alerts (it reads `/health` on 127.0.0.1:8000); the Docker health check stays green on purpose. Raising the ceiling does not help against a flood |
| A visitor reports that the site does not load, others are fine | `sudo bash /srv/mars/repo/deploy/vps/limits.sh status`: a rising `counter` in a rule named `conn ...` or `rate ...` | nftables limits (one address or `/48` over its budget, often a shared NAT). Proof: the same visitor on mobile data works. Relief: raise the number (`CONN_MAX_V4=400 limits.sh apply`) or `limits.sh remove` while investigating |
| Telegram "container umami ..." / "umami /api/heartbeat ..." | `docker compose --profile analytics ps -a umami`, `docker compose logs --tail 200 umami` | only statistics are lost, the site is fine. Most likely the database (`docker compose ps db`) or a bad `UMAMI_APP_SECRET`/`UMAMI_DB_PASSWORD` after an edit of `.env`. Restart: `docker compose --profile analytics up -d umami`. Section 12 |
| Telegram "database umami is ... MB" | `docker compose exec db psql -U mars -d postgres -Atc "select pg_size_pretty(pg_database_size('umami'))"`, `docker compose --profile analytics ps -a umami`, `docker compose logs caddy \| grep _s/api/send` | a flood of events (or a retention job that stopped) fills the shared database volume. From `UMAMI_DB_STOP_GB` the guard has stopped Umami itself. Recovery in section 12, "Disk guard" |
| `/sitemap.xml` answers `404` or `robots.txt` has no `Sitemap` line | `docker compose exec app printenv SITE_BASE_URL` | empty or old `compose.yml`: run `update.sh --skip-pull`; a value with a path or a wrong scheme stops the app at start. `503` on the sitemaps means the database did not answer |
| App log: `permission denied for ...` | `docker compose logs --tail 100 app` | the restricted role lacks a grant: run `update.sh --skip-pull` (re-applies `db-roles.sql`); if it persists, the new code needs owner rights: a code or `db-roles.sql` change, not the owner password |

### 9. Edge limits

The application limits requests per IP only on `/api/v1`, `/mars-photos/api/v1` and `/api/v2`.
Three further layers cover the rest. None of them stops a volume DDoS (see the end of this
section).

| Layer | Covers | Where |
|---|---|---|
| Caddy | slow or oversized requests: header 10 s, body 30 s, URL 4096 characters, headers 16 KB, body 64 KB; `/assets/*` and the top-level files (`favicon.svg`, `routes.json`) are served by Caddy itself and never use an app connection; page navigations (`/` and every other page path) do, and are limited per address by `RATE_LIMIT_PAGE_CONCURRENT` (16) | `Caddyfile` |
| nftables (`limits.sh`) | per client: open connections and new connections per second on TCP 80/443, for every path including the web interface, `/assets`, `/docs`, `/health` | the kernel, before Caddy |
| uvicorn ceiling | safety net for callers that bypass Caddy | `UVICORN_LIMIT_CONCURRENCY` |

**Concurrency: no cap in Caddy; the web interface assets never reach the app (the pages do, since the site 404 release).** Each request in
flight is one connection from Caddy to the app. A cap on those connections
(`max_conns_per_host`) was tried and removed: a stand test (2026-11-26, Caddy 2.10 with this
Caddyfile and a stub upstream) showed (while HTTP/2 was still on) that ONE HTTP/2 connection with 200 streams, a receive
window of 0 and response bodies above 32 KB held all 96 upstream slots until Caddy's write
timeout (2 minutes), and every other visitor timed out for those 2 minutes. Without the cap the
same client occupied 200 of the 384 uvicorn slots and two such connections reached the ceiling
(everybody gets 503, but only until they let go: nothing is queued). The cause is a path with no
per-client limit: the application limits requests per IP and in flight only on its API prefixes,
and the web interface (pages, `/assets/*`) had none. So the assets are no longer served by the
app: Caddy serves those files itself ("Update and rollback", the `@static` block of the
Caddyfile), where a slow reader costs a socket and a buffer in Caddy, not an app slot. The same
attack on the 1 MB model-viewer bundle (200 streams, window 0, 15 s) left the app untouched
(`in_flight` 0 in the stub's counter) and `/api/small`, `/` and an asset answered in about
35 ms during it.

Since the site 404 release the pages (`index.html`, a few KB; `/` and every other page path) come
from the app again, because only the app knows the route list and can answer a real 404. They
take an app connection like any other non-API path, with these limits: `RATE_LIMIT_PAGE_CONCURRENT`
(16 per address, the same as `/docs`), `keepalive off` to the app, the nftables connection limits,
and the uvicorn ceiling (384). A page is small and gzip-compressed by the app, so it fits into the
socket buffers and finishes at once even for a client that never reads; the attacks above used
answers of 100 KB to 1 MB (assets, now Caddy's). Not measured with the real application: repeat the
"slow reader" stand against `/` after the release if the numbers matter.

**Keep-alive to the app is off** (`keepalive off` in the `reverse_proxy` transport). A second
stand test (2026-11-27: 3 connections x 200 streams, window 0, 195 KB answers on a non-API
path, repeated every 4 s) showed that with `keepalive 4s` the app finishes each response at once
(it fits into the kernel buffers), but Caddy, which does not read the body, keeps the upstream
connection; uvicorn counts it against `--limit-concurrency` until its own 5 s keep-alive ends.
383 connections were held and every other visitor got 503, wave after wave; the application's
per-request limiter cannot see this. With `keepalive off` Caddy sends `Connection: close`,
uvicorn closes the connection right after writing, all 1800 attack requests were served and
visitors got 200 in every wave. Cost: one loopback TCP connect per request. Nothing else in
the transport relies on keep-alive (`dial_timeout` and `response_header_timeout` are per request).

`UVICORN_LIMIT_CONCURRENCY` (default 384) is the ceiling for everything that does reach the
app, and the safety net for callers that bypass Caddy (127.0.0.1:8000, the SSH tunnel). It
counts open connections as well as requests. Above it uvicorn answers every request, `/health` included, with `503 Service
Unavailable`, plain text, `Connection: close`, before the application runs (no `Retry-After`,
no CORS headers, not counted by the rate limiter); the log line is `Exceeded concurrency
limit`. The Docker `HEALTHCHECK` is kept tolerant of exactly that answer: it is harmless and
protects against a pointless "unhealthy" if the ceiling is ever reached by a local flood;
`host-check.sh` and the external monitor still see the 503 and alert. Change it with
`UVICORN_LIMIT_CONCURRENCY=<n>` in `.env`, `docker compose up -d app`.

**What is closed, what remains.** Closed: the web interface assets and top-level files are served by
Caddy and never reach the app; every other non-API path (the pages `/` and unknown paths,
`/docs`, `/redoc`, `/openapi.json`, `/developers`, `/llms.txt`, `/health*`) is limited by the application to
`RATE_LIMIT_PAGE_CONCURRENT` (default 16) concurrent requests per address (IPv6 sites get the
usual factor). That limit holds a slot while a response is still being written: the application
sends large bodies in pieces of 64 KB, so a client that does not read stalls the writer through
flow control and keeps its slot until it reads or gives up. THIS DEPENDS ON THAT CHANGE IN THE
APPLICATION (a body sent as one piece frees the slot at once, while uvicorn's connection stays
open until Caddy has read it): check that the deployed release has it before relying on the
limit. Responses that fit into the socket buffers finish at once
in the app and `keepalive off` makes the connection end with them. The API paths keep the
application's per-IP concurrency (4) and the heavy-search gate. Remains: a distributed attack
(many addresses, each under its limits) is not stopped here, see "Volume DDoS"; half-read
responses of up to a few hundred KB hold memory in Caddy and the kernel until Caddy's `write`
timeout (2 minutes), bounded by the per-address connection limits of nftables and not by the
number of streams: there are none, HTTP/2 is off (see below). Not verified on a real server: the
stand used a stub upstream, not the application with `RATE_LIMIT_PAGE_CONCURRENT`.

**HTTP/2 is off for clients** (owner's decision of 2026-11-27, after the security review). The
reviewer killed a 512 MB Caddy from one address with 10 HTTP/2 connections x 250 zero-window
streams; Caddy 2.10 has no `max_concurrent_streams`. Do NOT use `protocols h1` for this: stand
tests of Caddy 2.10.2 showed that it leaves requests without TLS state and client address
(`{remote_host}` empty, so `X-Forwarded-For` would be empty and the app's per-address limits
would count the proxy; `strict_sni_host` answers every request with 421). The Caddyfile keeps
`protocols h1 h2` and the TLS handshake offers only `http/1.1` (`tls { alpn http/1.1 }`, snippet
`h1_only`, imported by every site including the `:443` catch-all): a client offering `h2` and
`http/1.1` gets `http/1.1`, one offering only `h2` is refused in the handshake
(`no application protocol`). Cost: browsers open up to 6 connections per host, more TLS
handshakes, slower first load. Plain HTTP on port 80 only redirects and is HTTP/1.1 only
(`servers :80 { protocols h1 }`; safe there because the TLS-state problem concerns the TLS
listener): h2c with prior knowledge gets no `SETTINGS` answer any more, the `308` redirect and
the abort of an unknown Host were re-checked.

**Memory held by clients that stop reading** (stand, Caddy 2.10.2 with this Caddyfile, one
source address, 500 connections, hold 25 s, `memory.current` of the container, base 17-25 MB).
The client sends a request, reads the stated number of bytes quickly (so that the TCP buffers
autotune up), then stops reading; "rcvbuf 4K" means the client also shrinks its receive buffer,
so that nothing is absorbed on its side (the worst case for Caddy):

| Load | Client | Peak | Per connection |
|---|---|---|---|
| static 1 MB bundle | default rcvbuf, read 256 KB | 49 MB | 0.06 MB |
| static 1 MB bundle | default rcvbuf, read 64 KB | 226 MB | 0.42 MB |
| static 1 MB bundle | rcvbuf 4K, read 256 KB | 132 MB | 0.22 MB |
| proxied 190 KB | default rcvbuf, read 64 KB | 91 MB | 0.06 MB |
| proxied 190 KB | rcvbuf 4K, read 64 KB | 237 MB | 0.44 MB |
| proxied 190 KB | rcvbuf 4K, never reads (1000 / 2000 connections, 1 GB limit at 2000) | 447 / 853 MB | 0.43 MB |
| proxied 8 MB | default rcvbuf, read 256 KB (200 connections) | 285 MB | 1.3 MB |
| proxied 8 MB | rcvbuf 4K, read 512 KB | 698 MB | 1.36 MB |
| proxied 8 MB, host `tcp_rmem` max 256 KB (container sysctl on the stand) | rcvbuf 4K, read 512 KB | 272 MB | 0.50 MB |

A visitor got `200` in 10 ms (static: up to 70 ms) during every run, and Caddy was not killed in
any of them at 1 GB (a 512 MB Caddy was killed at about 1275 connections of the 190 KB kind).
Where the memory is: Go heap and TLS state about 0.2 MB per connection, the rest is kernel socket
memory (`memory.stat` `sock`). For the 8 MB answer the extra comes from the RECEIVE buffer of
Caddy's connection to the app, which autotunes up to `net.ipv4.tcp_rmem` max (6 MB by default),
not from the send buffer: capping `tcp_wmem` max at 256 KB changed nothing (703 MB), capping
`tcp_rmem` max did (272 MB). Lowering Caddy's write timeout would only shorten the hold, not the
peak. Remedies, and what was applied:

- **Applied:** `mem_limit` of Caddy 2g (budget: db 4g + app 3g + caddy 2g = 9g of 12 GB);
  the overall ceiling of the next paragraph; `CONN_MAX_V4`/`V6_64` stay at 500 (below).
- **Not applied, available:** `net.ipv4.tcp_rmem` max 256 KB host-wide in `/etc/sysctl.d/`
  (Caddy runs on the host network, so a container `sysctls:` entry is not allowed). It cuts the
  worst case to 0.5 MB per connection, but affects every TCP receive on the server: the sync
  downloads from NASA hosts get at most 256 KB of window per connection (about 14 Mbit/s at
  150 ms round trip). Worth it only if the 8 MB case turns out to be reachable in practice.

**Why 8 MB per connection is not the planning number.** A response that large exists only on
the API paths (big v1 lists, full-size images). The application allows 4 concurrent requests
per address there (page paths: `RATE_LIMIT_PAGE_CONCURRENT`, 16) and answers the rest with a
small `429` at once; with the change that sends bodies in 64 KB pieces a half-read response
keeps its slot. So one address can hold at most about 20 such connections (about 28 MB) and the
rest of its 500 connections are small answers or static files: **the bound per address is
about 500 x 0.44 MB = 220 MB (`/64`), about 440 MB per `/48`, plus 20 x 1.4 MB.** That relies on
the application limits being in force; the stand upstream had none (its 384 ceiling was raised
for these runs to measure Caddy alone), so the 8 MB rows are the bound if they were not.
Lowering `CONN_MAX_V4` was rejected: a browser uses up to 12 connections for the two hosts, 20
browsers active together behind one NAT already use 240, and the saving is small.

**Overall ceiling (`CONN_MAX_ALL`, default 1500, `limits.sh`).** Five addresses at the
per-address limit would have been 5 x 500 x 0.44 = 1.1 GB, enough to kill a 1 GB Caddy, and
nothing limited the total. An unkeyed rule now counts open connections on 80/443 of all clients
together; above N new SYNs are dropped for everybody (existing connections are not cut), so
under a distributed overload the site stops accepting new visitors instead of Caddy being
killed. N = 1500: 1500 x 0.44 MB = 660 MB, 33% of the 2g limit (the 8 MB case, 1500 x 1.4 MB =
2.1 GB, is the one that could not be fitted and needs the application limits above). Normal
load is far below it: a visitor uses up to 12 connections, so 1500 connections are over 100
simultaneous browsers, much more than this site has. The price is that a determined attacker
with three addresses at their limit makes new visitors wait (their SYN is retried and succeeds
when connections close); with `mem_limit` 1g Caddy would instead be killed and everybody
refused, so this is the milder failure. Raise N only together with `mem_limit` (N x 0.44 MB
under about 70% of it). The nft rule (`ct count over N` on a set keyed by the protocol) could not
be loaded here: `limits.sh check` on the server is its first syntax test, and the table
counter `conn all` in `limits.sh status` shows whether it ever fired.

**Per-client limits in nftables (`deploy/vps/limits.sh`).** Options compared:

- (a) nftables, chosen: no new software, works for every path, IPv4 per address and IPv6 per
  `/64` and `/48`, loaded from a file by a boot unit, removed with one command. Cost: the
  rules are kernel configuration outside Docker; the syntax is checked by `nft -c` before
  anything is loaded.
- (b) Caddy with a rate-limit module (`caddy-ratelimit`): a custom image built with `xcaddy`.
  It would need its own build pipeline, a third-party module to track for security updates
  and a rebuild for every Caddy release; per-request limits would also not stop a TLS
  handshake flood. Not worth it at this size.
- (c) Stock Caddy: only timeouts and size limits (already set); it has no per-client limit.

Numbers (environment variables of the script, `apply` again after a change): open connections
500 per IPv4 address, 500 per IPv6 `/64`, 1000 per IPv6 `/48`, 1500 for all clients together (`CONN_MAX_ALL`, see "Overall ceiling"); new connections 100 per second
per IPv4 address and per `/64` (burst 300), 400 per second per `/48` (burst 1000). A browser
holds up to 6 connections per host on HTTP/1.1 (the only protocol offered), 12 for the two
hosts, so an ordinary visitor uses under 20; carrier-grade NAT and universities put hundreds or thousands of visitors behind one IPv4
address, which is why the numbers are loose: the aim is to stop one source opening thousands of
connections, not to give each person a quota (the application limits requests per IP on the API
separately). The rate rules come first, so a SYN dropped for its rate is not counted as a
connection. Only the first packet of a new connection is judged: a client over the limit has
the extra connection delayed (its SYN is dropped and retried), established connections and
downloads in progress are never cut, nothing is banned. Loopback is exempt, so `host-check.sh`,
the Docker health check and the SSH tunnel are not limited; SSH (22) is not matched at all. The
`ct count` sets have no timeout (the kernel refuses that combination) and use `add`; the rate
sets use `timeout` and `update`. Check conntrack headroom before applying:
`sysctl net.netfilter.nf_conntrack_max net.netfilter.nf_conntrack_count`.

**Boot safety.** `mars-limits.service` is a one-shot unit ordered only `After=network.target`,
with no `Before=`/`network-pre` ordering and nothing depending on it. If loading the rules
fails at boot the unit shows `failed` and the server simply runs without these limits (the
network, ufw, Docker and SSH do not depend on it), which is NOT harmless: the per-address memory
bound and the overall ceiling of "Edge limits" are gone. `host-check.sh` (every 5 minutes)
therefore alerts in Telegram when `limits.sh apply` has been run (`/etc/nftables.d/mars-limits.nft`
exists) and `mars-limits.service` is not active, or, if `deploy` may use `sudo` without a
password, when the table `inet mars_limits` is missing although the unit is active. Test: `sudo
systemctl stop mars-limits.service`, wait for the next run (or `host-check.sh` by hand): the
message names the unit; `sudo systemctl start mars-limits.service` clears it. Only the short
window during boot, before the unit has run, is without limits.

Apply (as `deploy`, over SSH; there is no lock-out risk: only 80/443 are matched):

```
sudo apt-get install -y nftables            # normally present already
sudo bash /srv/mars/repo/deploy/vps/limits.sh check     # validates with `nft -c`, loads nothing
sudo bash /srv/mars/repo/deploy/vps/limits.sh apply     # loads, enables mars-limits.service
sudo bash /srv/mars/repo/deploy/vps/limits.sh status    # table and counters
```

Check that the rules work, from a machine other than the server (not through the SSH tunnel;
your own address may be delayed for a few seconds, that is the point):

```
# 1. Open connections: expect about 500 ok and the rest refused (timeout after 3 s).
python3 - <<'EOF'
import socket
held, ok, failed = [], 0, 0
for _ in range(560):
    try:
        held.append(socket.create_connection(("api.solindex.net", 443), timeout=3))
        ok += 1
    except OSError:
        failed += 1
print("ok", ok, "failed", failed)
EOF
# 2. New connections per second: some of 800 parallel requests fail (000) once the burst is used.
seq 800 | xargs -P 400 -I{} curl -s -o /dev/null -m 5 -w '%{http_code}\n' https://api.solindex.net/health | sort | uniq -c
```

Then `limits.sh status` on the server: the counters of `conn v4` (or `conn v6 /64`) and `rate
v4` are above 0. The sets show the tracked clients:
`sudo nft list set inet mars_limits conn_v4`. After a reboot (`sudo reboot`, or just
`systemctl restart mars-limits.service`) `status` must still show the table.

Roll back: `sudo bash /srv/mars/repo/deploy/vps/limits.sh remove` (deletes the table, disables
the unit, removes the file; takes effect at once, ufw and Docker are untouched). If `check` or
`apply` fails, nothing was changed: `nft` names the line; the script keeps the rendered file
for inspection and `limits.sh show` prints it. The rules were never run on a real kernel
before the first rollout: the first `check` on the server is the real syntax test, and the
two load tests above the real functional test.

**Volume DDoS** (traffic that fills the link, or very many sources) is outside the reach of
anything on this server; the decision is the owner's. Options and what changes:

- A CDN or proxy in front (for example Cloudflare, free plan): DNS of the domain moves to it,
  the origin address is hidden, volume is absorbed there. TLS ends at the CDN (it sees all
  traffic, the origin certificate must be valid for "full strict" mode).
- Then the client address arrives in a header (`CF-Connecting-IP` / `X-Forwarded-For`):
  Caddy must trust it only from the CDN's published ranges (`trusted_proxies`, and
  `header_up X-Forwarded-For {client_ip}` instead of `{remote_host}`), otherwise the rate
  limiter counts the CDN's addresses and limits everyone together, or a forged header picks
  its own key. This is the same trust decision as `FORWARDED_ALLOW_IPS`, one hop earlier.
- The origin must accept 80/443 only from the CDN ranges (ufw), otherwise the CDN is bypassed;
  the nftables limits then see CDN addresses only and must be replaced by CDN rules.
- Alternative without a CDN: ask the hosting provider about its network-level DDoS
  protection and keep the layers above; accept that a large attack takes the site down
  until it ends.

### 10. Content-Security-Policy

Set in the `Caddyfile` (block `solindex.net, api.solindex.net`), by kind of response; the
application sets none. The `header` rules are site-wide, so they apply equally to the web
interface files that Caddy serves itself (assets, `favicon.svg`) and to the pages that come from the
app (`index.html`, `200` and `404` alike; checked on the stand of the site 404 release: an asset, a
200 page and a 404 page all carry HSTS, `nosniff`, and the enforced full web interface
policy):

| Responses | Policy | Mode |
|---|---|---|
| `/api/*`, `/mars-photos/*`, `/health*`, `/openapi.json`, `/llms.txt` | `default-src 'none'; frame-ancestors 'none'` | enforced |
| `/docs` (API host) | scripts and styles from `cdn.jsdelivr.net`, inline script and style (FastAPI's page starts itself inline), favicon from `fastapi.tiangolo.com`, `connect-src 'self'` | enforced |
| `/redoc` (API host) | the same plus Google Fonts, `worker-src blob:` | enforced |
| everything else (web interface, `/developers`, on both hosts; also the 503 shell page when the app is down) | the full policy in ONE header, `frame-ancestors 'none'` merged in: own scripts plus the theme snippet of `index.html` by hash, `'wasm-unsafe-eval'` for the 3D viewer, images from `'self'`, `api.solindex.net` (full-size MER images are our `/image` links on that host) and the three feed hosts `mars.nasa.gov`, `mars.jpl.nasa.gov`, `planetarydata.jpl.nasa.gov`, `connect-src` own origin plus `assets.science.nasa.gov` (glTF models) and `www.gstatic.com` (Draco/KTX2 decoders), `style-src 'unsafe-inline'`, `object-src 'none'` | enforced |

The web interface policy has been enforced since 2026-12-14 (it ran as Report-Only first; a walk
over every page found no violations). A violation now BLOCKS the resource, and the browser console
shows `Refused to ...`; nothing collects reports (no report endpoint). Every frontend release that
adds an external host (an image CDN, a font, an analytics script) must add it to the `web_csp`
snippet of the `Caddyfile` first, or that resource stops loading. Both users of the policy (the
`@csp_web` pages and the `@page_down` 503 shell) share the one snippet.

Since 2026-12-14 `img-src` is narrowed from `https://*.nasa.gov` to the three feed hosts in the prod DB: `mars.nasa.gov`, `mars.jpl.nasa.gov`, `planetarydata.jpl.nasa.gov` (plus `'self' data: blob: https://api.solindex.net`). A Report-Only trial showed 0 image violations (`docs/proposals/csp-tighten.md`, section 3); the Report-Only header is gone. A new image host (a new source, or an `/image` redirect target outside the list) needs a change of `web_csp` in the `Caddyfile` first, or its images stop loading. `style-src` keeps `'unsafe-inline'` on purpose: the trial showed `style-src 'self'` is violated by model-viewer (it injects `<style>`) and by `/developers` (inline `<style>`). Caddy's default logger does not write `request>remote_ip`, `client_ip` and `remote_port` (runtime and error entries); the access log keeps them.

The inline theme snippet in `frontend/index.html` is allowed by its SHA-256. If its text changes
(even whitespace) and the hash in the `Caddyfile` is not updated, the browser blocks the script
(the page loses its theme setting). Two checks stop that before it reaches visitors:

- CI: the `frontend` job runs `npm run check:csp` after the build (`frontend/scripts/check-csp.mjs`:
  every inline `<script>` without `src` in `frontend/dist/**/*.html` must have its
  `'sha256-...'` in the `script-src` of `(web_csp)` in `deploy/vps/Caddyfile`);
- `update.sh`, step 3, before anything is switched: the same script runs in the pinned Node image
  (the one of the Dockerfile frontend stage, no network, read-only mounts) on the web interface
  files staged from the new image, against the `Caddyfile` being deployed. A mismatch ends with
  `UPDATE FAILED at step: 3/7 ...`; the old version keeps serving. Exit codes: 1 a hash is missing
  (the message names the file and the hash to add), 2 no policy found in the `Caddyfile`.

`/srv/mars/.caddyfile.loaded` holds the SHA-256 of the Caddyfile that Caddy last loaded through
`update.sh`; the script reloads Caddy when the Caddyfile of the clone has a different hash. The
first run after this change (no marker yet) reloads Caddy once, which is harmless. After a manual
edit of `/srv/mars/Caddyfile`, delete the marker so that the next `update.sh` reloads Caddy.

The failure message prints the expected `'sha256-...'`: put it into the `script-src` of `web_csp`
in the `Caddyfile` (replace the old one). To get it on a workstation: `cd frontend && npm run build && npm run check:csp` (it fails with the
same message until the `Caddyfile` has the hash).

A lasting fix belongs to the frontend (moving the snippet to a file served from `public/`, loaded
with a plain `<script src>` in the head, removes the hash and the `'unsafe-inline'` question for
scripts). With HTTP/1.1 only, browsers do not reuse one connection for both hosts, so the `421`
of `strict_sni_host` is not expected for them; a `421` in the Caddy log for ordinary browsers
means something is wrong (see the `Caddyfile` comment at `protocols`).

### 11. Rolling out the edge hardening (Caddyfile, nftables, ceiling)

Prepared files, changed together; apply in this order and stop at the first failure. Each step
has its own rollback.

**Check before applying** (read-only, as `deploy` over SSH; also make sure you can reach the
provider's VNC/console: it is the way back if a firewall or boot change goes wrong):

```
uname -r; nft --version                       # kernel 6.x and nft 1.0.x are expected
sudo nft list tables                          # the existing tables (ufw, docker, ...)
systemctl is-enabled nftables.service         # must NOT be enabled (it flushes the ruleset)
systemd-analyze verify /srv/mars/repo/deploy/vps/systemd/mars-limits.service
sudo bash /srv/mars/repo/deploy/vps/limits.sh show     # read the rules
sudo bash /srv/mars/repo/deploy/vps/limits.sh check    # nft -c: syntax only, loads nothing
sysctl net.netfilter.nf_conntrack_max net.netfilter.nf_conntrack_count   # headroom
cd /srv/mars && docker compose config -q                # compose still valid
IMG=$(cd /srv/mars && docker compose config | awk '/^  caddy:/{f=1;next} f&&/^  [^ ]/{f=0} f&&/^    image:/{print $2}')   # image of the caddy service as compose resolves it (pinned, in the server cache)
docker run --rm -v /srv/mars/repo/deploy/vps/Caddyfile:/etc/caddy/Caddyfile:ro "$IMG" caddy validate --config /etc/caddy/Caddyfile
docker run --rm -v /srv/mars/repo/deploy/vps/Caddyfile:/etc/caddy/Caddyfile:ro "$IMG" caddy adapt --pretty --config /etc/caddy/Caddyfile | less   # read what Caddy understood
# Expected warnings of validate: "Unnecessary header_up X-Forwarded-For/-Proto" (Caddy sets and
# REPLACES these itself while `trusted_proxies` is unset; the lines are kept as a guard).
grep -nE '^[[:space:]]*max_conns_per_host' /srv/mars/repo/deploy/vps/Caddyfile   # must print nothing
grep -nE '^[[:space:]]*protocols' /srv/mars/repo/deploy/vps/Caddyfile       # must be `protocols h1 h2` (NOT `h1` alone: see "Edge limits"); HTTP/2 is switched off by `import h1_only`
grep -c '^[[:space:]]import h1_only' /srv/mars/repo/deploy/vps/Caddyfile                  # 3: the two named sites and the :443 catch-all
ls -la /srv/mars/www 2>&1 | head -5            # absent before the first update.sh of this version: normal
docker image ls mars-rover-api                 # the images of the releases to publish and to roll back to
```

**Apply**

1. **nftables first**: the memory bound of Caddy and the overall ceiling rest on it, it changes
   nothing for visitors, and the load tests only need the site to answer. `limits.sh check`
   (the first real syntax test of the rules, the `conn all` rule included), then `apply`, then
   `status` (the counter of `conn all` is 0), then the two load tests of section 9. Test the
   reboot path only when the VNC console is at hand: `systemctl restart mars-limits.service`
   first (no reboot), then `sudo reboot` and `limits.sh status`. Then stop the unit once
   (`sudo systemctl stop mars-limits.service`) and check that `host-check.sh` reports it, and
   start it again. Rollback: `limits.sh remove` (immediate).
2. `git pull --ff-only` in `/srv/mars/repo`, then `update.sh --skip-pull` (image, web interface
   files copied to `/srv/mars/www/<commit>`, backup, migrations, `www/current` linked, app
   recreated with `UVICORN_LIMIT_CONCURRENCY=384`, Caddy recreated because `compose.yml` now
   mounts `./www` into it and its memory limit is 2g (a restart of a couple of seconds; certificates live in the
   `mars_caddy_data` volume), Caddyfile validated and reloaded). The update ends with
   "Web interface: pages, asset and (when routes.json exists) 404 checks are fine". Check: `docker compose ps`
   healthy, `docker compose exec app printenv UVICORN_LIMIT_CONCURRENCY` prints `384`,
   `readlink /srv/mars/www/current` is the new commit, `docker compose exec caddy ls /srv/www/current`
   shows `index.html`, `assets`, `favicon.svg`. Then the rows "HTTP/1.1 only", "Client address and TLS state intact", "Web interface: assets from Caddy, pages from the app",
   "Web interface: app routes untouched" and "Active release" of "Checks after a rollout", and
   open `https://solindex.net/` in a browser (a sol with photos, the 3D model, the route map)
   with the console open: no failed requests, no `Refused to ...` lines.
   Rollback of the Caddy side (fastest): `git revert` the commit and `update.sh --skip-pull`, or
   delete `/srv/mars/www/current` (`rm /srv/mars/www/current`, no reload needed): Caddy then
   proxies every request to the app, which serves the interface itself, as before.
   Rollback of HTTP/1.1-only: delete the `import h1_only` lines (never switch to `protocols h1`),
   `update.sh --skip-pull`; the memory bound per address then no longer holds (see "Edge limits").
   Rollback of the release: "Update and rollback" (previous `APP_TAG` **and**
   `publish-frontend.sh <previous-tag>`).
3. **Immediately after the Caddy reload**, from the server (these bypass the firewall and DNS):
   `curl -sI --resolve api.solindex.net:443:127.0.0.1 https://api.solindex.net/health` -> `200`;
   `curl -sI -H 'Host: api.solindex.net' http://127.0.0.1/health` -> `308` to `https://`;
   `curl -sI -H 'Host: solindex.net' http://127.0.0.1/` -> `308`;
   `curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: evil.example' http://127.0.0.1/` ->
   `000`/empty reply. If the two `308` checks fail: remove the `:80 { abort }` block from the
   `Caddyfile` in the repository (or `git revert` the commit) and `update.sh --skip-pull`.
   Then the remaining rows of "Checks after a rollout" from outside (Unknown Host, docs, headers,
   smoke), and open `/docs` and `/redoc` on `api.solindex.net` in a browser.
### 12. Umami (web analytics, stage 23 part A)

Visit statistics for the web interface: a self-hosted Umami in its own container, its own database
`umami` (role `umami`) in the same Postgres, collection under `solindex.net/_s/`, the panel on
`stats.solindex.net` behind two locks. Off by default (`UMAMI_ENABLED` unset). Spec:
`docs/proposals/stage-23-analytics.md`. Nothing of it is reachable or running until the steps below.

**What was verified on the stand (2026-12-13)**, image `ghcr.io/umami-software/umami:postgresql-latest`,
version 3.5.1 (Next.js 16, Node 22), digest of the multi-arch index
`sha256:3a7d6bc4a873db874c0674fd38cddb2507d416dc7beccacd19e2d196d02222a0` (pinned in `compose.yml`;
amd64 image about 1.4 GB on disk). The image has no version tag we could find
(`postgresql-v3.5.1` does not exist), so the pin is the digest; move it deliberately ("Pin images"):

| Point | Result |
|---|---|
| Port, user, root file system | port 3000, user `nextjs` (uid 1001), runs with `read_only`, `cap_drop: ALL`, `no-new-privileges`, `tmpfs /tmp`; idle memory about 190 MB |
| Variables used | `DATABASE_URL`, `APP_SECRET` (refuses to start without it), `TRACKER_SCRIPT_NAME`, `CLIENT_IP_HEADER`, `SALT_ROTATION`, `DISABLE_TELEMETRY`, `DISABLE_UPDATES`, `IGNORE_IP`, `DISABLE_BOT_CHECK`, `SKIP_LOCATION_HEADERS`, `GEOLITE_DB_PATH`. `COLLECT_API_ENDPOINT` must stay unset: at start it rewrites `public/script.js` (needs a writable image) |
| Migrations | applied by the container itself at start (`prisma migrate deploy`, 27 migrations, about 20 s on an empty database) as the role in `DATABASE_URL`; that role must own its database (`db-roles.sql` does it). Needs PostgreSQL 9.4+ (we run 16) |
| First login | `admin` / `umami`; the API answers `passwordChangeRequired: true`. `POST /api/me/password` with `currentPassword`, `newPassword`; afterwards the old password gives 401 |
| Cookies | none: no `Set-Cookie` from any endpoint. The session token is in the response body and sent back in the header `x-umami-cache`; the panel keeps its login token in the browser's local storage, not in a cookie |
| Visitor identity | hash of website id + address + `User-Agent` + salt; address and `User-Agent` are not stored (no such columns in `website_event` and `session`). Salt rotation: default and `month` give identical ids, `day` differs, so the visitor id changes every UTC month (we set `SALT_ROTATION=month` explicitly) |
| Address header | `CLIENT_IP_HEADER=x-forwarded-for` is honoured (different `X-Forwarded-For` gave different visitors); Caddy sets that header to the real peer |
| Bots | requests whose `User-Agent` is a bot or `curl` get `{"beep":"boop"}` and nothing is stored |
| GeoIP | bundled GeoLite2 City file; stores `country`, `region` and `city` in `session`. No setting keeps only the country, so `umami-harden.sql` adds a trigger that blanks `region` and `city` on every insert/update (tested), and the retention job blanks anything older. A restored dump keeps the trigger |
| Stored per event | `website_event`: URL path and query (the tracker is configured to send no query), referrer path/query/domain, page title, hostname, UTM and click-id fields, event name; `session`: browser, OS, device, screen, language, country. Nothing else |
| Tracker | `GET /s.js` (our name via `TRACKER_SCRIPT_NAME`; `/script.js` also exists, Caddy does not pass it), 9.5 KB. Attributes read: `data-website-id`, `data-host-url`, `data-auto-track`, `data-do-not-track`, `data-domains`, `data-exclude-search`, also `data-exclude-hash`, `data-salt-rotation`, `data-tag`, `data-performance`, `data-errors`. Events are posted to `<data-host-url>/api/send` (so `https://solindex.net/_s` gives `/_s/api/send`) with `credentials: omit` |
| `data-auto-track="false"` | NO view is sent by itself, not even the first one: the page must call `umami.track(...)` for every view, the landing page included (browser test) |
| Manual call | `umami.track(props => ({...props, url: path}))` sends a view with that URL; `umami.track()` sends the page URL (query removed by `data-exclude-search`, hash kept). Referrer: `document.referrer` of the landing page for every manual view (with auto-track off Umami does not follow internal navigation), so the "referrers" report will not show internal links |
| Do Not Track | with `data-do-not-track="true"` nothing is sent when `navigator.doNotTrack` is `1` (browser test); `window.umami` still exists then |
| Opt-out | local storage key `umami.disabled` (any non-empty value): nothing is sent, `window.umami` still exists (browser test) |
| `data-domains` | the tracker sends only on the listed host names; pages on `api.solindex.net` are not counted |
| Collection endpoint | `POST /api/send`, JSON `{"type":"event","payload":{...}}`, `200` with `{"cache","sessionId","visitId"}`; `GET` gives 405 |
| Heartbeat | `GET /api/heartbeat` gives `{"ok":true}` (used by the container health check and `host-check.sh`) |
| Outbound traffic | `DISABLE_TELEMETRY=1`, `DISABLE_UPDATES=1`; one established connection (to the database) in a running container |
| Retention | none built in: `umami-retention.sh` (timer `mars-umami-retention`, daily 04:10 UTC) deletes events older than `UMAMI_RETENTION_DAYS` (default 400), their data, and sessions with no event left; tested twice (second run deletes nothing) |
| Headers of Umami | it sends its own CSP (`frame-ancestors 'self'`), `Access-Control-Allow-Origin: *` and `X-Powered-By: Next.js`; Caddy strips all `Access-Control-*` headers and `X-Powered-By` on every Umami answer, and on the panel adds a second policy `frame-ancestors 'none'` (both are enforced, the strictest wins) |
| Panel API login | the panel sends `Authorization: Bearer <token>` on EVERY API call, the login included (`Bearer undefined`, tested with Chromium), which replaces the browser's basic-auth header; so basic auth cannot guard those calls. The gate cookie described under "Rules of the Caddy blocks" does |
| Caddy path matchers | `path` and `path_regexp` CLEAN the path before matching (`/_s/./s.js` matched like `/_s/s.js`, `/api/./me` like `/api/me`, while Umami received the dots); dot segments are therefore rejected with a CEL expression on the uncleaned `{http.request.uri.path}` (`400`) |
| Dashboard behind the Caddyfile | tested with Chromium against a local Caddy (same Caddyfile, only the upstream address replaced): login, the websites list, a website's overview, events, sessions, realtime, compare, settings, profile, dashboard; an event posted through `/_s/api/send` shows up as 1 visitor. `/api/config`, `/api/share*`, `/api/scripts/*` and `/api/heartbeat` are not used by the panel (the configuration is embedded in the page) |
| Basic auth cost | Caddy compares an UNKNOWN user name with a built-in dummy hash of cost 14, whatever cost our own hash has. Measured on the stand (Caddy limited to 2 CPUs, 4 keep-alive connections, random `Basic` credentials, 8 s): 6 requests/s, 767 ms each, Caddy at 100% CPU, so a handful of connections would stop `solindex.net` and `api.` too. Cure: the "Basic-auth pre-filter" described below (after it: 3708 requests/s, median 1.0 ms), plus our own hash at cost 4 |
| Role limits | `ALTER ROLE umami CONNECTION LIMIT 20` and `SET statement_timeout = '10s'` (db-roles.sql): Umami's 27 migrations and the dashboard (login, websites list) work with both (stand test); a flood of events cannot use up `max_connections` of the shared Postgres or leave long queries behind |
| Maintenance databases | `db-roles.sql` revokes `CONNECT` on `postgres` and `template1` from PUBLIC (otherwise `umami` or `mars_app` could read the catalog: roles, databases, sizes). Everything of ours that uses them connects as the superuser `mars` (backup, restore, host-check, retention, `CREATE DATABASE`), which needs no privilege; tested on a fresh stand: `psql -U umami -d postgres` and `-U mars_app -d template1` are refused |
| Own database role | `umami-harden.sql`, `umami-retention.sh` and the dump run as the role `umami` over the local socket of the db container (it owns the database and the tables); tested: trigger, retention, `pg_dump`, restore with `pg_restore --no-owner`. As the superuser they would let a compromised Umami (owner of the tables) plant a trigger that runs with superuser rights |

**Before the first release (pre-release check of the server, owner or operator):** Docker 28 or newer.
The container port of Umami is published on `127.0.0.1:3001` and Caddy (host network) reaches it
there. Before Docker 28 a host on the same layer-2 segment of the data centre could reach such a
"localhost" port by sending packets with the server's MAC address and a destination of `127.0.0.1`
(the same holds for `127.0.0.1:8000` of the app); Docker 28 adds rules that drop it. Check:
`docker version --format '{{.Server.Version}}'` is 28.0 or higher, and
`sudo iptables -t raw -S | grep -E '127\.0\.0\.1|3001'` shows DROP rules for packets that did not come in
through `lo` and are addressed to `127.0.0.1` (the exact text differs between versions; what matters is
that they exist for the published ports, 3001 included, after `umami` has started). If the version
is older or the rules are missing, do NOT enable Umami (`UMAMI_ENABLED` stays unset): update Docker
first, or ask for another way to publish the port.

**Rollout, in this order** (as `deploy` unless stated; each step has its own check):

1. **DNS (owner, Contabo panel), BEFORE the first release that contains the `stats.solindex.net`
   block of the Caddyfile (that is: before the release of this stage, also while Umami is still off).**
   `stats.solindex.net` A and AAAA to the same addresses as `api`. Caddy asks Let's Encrypt for the
   certificate of every site block as soon as it loads the Caddyfile; without the DNS records it fails
   and retries in the log (error lines about the ACME challenge for `stats.solindex.net`, and the
   risk of hitting rate limits) until they exist. The block itself is harmless (404 while Umami is
   off). The block is NOT switched by `UMAMI_ENABLED`: a site address cannot be conditional in a
   Caddyfile without extra variables, so the order is DNS first. `update.sh` checks it:
   with `UMAMI_ENABLED=true` it refuses to go on while `stats.solindex.net` has no A record, with
   Umami off it only warns. Check from the server: `getent ahostsv4 stats.solindex.net` and
   `getent ahostsv6 stats.solindex.net`.
2. **Secrets in `/srv/mars/.env`** (never in the repository): `UMAMI_ENABLED=true`,
   `UMAMI_DB_PASSWORD`, `UMAMI_APP_SECRET` (each `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`),
   `STATS_GATE_TOKEN` (`openssl rand -hex 32`: 64 lower-case hex characters, only the caddy container
   receives it), `STATS_BASIC_AUTH_USER` and `STATS_BASIC_AUTH_HASH`. The user name is 5, 8 or 11
   characters of `[A-Za-z0-9_.-]` (default `stats`; `update.sh` refuses others, see the pre-filter below). The
   basic-auth password is the first lock and the internet can try it at will, so: a random password of
   at least 128 bits (24 or more characters from the password manager's generator, never a word or a
   phrase), hashed with a LOW bcrypt cost:
   `docker run --rm caddy:2.10-alpine caddy hash-password --bcrypt-cost 4 --plaintext '<password>'`,
   the output in single quotes (`STATS_BASIC_AUTH_HASH='$2a$04$...'`). Caddy's default cost is 14, about
   a second of one CPU per attempt, so one client could occupy every core with parallel wrong guesses;
   cost 4 is about a millisecond (stand: 1978 wrong-password requests/s at a median of 2.0 ms) and the
   password's length does the protecting: at 128 bits the cost factor adds nothing against guessing.
   Do not write `STATS_BASIC_AUTH_PREFIX`: `update.sh` computes it from the user name and puts it into
   `.env` (after changing the user run `update.sh --skip-pull`). Leave `VITE_UMAMI_WEBSITE_ID` empty for
   now. `update.sh` refuses to start while any of the four secrets is empty or malformed.
3. **Release** (database role and container, no tracker on the pages yet): `git pull` happens inside
   `update.sh`; run `/srv/mars/repo/deploy/vps/update.sh`. What differs from a normal update: the `db`
   container is recreated in step 4 (it receives `UMAMI_DB_PASSWORD`; a restart of a few seconds, the
   app reconnects), `db-roles.sql` creates the role and database `umami` in step 5, `umami` starts
   in step 6 (Umami migrates its schema; up to a minute), `umami-harden.sql` is applied, Caddy is
   recreated (new environment) and reloaded. Check: `docker compose ps` shows `umami` healthy;
   `curl -fsS http://127.0.0.1:3001/api/heartbeat`;
   `docker compose exec db psql -U mars -d mars -c '\l'` lists `umami`;
   `docker compose exec -T db psql -U umami -d mars -c 'select 1'` is refused (over the local socket, no
   password on any command line: `permission denied for database "mars"`, no CONNECT);
   `docker compose exec -T db psql -U mars -d postgres -Atc "select rolconnlimit, rolconfig from pg_roles where rolname='umami'"`
   prints `20` and `{statement_timeout=10s}`;
   `docker compose exec -T db psql -U umami -d postgres -c 'select 1'` is refused (no CONNECT on the maintenance databases);
   `curl -sI https://solindex.net/_s/s.js` is `200` with `Cache-Control: public, max-age=3600`;
   `curl -sI https://stats.solindex.net/` is `401` and carries no `Server` header (and the same with
   `-u nobody:x` and `-u stats:wrong`: all three answer in milliseconds);
   `curl -s -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer x' https://stats.solindex.net/api/websites`
   is `401` WITH `WWW-Authenticate` (the gate cookie is missing, Caddy answers, not Umami);
   `uv run python deploy/smoke.py https://api.solindex.net --umami on` passes from a computer.
4. **Install the retention timer** (once): `sudo bash /srv/mars/repo/deploy/vps/bootstrap.sh` (copies the
   units) or `sudo install -m 644 /srv/mars/repo/deploy/vps/systemd/mars-umami-retention.* /etc/systemd/system/`,
   then `sudo systemctl daemon-reload && sudo systemctl enable --now mars-umami-retention.timer`.
   Try it by hand: `/srv/mars/repo/deploy/vps/umami-retention.sh` (prints the deleted counts).
5. **First login (owner, with the browser).** Open `https://stats.solindex.net`, enter the basic-auth user
   and password, then Umami's login `admin` / `umami`. Umami forces a new password at once: set a long one
   (password manager). Create ONE account for yourself if you want a name other than `admin`, and do not
   enable "Share" links. Check: the old password `umami` gives a failed login.
6. **Create the website:** Settings, Websites, Add: name `solindex.net`, domain `solindex.net`. Copy the
   website id (a UUID, not a secret) into `.env` as `VITE_UMAMI_WEBSITE_ID=<uuid>`.
7. **Release again** (`update.sh`): the web interface is rebuilt with the id and the tag is in
   `index.html`. Check: `curl -s https://solindex.net/ | grep -o '<script defer src="/_s/s.js"[^>]*>'`.
8. **Live check:** open `https://solindex.net/` in a browser without an ad blocker, move through 3 pages;
   after a minute the panel shows the views with the right paths and no query strings, 1 visitor; the
   console shows no failed requests and no CSP lines about `/_s/`. In the panel's date range pick "today".
9. **Exclude yourself:** in the browsers you use, in the console of `solindex.net`:
   `localStorage.setItem('umami.disabled', '1')`. (Undo: `localStorage.removeItem('umami.disabled')`.)
   Filtering by address is not possible: Umami does not keep addresses.

**Monitoring and alerts.** `host-check.sh` (every 5 min) checks the container `umami` (running, healthy)
and `http://127.0.0.1:3001/api/heartbeat` while `UMAMI_ENABLED=true`. Test: `docker compose stop umami`,
wait up to 5 minutes for the Telegram message, `docker compose --profile analytics start umami` and
wait for "OK again". A stopped Umami does not affect the site: Caddy answers 502 on `/_s/`, the tracker
loses the event silently.

**Disk guard.** `POST /_s/api/send` is public, so a flood of (fake) events would grow the database
`umami` on the volume that the whole site's database shares. `host-check.sh` reads
`pg_database_size('umami')` every 5 minutes: from `UMAMI_DB_WARN_GB` (default 5) a Telegram message;
from `UMAMI_DB_STOP_GB` (default 10) it also runs `docker compose --profile analytics stop umami` and
says so (the site and the API keep running, the tracker loses events). Both values are read from the
environment of the timer or from `.env`. Umami stays stopped: `update.sh` would start it again and
the guard stops it again within 5 minutes while the database is still above the limit. To recover:
find the cause (`docker compose logs caddy | grep _s/api/send`, nftables counters), delete data with
the owner's "ok" (run `umami-retention.sh` with a smaller `UMAMI_RETENTION_DAYS` in `.env`, then
`docker compose exec db psql -U umami -d umami -c 'VACUUM FULL'` to give the space back to the disk),
then `docker compose --profile analytics start umami`. Test: `UMAMI_DB_WARN_GB=0 host-check.sh` sends
the warning (with `UMAMI_DB_STOP_GB=0` as well it stops Umami: start it again afterwards). Per-client
limits on the collection path are the nftables connection limits of "Edge limits"; there is no
request-rate limit at Caddy for this path (Caddy has no rate-limit module here).

**Backups.** Each weekly `backup.sh` also writes `umami-<stamp>.dump` and `.sha256` (same checks and
rotation, 4 kept; a failure is a Telegram warning and does not fail the `mars` backup);
`pull-backup.ps1` downloads the newest one too. `restore.sh` restores only `mars`. Restore of Umami
(separate, tested on the stand), after a "ok" from the owner:

```
cd /srv/mars
docker compose --profile analytics stop umami
docker compose exec -T db psql -U mars -d postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE umami WITH (FORCE)' -c 'CREATE DATABASE umami OWNER umami'
# As the role umami, not as the superuser: the dump holds a trigger function and nothing in it may
# run with superuser rights. --no-owner: everything belongs to the connecting role.
docker compose exec -T db pg_restore -U umami --no-owner -d umami --exit-on-error /backups/umami-<stamp>.dump
docker compose exec -T db psql -U mars -d postgres \
  -c 'REVOKE ALL ON DATABASE umami FROM PUBLIC' -c 'GRANT CONNECT ON DATABASE umami TO umami'
docker compose --profile analytics start umami
```

(A pull-restored dump from the owner's computer: copy it to `/srv/mars/backups/` first.) Losing the
Umami database loses statistics only; an empty database is migrated again by the container.

#### Automated visitor (second website)

One automated visitor (Chrome on Linux, screen 1920x1080, `en-US`) made almost all sessions of the
first week. It is not blocked and nothing is deleted: `umami-split-bots.sh` moves its sessions to a
second website of the same Umami, so the panel of "Sol Index" shows the rest. Spec:
`docs/proposals/stage-23-bot-filter.md`. The rule is in `umami-split-bots.sql` and nowhere else:
fingerprint AND no visit with two different pages; a session with a view in the last hour, or a new
session created in the last hour, waits.
`umami-retention.sh` (timer `mars-umami-retention`, 04:10 UTC) runs the move before the retention;
a failed move changes nothing, sends a Telegram message, does not stop the retention and leaves the
unit failed. Off while `UMAMI_BOT_WEBSITE_ID` is empty. No new timer or unit to install.

**Create the second website** (once): panel, Settings, Websites, "Add website": name
`Sol Index - automated`, domain `automated.invalid` (nothing sends to it). Open its settings and
copy the website ID. Do NOT put it into `VITE_UMAMI_WEBSITE_ID`.

**First run**, after the release that carries these files, in one sitting and away from 04:10 UTC
(once the variable is set, the night job moves on its own). As `deploy`:

```sh
cd /srv/mars
# 1. A dump of the database umami (the name keeps it out of the rotation of backup.sh).
(umask 077; docker compose exec -T db pg_dump -U umami -d umami -Fc --no-acl > backups/before-split-umami.dump)
# 2. In .env: UMAMI_BOT_WEBSITE_ID=<id of the second website>
# 3. Numbers only, changes nothing: sessions and page views per day (UTC) that would move.
bash repo/deploy/vps/umami-split-bots.sh --dry-run
# 4. Only after the owner's "ok" to these numbers (else remove the line of step 2):
bash repo/deploy/vps/umami-split-bots.sh
```

Check: for the same past days, page views of the two websites add up to what "Sol Index" showed
before. Delete the dump once the numbers are accepted (restore of an Umami dump: "Backups" above).

**Turn off and move back.** `bash repo/deploy/vps/umami-split-bots.sh --undo` returns every row of
the second website to "Sol Index"; THEN remove `UMAMI_BOT_WEBSITE_ID` from `.env` (in this order:
`--undo` needs the id, and with the line left in place the next night moves the sessions again).
To stop further moves but keep what is separated, only remove the line.
Do not delete or reset the second website in the panel while it holds moved data: first `--undo`,
then remove the line, then delete the website.

**What to expect.** Today's numbers include the robot until the next morning. Umami keeps accepting
a visitor whose session was moved: the new events are recorded under "Sol Index" (the session stays
on the second website) and the next run moves them. A moved session stays there, whatever it opens
later. A person with the same fingerprint who opens a single page is counted as automated.
Moved tables: `session`, `website_event`, `event_data`, `session_data`. The other tables with a
website and a session (`revenue`, `session_link`, `session_replay`, `session_replay_saved`,
`heatmap_event`, `error_event`) are not written by our tracker and are left alone (forged requests
to the public collect path can create rows in the first two).

**After an Umami update**, before the first night (verified on the stand with 3.5.1 only):

1. `bash repo/deploy/vps/umami-split-bots.sh --dry-run` must succeed (it runs the whole move and
   rolls it back, so a renamed table or column shows here).
2. `\d session` still has `browser`, `os`, `screen`, `language`, and the values of new rows look as
   before (`chrome`, `Linux`, `1920x1080`, `en-US`): a changed spelling is no error, only zero moves.
3. New tables that hold a website id:
   `docker compose exec -T db psql -U umami -d umami -c "select table_name from information_schema.columns where column_name = 'website_id' order by 1"`
4. On a stand: move a session, send another view from the same visitor; the answer must stay `200`
   and the event must be recorded (Umami finds the session row under another website).

**Updating Umami** (a new digest in `UMAMI_IMAGE`, see "Pin images"). The country-only trigger depends
on two columns of the table `session`. Before the new version first starts, nothing needs checking
(the old trigger is still there); AFTER it has migrated, and before collection is trusted again:
`docker compose exec -T db psql -U umami -d umami -c '\d session'` must still list `region` and
`city`. If a column is gone or renamed, the old trigger already breaks every insert (collection
stops, the log of `umami` shows errors): drop it (`DROP TRIGGER mars_session_country_only ON
session`), read the migration notes of the new version, adapt `umami-harden.sql`, and re-run
`update.sh --skip-pull`. `umami-harden.sql` itself FAILS with a clear message (and `update.sh` stops)
when the columns are missing, instead of creating a trigger that would break collection without a
visible error. Then go through "After an Umami update" in "Automated visitor" above. If the new version adds more fields that carry location (check the same `\d session`
and `\d website_event` output), extend the trigger before the first visitor arrives.

**Rollback.** Set `UMAMI_ENABLED=false` (or remove the line) in `.env` and run `update.sh --skip-pull`:
the container is stopped and removed, `/_s/s.js` and `stats.solindex.net` answer 404, the image is
rebuilt without the tag (so the pages do not even request the script), the site works as before. The
database `umami` and its data are NOT deleted. Fastest without a release: `docker compose --profile
analytics rm -sf umami` plus `UMAMI_ENABLED=false` and `docker compose up -d caddy` (Caddy reads the
variable when it starts); the pages then request `/_s/s.js` once, get 404 and carry on. To remove the
data (only with the owner's explicit "ok"): `docker compose exec db psql -U mars -d postgres -c 'DROP DATABASE umami' -c 'DROP ROLE umami'`.

**Rotating `STATS_GATE_TOKEN`** (when a cookie may have leaked, or every few months; it logs the
panel out, nothing else): `openssl rand -hex 32`, put the value into `.env`, then
`cd /srv/mars && docker compose up -d caddy` (recreates Caddy: the environment is read at start, a
`caddy reload` does not see it; a short restart of the site, a few seconds). Check: the old cookie value
with a bearer header gives `401` with `WWW-Authenticate`; a new login in the browser works.

**Basic-auth pre-filter** (stats host only). Caddy's `basic_auth` hashes every request that carries
Basic credentials, and for an unknown user name it compares against a built-in cost-14 dummy hash
(about 0.9 s of CPU, measured), so a few connections with random credentials would occupy all CPUs of
Caddy and with them `solindex.net` and `api.`. In front of it the Caddyfile answers `401` with
`WWW-Authenticate: Basic realm="restricted"` WITHOUT hashing to every request whose first
`Authorization` header does not start with `Basic ` + base64(`<user>:`), cut at a whole number of
3-byte groups (`STATS_BASIC_AUTH_PREFIX`, written by `update.sh`; with the 5, 8 or 11 character names
that is the whole `<user>:`, so the match is exact). What still reaches the hash is a wrong password
of the right user: cost 4, about a millisecond. A lower-case `basic` scheme gets the `401` too
(browsers send `Basic`). Without the prefix (default `!`) every login is refused (fail closed). The
bearer + gate cookie path is a handle in front of it and unaffected. Stand numbers (Caddy limited to
2 CPUs, 4 keep-alive connections, 8 s): random unknown users, without the filter 6 requests/s at
767 ms each and Caddy at 100% CPU, with it 3708 requests/s at a median of 1.0 ms; wrong password of
the right user 1978 requests/s at 2.0 ms; no credentials 3608 requests/s at 1.1 ms.

**Threat note: public surface added by this stage.** `stats.solindex.net` (a new name, DNS and
certificate; the panel behind basic auth and Umami's login), `/_s/s.js` and `POST /_s/api/send` on
`solindex.net` (public, unauthenticated by design: anybody can post fake events, hence the 8 KB body
limit, the database size guard and the role limits), and the container `umami` on `127.0.0.1:3001`
in the Docker network `mars_analytics` (shared only with `db`; it is an ordinary bridge, not
`internal`, so that Docker publishes the port). Residual: that bridge has outbound access to the
internet (telemetry and update checks are switched off in Umami, and the stand showed one connection,
to the database, but a compromised Umami could open others). A `DOCKER-USER` egress rule for the
bridge was considered and NOT added (extra moving part on the firewall of the host); the container
is read-only, without capabilities and without access to the app, the secrets of the app or the `mars`
database. Also see the pre-release check of Docker 28 above.

**Rules of the Caddy blocks** (tested on the stand with the real Caddyfile): on `solindex.net` exactly
`GET`/`HEAD /_s/s.js` and `POST /_s/api/send` (body up to 8 KB, `413` above) reach Umami; other methods
on those two paths get `405`; every other path under `/_s/`, and every `/_s/` path on `api.solindex.net`
or while Umami is off, is Caddy's own `404`. On `stats.solindex.net`: the page and the login call need the
basic-auth password; panel API calls (`/api/*`, which carry Umami's bearer token) go to Umami, which
checks the token itself, but ONLY together with the cookie `__Host-stats_gate`. Caddy sets that cookie
(`Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=43200`, value `STATS_GATE_TOKEN`; the `__Host-`
prefix makes the browser accept it only with `Secure`, `Path=/` and no `Domain`) on every answer
that Umami gives to a request that passed basic auth, i.e. on the page load after the password prompt.
So a forged `Authorization: Bearer x` header alone opens nothing: without the cookie the request is
answered by basic auth (`401` with `WWW-Authenticate`), like any other. The cookie value is STATIC: the
same for every login and every browser, and `Max-Age` only tells the browser when to drop it; whoever
has seen the cookie once (a stolen device, a proxy that decrypts) can replay it with any bearer
token until `STATS_GATE_TOKEN` changes (it opens nothing alone: Umami's own login and token are still
needed, and the cookie is `HttpOnly`, `Secure`, `SameSite=Strict`). After 12 hours the browser drops
the cookie: reload the page, it sends the password again. The Caddy expression accepts the token only
when it is exactly 64 characters of `[0-9a-f]`; unset, short or anything else closes the bypass
completely. Neither cookie goes on to Umami (`header_up -Cookie` on both proxies; Umami keeps its
session in the browser's local storage, tested with Chromium). The login call is inside the gate (it also carries
`Bearer undefined`); Umami's own login is the second lock. `/api/send`, `/api/batch`, `/s.js`,
`/script.js` are `404` on the panel host, so events come only through the site host. After the
password, these stay `404` too: `/api/share*`, `/api/config`, `/api/scripts/*`, `/api/heartbeat`
(share links, telemetry and update endpoints are not wanted, the heartbeat is loopback only). `/api/*`
accepts only `GET`, `POST`, `PUT`, `DELETE` (others `405`). Any path with a dot segment (`.`, `..`,
also `%2e`, `%252e`) or a backslash (`\`, also the text `%5c` of a double-encoded one) is `400` on
the panel host and under `/_s/`, before anything else is looked at.
All `Access-Control-*` headers of Umami are stripped on every path. Caddy's own error answers
(`401` of basic auth, `413`, `502`, ...) go through `handle_errors` on both sites: no `Server`
header, HSTS and the security headers, and the `WWW-Authenticate` of a `401` is kept (tested).
Access logs delete `Authorization`, `Cookie` and, in answers, `Set-Cookie` (the gate token never
reaches a log). The panel is never framed: `X-Frame-Options: DENY` and a second
`Content-Security-Policy: frame-ancestors 'none'` next to Umami's own.

## Laptop + Tailscale Funnel

**Fallback, switched off.** This was the production setup until the move to the VPS (section
above); it stays documented and untouched in `deploy/laptop/` as the way back. The scheduled task
`MarsServerBackup` on the laptop is disabled: after the move the laptop data is stale, so
its backups are of no use (a fallback restores a fresh VPS dump there, see "Migration from the
laptop", step 6).

**Keep it switched off, and why.** Tailscale Funnel forwards every path from the whole
internet to port 8000 and cannot filter paths; none of the VPS protections exist here (no Caddy:
no URL/header/body limits, no unknown-Host handling, no Content-Security-Policy or HSTS headers,
no nftables limits; the application's own limiter covers only the API paths). The state to
keep:

- Funnel is OFF: `tailscale funnel status` shows nothing (`tailscale funnel reset` if it does).
- `ADMIN_TOKEN` in the laptop `.env` is EMPTY: without it the admin routes do not exist (`404`),
  which is then the only thing between the internet and the admin API.
- The `app` container is stopped (`docker compose stop app`), so two schedulers do not hit NASA
  and the old data does not get served by mistake.

To use the laptop as the fallback: restore a fresh VPS dump (step 6 of "Migration from the
laptop", "Restore" below), check that `ADMIN_TOKEN` is empty, start the stack, `tailscale funnel
--bg 8000`, then `uv run python deploy/smoke.py https://<funnel-host>` (an https address is
checked as public: the admin path must answer `404` and `/openapi.json` must not mention
`admin`) and the client-IP checks of "Tailscale Funnel". Turn Funnel off again afterwards.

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
`/docs` the Swagger UI (on the VPS only on the API host: the site host redirects `/docs`,
`/redoc` and `/openapi.json` there); `/api/*`, `/mars-photos/*`, `/health` are unchanged.

Check after a rollout: `uv run python deploy/smoke.py <url>` (covers `/` and `/developers`), then
open `/` in a browser and load a sol. If `/` answers 404 or the old developers page, the image
has no `dist/`: `docker compose exec app ls /app/frontend/dist` must show `index.html` and
`assets/`.

## Smoke test

From any machine with the repository and uv (outside the laptop is best: it also checks Funnel):

```
uv run python deploy/smoke.py https://mars-api.sungrazing-menkent.ts.net
```

About 45 requests (17 count against the per-IP limit of 60/min; one more when `/openapi.json`
redirects), redirects are not followed except that one. Checks:
`/health` 200; `/` 200 HTML containing `id="app"` (the Sol Index interface, not the old
developers page) and one `/assets/*.js` from it with `Cache-Control: immutable`; `/developers`
200 HTML without `id="app"`; `/llms.txt` 200 containing the base URL (`PUBLIC_BASE_URL` is set); `/health/sync` 200 or 503 (body printed, 503 is a warning, not a
failure); v1 photos Curiosity sol 1000 FHAZ = 2 photos dated 2015-05-30; v1 rovers = 4; v1
Perseverance manifest; v2 rovers = 4; v2 photo `per_page=1` and its `/image` redirect `302`;
`/api/v1/rovers/curiosity/` -> `307` with an `https://` `Location` (proves `X-Forwarded-Proto`
is trusted); `If-None-Match` -> `304`; unknown rover -> `400 {"errors": "Invalid Rover Name"}`;
an Opportunity sol 1 photo whose `images.full` points to our `/api/v2/photos/{id}/image?size=full`;
`/openapi.json` (one redirect hop to the API host is followed) does not contain `admin` or
`x-admin-token`, case-insensitively; the admin API answers `404` on an https (public)
address for `GET /api/v2/admin/sync/runs`, `//api/v2/Admin/sync/runs`,
`/api/v2/%61dmin/sync/runs` and `POST /api/v2/admin/sync`. For a local server (`http://127.0.0.1:8000`, or `--local` with https) the
admin path may also answer `401` or `403` (admin enabled, token required); `200` or a server
error fails in every mode.
The flag `--with-mer-image` adds a `GET` of that image (`200 image/jpeg`): it makes the server
download and convert a PDS file, so use it after deploying the MER stage, not routinely.
Exit code 0 when all pass, 1 otherwise.

Search rules (when `routes.json` and the search release are there): `/nope` is `404` with
`noindex`; `/rovers/curiosity/timeline` is `200` with its own title and canonical address;
`/robots.txt`, `/sitemap.xml`, each sitemap file and the first address of each answer `200`.
Against a version from before the search release (neither `/seo.json` nor `/robots.txt`, as after
a rollback) the check `robots.txt and sitemaps` passes as `NOT CHECKED: previous version` and the
404 page must equal the 200 page as before; only one of the two present fails. Right after a
release add `--require-search`: then a previous version fails too (the weekly release passes it for
the version it releases only, not for the one before it or after a rollback). A `5xx` from
`/robots.txt` always fails. The title check asks up to 3 times, because the app serves the plain page
when the page data is late; the output says when that happened. On `solindex.net` and
`api.solindex.net` a `robots.txt` without a `Sitemap` line always fails (`SITE_BASE_URL` missing);
on other hosts it means the setting is off and `/sitemap.xml` must answer `404`.

## Search engines

- **Ownership** is confirmed by a DNS TXT record on `solindex.net` (Google: done 2027-01-01). The
  record must stay: removing it loses the access to Search Console. Check it before any DNS move.
- **Sitemap:** submit `https://solindex.net/sitemap.xml` once, in Google Search Console
  ("Sitemaps") and in Yandex Webmaster ("Indexing", "Sitemap files"), after the release.
- **After a release:** `uv run python deploy/smoke.py --require-site-404 --require-search
  https://solindex.net`; `curl -s https://solindex.net/robots.txt` shows the `Sitemap` line; in the
  app log no warning about `seo.json` or `SITE_BASE_URL`. A week later: the sitemap is accepted,
  no crawl errors, the canonical chosen by the search engine is ours.
