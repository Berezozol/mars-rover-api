"""AC-8: the API address comes only from SOLINDEX_BASE_URL and is validated."""

import os
import subprocess
import sys

import pytest
from api_fakes import V2, call, rovers_body

from solindex_mcp.client import base_url_from_env
from solindex_mcp.server import create_server

pytestmark = pytest.mark.unit

REFUSED = [
    "http://example.com",
    "http://api.solindex.net",
    "http://localhost.evil.example",
    "http://127.0.0.1.evil.example",
    "http://127.0.0.1@evil.example",
    "http://user@127.0.0.1:8000",
    "https://user:secret@api.solindex.net",
    "https://user@api.solindex.net",
    "ftp://api.solindex.net",
    "file:///etc/passwd",
    "api.solindex.net",
    "https://",
    "https://h?",
    "https://h#",
]


def test_ac8_default_address_is_public_api():
    assert base_url_from_env().rstrip("/") == "https://api.solindex.net"


@pytest.mark.parametrize(
    "url",
    ["https://mars.example.org", "http://127.0.0.1:8000", "http://localhost:8000"],
)
def test_ac8_https_and_local_http_are_accepted(monkeypatch, url):
    monkeypatch.setenv("SOLINDEX_BASE_URL", url)

    assert base_url_from_env().rstrip("/") == url


@pytest.mark.parametrize("url", REFUSED)
def test_ac8_unsafe_address_is_refused(monkeypatch, url):
    monkeypatch.setenv("SOLINDEX_BASE_URL", url)

    with pytest.raises(ValueError):
        base_url_from_env()


@pytest.mark.parametrize("url", ["ftp://api.solindex.net", "http://evil.example"])
def test_ac8_server_does_not_start_with_unsafe_address(url):
    done = subprocess.run(
        [sys.executable, "-m", "solindex_mcp"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=20,
        env={**os.environ, "SOLINDEX_BASE_URL": url},
    )

    assert done.returncode != 0
    assert done.stdout == b""


@pytest.mark.parametrize(
    ("env", "base"),
    [(None, "https://api.solindex.net"), ("http://127.0.0.1:8000", "http://127.0.0.1:8000")],
    ids=["default", "env"],
)
async def test_ac8_server_without_client_uses_configured_address(api, monkeypatch, env, base):
    if env:
        monkeypatch.setenv("SOLINDEX_BASE_URL", env)
    route = api.get(f"{base}/api/v2/rovers").respond(json=rovers_body())

    result = await call("list_rovers", srv=create_server())

    assert not result.is_error
    assert route.call_count == 1


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_ac8_redirect_to_another_host_is_not_followed(api, status):
    evil = api.route(host="evil.example").respond(json=rovers_body())
    api.get(f"{V2}/rovers").respond(
        status, headers={"Location": "https://evil.example/api/v2/rovers"}
    )

    result = await call("list_rovers")

    assert evil.call_count == 0
    assert result.is_error
    assert len(api.calls) == 1
