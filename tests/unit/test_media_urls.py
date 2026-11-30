"""`safe_media_url` (docs/proposals/media-url-allowlist.md, AC-1 ... AC-4, AC-9).

The function returns the input string unchanged when it is an https URL on an allowed host,
otherwise ``None``. No database, no network.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.sources.urls import (
    DOSSIER_HOST_SUFFIXES,
    MAX_MEDIA_URL_LENGTH,
    MEDIA_HOST_SUFFIXES,
    safe_media_url,
)

pytestmark = pytest.mark.unit

UPSTREAM = Path(__file__).resolve().parent.parent / "fixtures" / "upstream"
LIMIT_PREFIX = "https://mars.nasa.gov/"


def test_media_host_suffixes_are_nasa_only() -> None:
    assert MEDIA_HOST_SUFFIXES == ("nasa.gov",)


def test_dossier_host_suffixes_are_nasa_and_pds_geosciences() -> None:
    assert DOSSIER_HOST_SUFFIXES == ("nasa.gov", "pds-geosciences.wustl.edu")


def test_max_media_url_length_is_2048() -> None:
    assert MAX_MEDIA_URL_LENGTH == 2048


@pytest.mark.parametrize(
    "url",
    [
        "https://mars.nasa.gov/a.jpg",
        "https://mars.jpl.nasa.gov/msl-raw-images/proj/msl/redops/ods/surface/sol/a.jpg",
        "https://planetarydata.jpl.nasa.gov/img/data/mer/mer2no_0xxx/browse/a.img.jpg",
        "https://mars.nasa.gov:443/a.jpg",
        "https://MARS.NASA.GOV/a.jpg",
        "https://Mars.Nasa.Gov/Mixed/Case.JPG?x=1&y=2#frag",
        "https://nasa.gov/a.jpg",
        "https://science.nasa.gov/a.jpg",
    ],
    ids=[
        "mars",
        "mars-jpl",
        "planetarydata",
        "port-443",
        "host-upper-case",
        "mixed-case-query-fragment",
        "apex-domain",
        "other-subdomain",
    ],
)
def test_ac1_allowed_https_url_is_returned_unchanged(url: str) -> None:
    assert safe_media_url(url) == url


def test_ac1_url_of_exactly_max_length_is_allowed() -> None:
    url = LIMIT_PREFIX + "a" * (MAX_MEDIA_URL_LENGTH - len(LIMIT_PREFIX))
    assert len(url) == MAX_MEDIA_URL_LENGTH

    assert safe_media_url(url) == url


@pytest.mark.parametrize(
    "value",
    [
        "http://mars.nasa.gov/a.jpg",
        "ftp://mars.nasa.gov/a.jpg",
        "javascript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD4=",
        "/a.jpg",
        "//mars.nasa.gov/a.jpg",
        "",
        None,
    ],
    ids=[
        "http",
        "ftp",
        "javascript",
        "data",
        "relative-path",
        "scheme-relative",
        "empty",
        "none",
    ],
)
def test_ac2_non_https_or_missing_value_gives_none(value: str | None) -> None:
    assert safe_media_url(value) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/a.jpg",
        "https://nasa.gov.evil.com/",
        "https://evilnasa.gov/",
        "https://mars.nasa.gov@evil.com/",
        "https://user:pw@mars.nasa.gov/",
        "https://mars.nasa.gov:8443/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://mars.nasa.gov.evil.com/a.jpg",
        "https://pds-geosciences.wustl.edu.evil.com/a.pdf",
        "https://wustl.edu/a.pdf",
        "https://evil-pds-geosciences.wustl.edu/a.pdf",
        "https://pds-geosciences.wustl.edu/m2020/a.jpg",
        "https://sub.pds-geosciences.wustl.edu/a.jpg",
    ],
    ids=[
        "foreign-host",
        "allowed-name-as-subdomain-label",
        "suffix-without-dot",
        "userinfo-before-foreign-host",
        "userinfo-before-allowed-host",
        "foreign-port",
        "ipv4",
        "ipv6",
        "allowed-host-as-prefix",
        "pds-host-as-prefix",
        "pds-parent-domain",
        "pds-suffix-without-dot",
        "pds-host-is-not-a-media-host",
        "pds-subdomain-is-not-a-media-host",
    ],
)
def test_ac3_foreign_or_lookalike_host_gives_none(url: str) -> None:
    assert safe_media_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com%2F.nasa.gov/",
        "https://evil.com%40.nasa.gov/",
        "https://evil.com;.nasa.gov/",
        "https://%65vil.nasa.gov/",
        "https://a_b.nasa.gov/",
        "https://.nasa.gov/",
        "https://a..nasa.gov/",
        "https://a!b.nasa.gov/",
    ],
    ids=[
        "percent-2f",
        "percent-40",
        "semicolon",
        "percent-encoded-letter",
        "underscore",
        "empty-first-label",
        "empty-middle-label",
        "exclamation",
    ],
)
@pytest.mark.parametrize(
    "suffixes", [MEDIA_HOST_SUFFIXES, DOSSIER_HOST_SUFFIXES], ids=["media", "dossier"]
)
def test_host_with_characters_outside_ldh_gives_none(url: str, suffixes: tuple[str, ...]) -> None:
    """The host must match [a-z0-9-]+(.[a-z0-9-]+)* after lower-casing, for both lists."""
    assert safe_media_url(url, host_suffixes=suffixes) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://pds-geosciences.wustl.edu/m2020/urn-nasa-pds-mars2020_sample_dossier/a.pdf#page=3",
        "https://PDS-Geosciences.WUSTL.edu/a.pdf",
        "https://pds-geosciences.wustl.edu:443/a.pdf",
        "https://mars.nasa.gov/a.pdf",
    ],
    ids=["pds", "pds-upper-case", "pds-port-443", "nasa"],
)
def test_dossier_list_allows_pds_geosciences_and_nasa(url: str) -> None:
    assert safe_media_url(url, host_suffixes=DOSSIER_HOST_SUFFIXES) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://pds-geosciences.wustl.edu.evil.com/a.pdf",
        "https://wustl.edu/a.pdf",
        "https://evil-pds-geosciences.wustl.edu/a.pdf",
        "http://pds-geosciences.wustl.edu/a.pdf",
        "https://evil.com/a.pdf",
    ],
    ids=["pds-as-prefix", "pds-parent", "pds-suffix-without-dot", "pds-http", "foreign"],
)
def test_dossier_list_rejects_lookalikes_and_http(url: str) -> None:
    assert safe_media_url(url, host_suffixes=DOSSIER_HOST_SUFFIXES) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://mars.nasa.gov/a b.jpg",
        "https://mars.nasa.gov/a\t.jpg",
        "https://mars.nasa.gov/a\n.jpg",
        "https://mars.nasa.gov/a\r\n.jpg",
        "https://mars.nasa.gov/a\x00.jpg",
        " https://mars.nasa.gov/a.jpg",
        "https://mars.nasa.gov/a.jpg ",
        "https://mars.nasa.gov\\@evil.com/",
        "https://mars.nasa.gov/a\\b.jpg",
        "https://mаrs.nasa.gov/",
        LIMIT_PREFIX + "a" * (MAX_MEDIA_URL_LENGTH - len(LIMIT_PREFIX) + 1),
    ],
    ids=[
        "space",
        "tab",
        "newline",
        "crlf",
        "nul",
        "leading-space",
        "trailing-space",
        "backslash-in-authority",
        "backslash-in-path",
        "cyrillic-a-in-host",
        "longer-than-limit",
    ],
)
def test_ac4_whitespace_backslash_non_ascii_or_overlong_gives_none(url: str) -> None:
    assert safe_media_url(url) is None


@pytest.mark.parametrize("value", [123, b"https://mars.nasa.gov/a.jpg", ["https://mars.nasa.gov/"]])
def test_ac2_non_string_value_gives_none(value: Any) -> None:
    assert safe_media_url(value) is None


# --- AC-9: everything already recorded passes ---------------------------------------------


# Keys whose values are image or link fields of the feed items (the URLs we store).
_STORED_KEYS = {"https_url", "link", "full_res", "small", "medium", "large"}


def _stored_urls(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            # MSL: `url` (plain http) is only a fallback for a missing `https_url`.
            if key == "url" and "https_url" not in value and isinstance(item, str):
                yield item
            elif key in _STORED_KEYS and isinstance(item, str):
                if item.startswith(("http://", "https://")):
                    yield item
            else:
                yield from _stored_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _stored_urls(item)


def _recorded_files() -> list[Path]:
    """Recorded photo-feed fixtures (MSL items, M2020 and Ingenuity images; no synthetic ones)."""
    return sorted(
        path for feed in ("msl", "m2020", "ingenuity") for path in (UPSTREAM / feed).rglob("*.json")
    )


@pytest.mark.parametrize(
    "path", _recorded_files(), ids=lambda p: p.relative_to(UPSTREAM).as_posix()
)
def test_ac9_every_stored_url_of_recorded_feed_fixture_is_allowed(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    rejected = [url for url in _stored_urls(document) if safe_media_url(url) is None]

    assert rejected == []


def test_ac9_recorded_fixtures_contain_urls_to_check() -> None:
    """Guard against a vacuous AC-9: the walk must see MSL, M2020 and thumbnail URLs."""
    seen = {
        path.parent.name: sum(1 for _ in _stored_urls(json.loads(path.read_text("utf-8"))))
        for path in _recorded_files()
    }

    assert seen.get("msl", 0) > 0
    assert seen.get("m2020", 0) > 0
