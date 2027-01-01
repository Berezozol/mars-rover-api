"""Smoke test of a deployed Mars Rover API, run from any machine with network access.

Usage:
    uv run python deploy/smoke.py https://mars-api.example.ts.net

Needs only httpx and the standard library. Sends 28 to 32 requests, plus up to about 18 for the
search checks (robots.txt, the sitemap files and one address of each); 17 of them count against the
per-IP rate limit of 60/min; one more when /openapi.json redirects to the API host), never
follows redirects (except the one hop of the /openapi.json check). With --with-mer-image it
also fetches a full-size Opportunity image (a PDS download and conversion, one more request).

Two checks depend on where the server runs: a public https address must answer 404 for the
admin API (the proxy closes it); a local http address may also answer 401/403 when ADMIN_TOKEN
is set there. Force the local rules for an https address with --local.
The site 404 check (unknown path -> real 404, a route -> 200) runs only when the build publishes
/routes.json; a server whose frontend has no routes.json answers 200 for any path by design, so
the check is skipped there (and counts as passed) unless --require-site-404 is given: then a
missing routes.json fails it (use that once the frontend with routes.json is published, so a
frontend that stops emitting it is caught). Exit code 0 when every check passes, 1
otherwise.

Search engines: /nope must carry noindex, /rovers/curiosity/timeline its own title (and, with
SITE_BASE_URL set, its canonical address), /robots.txt, /sitemap.xml and the first address of each
sitemap file must answer 200. A PREVIOUS version (after a rollback) is recognised by having
neither: its build publishes no /seo.json AND the app has no /robots.txt; those checks are then
reported as not applied and the old rule (404 and 200 pages identical) holds. Only one of the two
present is a failure; a 5xx from /robots.txt is a failure too. The title and canonical address
are asked for up to 3 times (the app serves the plain page when the page data is late; the output
says when a retry was needed). --require-search fails a previous version too (use it after a
release).
On solindex.net and api.solindex.net a robots.txt without a Sitemap line is a failure (SITE_BASE_URL
did not reach the app); elsewhere it means the setting is off and the sitemap must answer 404.

Umami (deploy/README.md, section 12) is checked only on request, so that the smoke test stays green
before the rollout: --umami on adds 8 requests (the tracker and the closed paths of the site hosts,
the panel without a password, a forged gate cookie, a raw dot-segment path),
--umami off checks that all of it is closed (404) after a rollback.
Without the flag nothing about Umami is sent. The hosts are derived from the base URL (https only):
solindex.net, api.solindex.net, stats.solindex.net.

The path traversal check sends four deep `..` / `..%2f` probes raw (not normalised by the
client). A body containing "root:" always fails it. The /assets/... probes must answer 404 in
every state of the release (a missing asset is a 404 even on the old app); the probe outside
/assets must answer 404 only when routes.json is published or --require-site-404 is given
(before that the app answers 200 with index.html for any non-asset path, by design).
"""

from __future__ import annotations

import argparse
import html
import http.client
import json
import re
import sys
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

V1_PHOTOS = "/mars-photos/api/v1/rovers/curiosity/photos?sol=1000&camera=fhaz&api_key=DEMO_KEY"
V1_ROVERS = "/api/v1/rovers"
V1_MANIFEST = "/api/v1/manifests/perseverance"
V1_UNKNOWN_ROVER = "/api/v1/rovers/notarover/photos?sol=1000"
V1_TRAILING_SLASH = "/api/v1/rovers/curiosity/"
V2_ROVERS = "/api/v2/rovers"
V2_PHOTOS = "/api/v2/rovers/curiosity/photos?per_page=1"
V2_MER_PHOTOS = "/api/v2/rovers/opportunity/photos?sol=1&per_page=1"
ADMIN_PATH = "/api/v2/admin/sync/runs"
# Words that must not appear anywhere in the public OpenAPI document (case-insensitive).
OPENAPI_FORBIDDEN = ("admin", "x-admin-token")
# Sent raw (see Smoke._raw_get): a server must answer 404, never a file outside the build. Eight
# levels is deeper than any real directory layout (/srv/www/<tag>/assets), so a server that
# walks the path would reach /etc/passwd; the last probe climbs one level inside the build.
PATH_TRAVERSAL_PROBES = (
    "/assets/" + "../" * 8 + "etc/passwd",
    "/assets/" + "..%2f" * 8 + "etc%2fpasswd",
    "/" + "..%2f" * 8 + "etc%2fpasswd",
    "/assets/..%2findex.html",
)
EXPECTED_ROVERS = {"curiosity", "opportunity", "perseverance", "spirit"}
# v2 also lists the Ingenuity helicopter (stage 12); v1 keeps the original four.
EXPECTED_V2_ROVERS = EXPECTED_ROVERS | {"ingenuity"}
# The production hosts: SITE_BASE_URL must be set there, with this value.
SITE_HOSTS = ("solindex.net", "api.solindex.net")
SITE_ORIGIN = "https://solindex.net"
TIMELINE_PATH = "/rovers/curiosity/timeline"
# The app serves the plain page when the page data misses its 300 ms budget: ask again.
TITLE_TRIES = 3
TITLE_RETRY_SECONDS = 1.0


class CheckFailed(Exception):
    """A check found the deployment misbehaving."""


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def _title(page: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def _tag_value(page: str, tag: str, key: str, wanted: str, attr: str) -> str:
    """`attr` of the first `<tag key="wanted" ...>`, whatever the order of the attributes."""
    for found in re.findall(rf"<{tag}\b[^>]*>", page, re.IGNORECASE):
        if re.search(rf'\b{key}="{wanted}"', found, re.IGNORECASE):
            value = re.search(rf'\b{attr}="([^"]*)"', found, re.IGNORECASE)
            return html.unescape(value.group(1)) if value else ""
    return ""


def _locs(xml: str) -> list[str]:
    return [html.unescape(x.strip()) for x in re.findall(r"<loc>([^<]*)</loc>", xml)]


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _path(url: str) -> str:
    """Path and query of an absolute address: it is requested from the tested host."""
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise CheckFailed(f"body is not JSON: {response.text[:200]!r}") from exc


def _status(response: httpx.Response, *expected: int) -> None:
    if response.status_code in expected:
        return
    hint = ""
    if response.status_code == 429:
        hint = f" (rate limited, Retry-After: {response.headers.get('retry-after')})"
    raise CheckFailed(
        f"HTTP {response.status_code}, expected {' or '.join(map(str, expected))}{hint}; "
        f"body: {response.text[:200]!r}"
    )


class Smoke:
    def __init__(
        self,
        base_url: str,
        timeout: float,
        local: bool = False,
        require_site_404: bool = False,
        umami: str | None = None,
        require_search: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.umami = umami
        self.https = urlsplit(self.base_url).scheme == "https"
        # Public mode: the admin API must be closed from outside (404 from the proxy).
        self.public = self.https and not local
        self.client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": "mars-rover-api-smoke/1.0"},
        )
        self.require_site_404 = require_site_404
        self.require_search = require_search
        self.site_host = urlsplit(self.base_url).hostname in SITE_HOSTS
        self._search: tuple[bool, httpx.Response] | None = None
        self.requests = 0
        self.failures = 0
        self.photo_id: int | None = None
        self.mer_photo_id: int | None = None

    def get(self, path: str, headers: dict[str, str] | None = None) -> httpx.Response:
        self.requests += 1
        return self.client.get(path, headers=headers)

    def run(self, name: str, check: Callable[[], str]) -> None:
        try:
            detail = check()
        except CheckFailed as exc:
            self.failures += 1
            print(f"FAIL  {name}: {exc}")
        except (httpx.HTTPError, KeyError, TypeError, AttributeError, ValueError) as exc:
            # Network errors and response shapes the checks did not expect.
            self.failures += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok    {name}" + (f": {detail}" if detail else ""))

    # --- checks ------------------------------------------------------------------------------

    def health(self) -> str:
        r = self.get("/health")
        _status(r, 200)
        body = _json(r)
        _expect(body == {"status": "ok", "db": "ok"}, f"unexpected body {body}")
        return ""

    def home_page(self) -> str:
        r = self.get("/")
        _status(r, 200)
        ctype = r.headers.get("content-type", "")
        _expect(ctype.startswith("text/html"), f"content-type {ctype!r}, expected text/html")
        _expect('id="app"' in r.text, 'no id="app": image built without the frontend dist?')
        match = re.search(r'src="(/assets/[^"]+\.js)"', r.text)
        _expect(match is not None, "no /assets/*.js script in index.html")
        asset = self.get(match.group(1))
        _status(asset, 200)
        cache = asset.headers.get("cache-control", "")
        _expect("immutable" in cache, f"{match.group(1)}: Cache-Control {cache!r}, no immutable")
        return f"{len(r.content)} bytes, asset {match.group(1)}"

    def _routes_published(self) -> bool:
        """True when the build publishes /routes.json (unknown paths then answer 404)."""
        r = self.get("/routes.json")
        table: Any = None
        if r.status_code == 200:
            try:
                table = r.json()
            except ValueError:
                table = None  # a server without the file answers 200 with index.html
        return isinstance(table, dict) and table.get("version") == 1 and bool(table.get("routes"))

    def _raw_get(self, path: str, base_url: str | None = None) -> tuple[int, bytes]:
        """GET with the path exactly as written (httpx would resolve `/assets/../..`)."""
        self.requests += 1
        parts = urlsplit(base_url or self.base_url)
        cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        conn = cls(parts.hostname or "", parts.port, timeout=self.client.timeout.read)
        try:
            conn.putrequest("GET", path, skip_accept_encoding=True)
            conn.putheader("User-Agent", "mars-rover-api-smoke/1.0")
            conn.endheaders()
            resp = conn.getresponse()
            return resp.status, resp.read(65536)
        finally:
            conn.close()

    def path_traversal(self) -> str:
        # Never file content, whatever the state of the release. A 404 is required only when
        # the build publishes routes.json (or with --require-site-404): before that the app
        # answers 200 with index.html for any path outside /assets, by design.
        strict = self.require_site_404 or self._routes_published()
        seen = []
        for path in PATH_TRAVERSAL_PROBES:
            status, body = self._raw_get(path)
            text = body.decode("utf-8", "replace")
            _expect("root:" not in text, f"{path}: the body looks like /etc/passwd")
            _expect(status < 500, f"{path}: HTTP {status}")
            if strict or path.startswith("/assets/"):
                _expect(status == 404, f"{path}: HTTP {status}, want 404")
            seen.append(str(status))
        return "/".join(seen) + (
            "" if strict else " (404 required under /assets only: no routes.json)"
        )

    def _search_state(self) -> tuple[bool, httpx.Response]:
        """(build publishes /seo.json, the answer to /robots.txt); asked once."""
        if self._search is None:
            seo: Any = None
            r = self.get("/seo.json")
            if r.status_code == 200:
                try:
                    seo = r.json()
                except ValueError:
                    seo = None  # a server without the file answers 200 with index.html
            published = isinstance(seo, dict) and seo.get("version") == 1
            self._search = (published, self.get("/robots.txt"))
        return self._search

    def _previous_version(self) -> bool:
        """Neither /seo.json nor /robots.txt: a version from before the search release."""
        published, robots = self._search_state()
        html_page = robots.headers.get("content-type", "").startswith("text/html")
        absent = robots.status_code == 404 or (robots.status_code == 200 and html_page)
        previous = not published and absent
        if previous and self.require_search:
            raise CheckFailed(
                "no /seo.json and no /robots.txt: this is a previous version "
                "(--require-search was given)"
            )
        return previous

    def site_404(self) -> str:
        if not self._routes_published():
            if self.require_site_404:
                raise CheckFailed("no routes.json published (--require-site-404 was given)")
            return "skipped: no routes.json published, unknown paths answer 200 by design"
        unknown = self.get("/nope")
        _status(unknown, 404)
        _expect(
            'id="app"' in unknown.text,
            "/nope: the 404 body is not the web interface (no id=app)",
        )
        route = self.get(TIMELINE_PATH)
        _status(route, 200)
        _expect('id="app"' in route.text, f"{TIMELINE_PATH}: body is not index.html")
        statuses = f"/nope -> 404, {TIMELINE_PATH} -> 200"
        if self._previous_version():
            _expect(unknown.text == route.text, "the 404 and the 200 page are different index.html")
            return f"{statuses}, same index.html (previous version: no page data expected)"
        robots_meta = _tag_value(unknown.text, "meta", "name", "robots", "content")
        _expect("noindex" in robots_meta.lower(), "/nope: no meta robots noindex")
        home = self.get("/")
        _status(home, 200)
        other_titles = (_title(home.text), _title(unknown.text))
        canonical_wanted = bool(re.search(r"(?im)^sitemap:", self._search_state()[1].text))
        tries = 1
        while True:
            problem = self._page_data_problem(route.text, other_titles, canonical_wanted)
            if not problem or tries == TITLE_TRIES:
                break
            time.sleep(TITLE_RETRY_SECONDS)
            route = self.get(TIMELINE_PATH)
            _status(route, 200)
            tries += 1
        _expect(
            not problem,
            f"{problem} after {tries} tries; page data not added "
            "(seo.json, the markers in index.html, the database)",
        )
        retried = f" (needed {tries} tries: page data was late)" if tries > 1 else ""
        return f"{statuses}, noindex and own title{retried}"

    def _page_data_problem(
        self, page: str, other_titles: tuple[str, str], canonical_wanted: bool
    ) -> str:
        """What the timeline page lacks of its own head; empty when it is complete."""
        title = _title(page)
        if not title or title in other_titles:
            return f"{TIMELINE_PATH}: no title of its own ({title!r})"
        canonical = _tag_value(page, "link", "rel", "canonical", "href")
        if canonical_wanted and urlsplit(canonical).path != TIMELINE_PATH:
            return f"{TIMELINE_PATH}: canonical {canonical!r}"
        return ""

    def search_files(self) -> str:
        if self._previous_version():
            return (
                "NOT CHECKED: previous version (no /seo.json, no /robots.txt), "
                "expected only after a rollback"
            )
        published, robots = self._search_state()
        _status(robots, 200)
        ctype = robots.headers.get("content-type", "")
        _expect(ctype.startswith("text/plain"), f"/robots.txt content-type {ctype!r}")
        _expect(published, "/robots.txt is served but the build publishes no /seo.json")
        line = re.search(r"(?im)^sitemap:[ \t]*(\S+)", robots.text)
        if line is None:
            _expect(
                not (self.site_host or self.require_search),
                "/robots.txt has no Sitemap line: SITE_BASE_URL did not reach the app",
            )
            _status(self.get("/sitemap.xml"), 404)
            return "SITE_BASE_URL not set: no Sitemap line, /sitemap.xml -> 404"
        origin = _origin(line.group(1))
        if self.site_host:
            _expect(origin == SITE_ORIGIN, f"Sitemap line points to {origin}, not {SITE_ORIGIN}")
        _expect(_path(line.group(1)) == "/sitemap.xml", f"Sitemap line {line.group(1)!r}")

        def locs_of(path: str) -> list[str]:
            r = self.get(path)
            _expect(r.status_code == 200, f"{path}: HTTP {r.status_code}, want 200")
            ctype = r.headers.get("content-type", "")
            _expect("xml" in ctype, f"{path}: content-type {ctype!r}, expected XML")
            locs = _locs(r.text)
            _expect(bool(locs), f"{path}: no addresses")
            _expect(_origin(locs[0]) == origin, f"{path}: {locs[0]!r} is not under {origin}")
            return locs

        files = [_path(loc) for loc in locs_of("/sitemap.xml")]
        _expect("/sitemaps/pages.xml" in files, f"no /sitemaps/pages.xml in the index: {files}")
        for name in files:
            first = _path(locs_of(name)[0])
            status = self.get(first).status_code
            _expect(status == 200, f"{first} (first address of {name}): HTTP {status}, want 200")
        return f"robots.txt, {len(files)} sitemap files, first address of each -> 200"

    def developers_page(self) -> str:
        r = self.get("/developers")
        _status(r, 200)
        ctype = r.headers.get("content-type", "")
        _expect(ctype.startswith("text/html"), f"content-type {ctype!r}, expected text/html")
        _expect('id="app"' not in r.text, "/developers serves the interface, not the dev page")
        return f"{len(r.content)} bytes"

    def llms_txt(self) -> str:
        r = self.get("/llms.txt")
        _status(r, 200)
        _expect(
            self.base_url in r.text,
            f"/llms.txt does not contain {self.base_url}: PUBLIC_BASE_URL unset or wrong "
            "(when smoke-testing a local address against a production .env this is expected)",
        )
        return ""

    def health_sync(self) -> str:
        r = self.get("/health/sync")
        # 503 means stale data: worth a look, but the deployment itself answers correctly.
        _status(r, 200, 503)
        body = _json(r)
        print(f"      /health/sync -> {r.status_code} {json.dumps(body)}")
        return "data is fresh" if r.status_code == 200 else "WARNING: data is stale (503)"

    def v1_photos(self) -> str:
        r = self.get(V1_PHOTOS)
        _status(r, 200)
        photos = _json(r).get("photos")
        _expect(isinstance(photos, list), "no 'photos' list")
        _expect(len(photos) == 2, f"{len(photos)} photos, expected 2")
        dates = {p.get("earth_date") for p in photos}
        _expect(dates == {"2015-05-30"}, f"earth_date {sorted(map(str, dates))}, want 2015-05-30")
        return "2 photos, earth_date 2015-05-30"

    def v1_rovers(self) -> str:
        r = self.get(V1_ROVERS)
        _status(r, 200)
        rovers = _json(r).get("rovers")
        _expect(isinstance(rovers, list), "no 'rovers' list")
        names = {str(x.get("name", "")).lower() for x in rovers}
        _expect(names == EXPECTED_ROVERS, f"rovers {sorted(names)}")
        return "4 rovers"

    def v1_manifest(self) -> str:
        r = self.get(V1_MANIFEST)
        _status(r, 200)
        manifest = _json(r).get("photo_manifest")
        _expect(isinstance(manifest, dict), "no 'photo_manifest' object")
        _expect(manifest.get("name") == "Perseverance", f"name {manifest.get('name')!r}")
        sols = manifest.get("photos")
        _expect(isinstance(sols, list) and sols, "empty 'photos' in manifest")
        return f"max_sol {manifest.get('max_sol')}, total_photos {manifest.get('total_photos')}"

    def v2_rovers(self) -> str:
        r = self.get(V2_ROVERS)
        _status(r, 200)
        items = _json(r).get("items")
        _expect(isinstance(items, list), "no 'items' list")
        ids = {x.get("id") for x in items}
        _expect(ids == EXPECTED_V2_ROVERS, f"rovers {sorted(map(str, ids))}")
        return f"{len(EXPECTED_V2_ROVERS)} rovers"

    def v2_photos(self) -> str:
        r = self.get(V2_PHOTOS)
        _status(r, 200)
        body = _json(r)
        items = body.get("items")
        _expect(isinstance(items, list) and len(items) == 1, f"items {items!r}, expected 1")
        self.photo_id = items[0]["id"]
        return f"photo id {self.photo_id}, total {body.get('total')}"

    def v2_image_redirect(self) -> str:
        _expect(self.photo_id is not None, "skipped: no photo id from the previous check")
        r = self.get(f"/api/v2/photos/{self.photo_id}/image")
        _status(r, 302)
        location = r.headers.get("location", "")
        _expect(location.startswith(("https://", "http://")), f"Location {location!r}")
        return location

    def v2_mer_full(self) -> str:
        r = self.get(V2_MER_PHOTOS)
        _status(r, 200)
        items = _json(r).get("items")
        _expect(isinstance(items, list) and len(items) == 1, f"items {items!r}, expected 1")
        self.mer_photo_id = items[0]["id"]
        full = items[0]["images"]["full"]
        path = f"/api/v2/photos/{self.mer_photo_id}/image"
        _expect(
            urlsplit(full).path == path and "size=full" in full,
            f"images.full {full!r}, expected our {path}?size=full",
        )
        return full

    def v2_mer_image(self) -> str:
        _expect(self.mer_photo_id is not None, "skipped: no MER photo id from the previous check")
        r = self.get(f"/api/v2/photos/{self.mer_photo_id}/image?size=full")
        _status(r, 200)
        ctype = r.headers.get("content-type", "")
        _expect(ctype.startswith("image/jpeg"), f"content-type {ctype!r}, expected image/jpeg")
        _expect(r.content[:2] == b"\xff\xd8", "body is not a JPEG")
        return f"{len(r.content)} bytes"

    def v1_trailing_slash(self) -> str:
        r = self.get(V1_TRAILING_SLASH)
        _status(r, 307)
        location = r.headers.get("location", "")
        _expect(bool(location), "no Location header")
        if self.https:
            # http here means the proxy's X-Forwarded-Proto is not trusted (FORWARDED_ALLOW_IPS).
            _expect(location.startswith("https://"), f"Location {location!r} is not https")
        return location

    def etag_not_modified(self) -> str:
        first = self.get(V2_ROVERS)
        _status(first, 200)
        etag = first.headers.get("etag")
        _expect(bool(etag), "no ETag header")
        second = self.get(V2_ROVERS, headers={"If-None-Match": etag})
        _status(second, 304)
        return f"ETag {etag}"

    def openapi_hides_admin(self) -> str:
        r = self.get("/openapi.json")
        hops = ""
        if r.status_code in (301, 302, 307, 308):
            # The web-interface host sends /openapi.json to the API host: follow that one hop.
            location = r.headers.get("location", "")
            _expect(location.startswith("https://"), f"redirect Location {location!r}")
            self.requests += 1
            r = self.client.get(location)
            hops = f" (via redirect to {urlsplit(location).netloc})"
        _status(r, 200)
        text = r.text.lower()
        found = [word for word in OPENAPI_FORBIDDEN if word in text]
        _expect(not found, f"/openapi.json mentions {found}: admin routes leak into the schema")
        _json(r)
        return f"{len(r.content)} bytes, no admin{hops}"

    def admin_closed(self) -> str:
        # Several spellings: the proxy rule must be tolerant of case, repeated slashes and
        # percent-encoding, and a write method must not get through either. Each path is sent
        # exactly as written here (checked on the request that went out).
        probes = [
            ("GET", ADMIN_PATH),
            ("GET", "//api/v2/Admin/sync/runs"),
            ("GET", "/api/v2/%61dmin/sync/runs"),
            ("POST", "/api/v2/admin/sync"),
        ]
        seen = []
        for method, path in probes:
            self.requests += 1
            # A full URL: with a relative one httpx joins it to base_url and rewrites a leading
            # "//" (the second slash turns the next segment into a host name), so the double
            # slash would never reach the server.
            r = self.client.request(method, self.base_url + path)
            sent = r.request.url.raw_path.decode("ascii")
            _expect(sent == path, f"{method} {path}: the client sent {sent!r} instead")
            seen.append(str(r.status_code))
            if self.public:
                _expect(r.status_code == 404, f"{method} {path}: HTTP {r.status_code}, want 404")
            else:
                # Local server: 404 (admin off) or 401/403 (admin on, token required).
                _expect(
                    r.status_code in (401, 403, 404),
                    f"{method} {path}: HTTP {r.status_code}, want 401/403/404",
                )
        return "/".join(seen)

    # --- Umami (only with --umami) ------------------------------------------------------------

    def _umami_hosts(self) -> tuple[str, str, str]:
        """(site, api, stats) base URLs derived from the base URL host."""
        host = urlsplit(self.base_url).hostname or ""
        site = host.removeprefix("api.")
        return f"https://{site}", f"https://api.{site}", f"https://stats.{site}"

    def _abs(self, method: str, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
        self.requests += 1
        return self.client.request(method, url, headers=headers)

    def umami_script(self) -> str:
        site, api, _ = self._umami_hosts()
        r = self._abs("GET", f"{site}/_s/s.js")
        if self.umami == "off":
            _status(r, 404)
        else:
            _status(r, 200)
            ctype = r.headers.get("content-type", "")
            _expect("javascript" in ctype, f"/_s/s.js content-type {ctype!r}, expected JavaScript")
            _expect("umami" in r.text.lower(), "/_s/s.js is not the tracker script")
        other = self._abs("GET", f"{api}/_s/s.js")
        _status(other, 404)
        return "site host and API host"

    def umami_send_closed_to_get(self) -> str:
        site, _, _ = self._umami_hosts()
        r = self._abs("GET", f"{site}/_s/api/send")
        if self.umami == "off":
            _status(r, 404)
        else:
            _status(r, 404, 405)
        return f"HTTP {r.status_code}"

    def umami_other_paths(self) -> str:
        site, _, _ = self._umami_hosts()
        r = self._abs("GET", f"{site}/_s/anything")
        _status(r, 404)
        return ""

    def umami_panel_locked(self) -> str:
        _, _, stats = self._umami_hosts()
        r = self._abs("GET", f"{stats}/")
        if self.umami == "off":
            _status(r, 404)
            return "404 (off)"
        _status(r, 401)
        _expect(
            "www-authenticate" in r.headers, "401 without WWW-Authenticate (not from basic auth?)"
        )
        # A made-up bearer token without the gate cookie must not open the panel API.
        b = self._abs("GET", f"{stats}/api/websites", headers={"Authorization": "Bearer x"})
        _status(b, 401)
        _expect("www-authenticate" in b.headers, "bearer bypass answered by Umami, not by Caddy")
        # A bearer token with a forged gate cookie (old and new name, made-up value) is no better.
        forged = "a" * 64
        f = self._abs(
            "GET",
            f"{stats}/api/websites",
            headers={
                "Authorization": "Bearer x",
                "Cookie": f"stats_gate={forged}; __Host-stats_gate={forged}",
            },
        )
        _status(f, 401)
        _expect("www-authenticate" in f.headers, "a forged gate cookie got past Caddy's lock")
        return "401 with and without a bearer header, also with a forged gate cookie"

    def umami_dot_segments(self) -> str:
        # Sent raw: httpx (like a browser) would resolve the dots before they leave the client.
        site, _, _ = self._umami_hosts()
        status, _ = self._raw_get("/_s/./s.js", base_url=site)
        _expect(
            status in (400, 404) if self.umami == "off" else status == 400,
            f"/_s/./s.js: HTTP {status}, want 400",
        )
        return f"HTTP {status}"

    def v1_unknown_rover(self) -> str:
        r = self.get(V1_UNKNOWN_ROVER)
        _status(r, 400)
        body = _json(r)
        _expect(body == {"errors": "Invalid Rover Name"}, f"body {body}")
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test of a deployed Mars Rover API.")
    parser.add_argument("base_url", help="for example https://mars-api.example.ts.net")
    parser.add_argument(
        "--with-mer-image",
        action="store_true",
        help="also GET the full-size Opportunity image (PDS download and conversion, slow)",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="treat the target as a local server even over https (admin may answer 401/403)",
    )
    parser.add_argument(
        "--require-site-404",
        action="store_true",
        help="fail the site 404 check when /routes.json is not published (instead of skipping it)",
    )
    parser.add_argument(
        "--require-search",
        action="store_true",
        help="fail when the server is a version without /seo.json and /robots.txt (use after a "
        "release), and require a Sitemap line in robots.txt",
    )
    parser.add_argument(
        "--umami",
        choices=("on", "off"),
        help="also check Umami: 'on' = enabled (tracker served, panel locked), 'off' = all closed "
        "(404); https only; without the flag nothing about Umami is checked",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="seconds per request")
    args = parser.parse_args(argv)

    if urlsplit(args.base_url).scheme not in ("http", "https"):
        parser.error("base_url must start with http:// or https://")

    if args.umami and urlsplit(args.base_url).scheme != "https":
        parser.error("--umami needs an https base_url (the hosts are derived from its name)")

    smoke = Smoke(
        args.base_url,
        args.timeout,
        local=args.local,
        require_site_404=args.require_site_404,
        umami=args.umami,
        require_search=args.require_search,
    )
    print(f"Smoke test of {smoke.base_url}")
    redirect_name = "v1 trailing slash -> 307" + (" to https" if smoke.https else "")
    checks: list[tuple[str, Callable[[], str]]] = [
        ("GET /health -> 200", smoke.health),
        ("GET / -> 200 text/html", smoke.home_page),
        ("unknown site path -> 404, route -> 200 (when routes.json exists)", smoke.site_404),
        ("robots.txt and sitemaps", smoke.search_files),
        ("path traversal probes -> no file content, 404", smoke.path_traversal),
        ("GET /developers -> 200 text/html", smoke.developers_page),
        ("GET /llms.txt contains the base URL", smoke.llms_txt),
        ("GET /health/sync -> 200 or 503", smoke.health_sync),
        ("v1 photos curiosity sol=1000 camera=fhaz", smoke.v1_photos),
        ("v1 rovers", smoke.v1_rovers),
        ("v1 manifest perseverance", smoke.v1_manifest),
        ("v2 rovers", smoke.v2_rovers),
        ("v2 photos per_page=1", smoke.v2_photos),
        ("v2 image redirect -> 302", smoke.v2_image_redirect),
        ("v2 opportunity images.full is ours", smoke.v2_mer_full),
        (redirect_name, smoke.v1_trailing_slash),
        ("If-None-Match -> 304", smoke.etag_not_modified),
        ("v1 unknown rover -> 400", smoke.v1_unknown_rover),
        ("/openapi.json has no admin routes", smoke.openapi_hides_admin),
        (
            "admin API closed -> 404" if smoke.public else "admin API closed -> 404/401/403",
            smoke.admin_closed,
        ),
    ]
    if args.with_mer_image:
        checks.append(("v2 opportunity full image -> 200 jpeg", smoke.v2_mer_image))
    if args.umami:
        state = "enabled" if args.umami == "on" else "disabled (404)"
        checks += [
            (f"Umami {state}: /_s/s.js on the site host, 404 on the API host", smoke.umami_script),
            ("Umami: GET /_s/api/send -> 404/405", smoke.umami_send_closed_to_get),
            ("Umami: /_s/anything -> 404", smoke.umami_other_paths),
            ("Umami: stats host without a password", smoke.umami_panel_locked),
            ("Umami: raw /_s/./s.js is refused", smoke.umami_dot_segments),
        ]
    else:
        print("Umami checks skipped (--umami not given)")
    with smoke.client:
        for name, check in checks:
            smoke.run(name, check)

    total = len(checks)
    print(f"\n{total - smoke.failures}/{total} checks passed, {smoke.requests} requests sent.")
    return 1 if smoke.failures else 0


if __name__ == "__main__":
    sys.exit(main())
