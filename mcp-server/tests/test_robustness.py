"""Stage 29, fixes after review: requirements 5, 6, 9 and 10 of the review list."""

import asyncio
import gzip
import json
import os
import re
import sys

import httpx
import pytest
from api_fakes import BASE, V2, call, photo, photo_detail, photo_page, rovers_body, server, text_of
from local_http import local_server
from mcp import Client, StdioServerParameters

from solindex_mcp import client as client_module
from solindex_mcp.client import SolIndexClient
from solindex_mcp.server import create_server
from solindex_mcp.tools import Tools

pytestmark = pytest.mark.integration

SURROGATE = "bad \ud800 text"


def stdio(base_url, **extra):
    env = {k: v for k, v in os.environ.items() if k.upper() != "NO_PROXY"}
    env |= {"SOLINDEX_BASE_URL": base_url, "PYTHONIOENCODING": "utf-8"} | extra
    return StdioServerParameters(command=sys.executable, args=["-m", "solindex_mcp"], env=env)


def error(message):
    return {"error": {"code": "validation_error", "message": message, "details": None}}


# --- 5. a lone surrogate must not kill the server -----------------------------------------

HOSTILE = {
    "title": ("search_photos", {}, 200, photo_page([photo(1, title=SURROGATE)])),
    "id": ("search_photos", {}, 200, photo_page([photo(1) | {"id": SURROGATE}])),
    "images": (
        "get_photo",
        {"photo_id": 5},
        200,
        photo_detail(1, images=photo(1)["images"] | {"full": f"https://x.example/{SURROGATE}"}),
    ),
    "error-message": ("get_photo", {"photo_id": 5}, 422, error(SURROGATE)),
}


@pytest.mark.parametrize("case", sorted(HOSTILE))
async def test_r5_lone_surrogate_keeps_stdio_server_alive(api, case):
    tool, args, status, payload = HOSTILE[case]

    def respond(path):
        if path.startswith("/api/v2/rovers"):
            return 200, rovers_body()
        return status, payload

    with local_server(respond) as (base, _):
        async with asyncio.timeout(30):
            async with Client(stdio(base)) as client:
                first = await client.call_tool(tool, args, read_timeout_seconds=10)
                second = await client.call_tool("list_rovers", {}, read_timeout_seconds=10)

    assert "\ud800" not in text_of(first)
    if case == "title":
        assert not first.is_error, text_of(first)
    assert not second.is_error, text_of(second)


# --- 6. size limit and total time limit ---------------------------------------------------


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks, delay=0.0):
        self.chunks, self.delay = chunks, delay

    async def __aiter__(self):
        for chunk in self.chunks:
            await asyncio.sleep(self.delay)
            yield chunk


def gzipped(size):
    body = json.dumps(rovers_body() | {"padding": "a" * size}).encode()
    packed = gzip.compress(body)
    return lambda request: httpx.Response(
        200, headers={"Content-Encoding": "gzip"}, stream=Chunks([packed])
    )


async def test_r6_answer_over_5_mb_after_gzip_is_a_clear_error(api):
    api.get(f"{V2}/rovers").mock(side_effect=gzipped(6 * 1024 * 1024))

    result = await call("list_rovers")

    assert result.is_error
    assert re.search(r"too (large|big)|larger than|size|MB", text_of(result)), text_of(result)


async def test_r6_gzip_answer_under_the_limit_works(api):
    api.get(f"{V2}/rovers").mock(side_effect=gzipped(1024 * 1024))

    result = await call("list_rovers")

    assert not result.is_error, text_of(result)


def dripping(request):
    return httpx.Response(200, stream=Chunks([b" "] * 10_000, delay=0.05))


async def test_r6_dripping_answer_is_stopped_by_total_limit_and_frees_slots(api, monkeypatch):
    assert client_module.TOTAL_TIMEOUT_SECONDS == 30
    monkeypatch.setattr(client_module, "TOTAL_TIMEOUT_SECONDS", 0.3)
    api.get(f"{V2}/photos").mock(side_effect=dripping)
    api.get(f"{V2}/rovers").respond(json=rovers_body())

    async with asyncio.timeout(5):
        async with Client(server()) as client:
            slow = await asyncio.gather(*(client.call_tool("search_photos", {}) for _ in range(3)))
            after = await client.call_tool("list_rovers", {})

    for result in slow:
        assert result.is_error
        assert "seconds" in text_of(result).lower(), text_of(result)
    assert not after.is_error, text_of(after)


# --- 9. address and proxy -----------------------------------------------------------------


async def test_r9_local_http_address_ignores_http_proxy(api):
    proxy_payload = (502, error("proxy"))
    with (
        local_server(lambda path: (200, rovers_body())) as (base, api_seen),
        local_server(lambda path: proxy_payload) as (proxy, proxy_seen),
    ):
        params = stdio(base, HTTP_PROXY=proxy, http_proxy=proxy, ALL_PROXY=proxy)
        async with asyncio.timeout(30):
            async with Client(params) as client:
                result = await client.call_tool("list_rovers", {})

    assert proxy_seen == []
    assert len(api_seen) == 1
    assert not result.is_error, text_of(result)


# --- 10. cancellation and closing ---------------------------------------------------------


class Hang:
    """Respx side effect that never answers while ``on`` is set."""

    def __init__(self):
        self.started = 0
        self.on = True
        self.full = asyncio.Event()  # set once all three slots are taken

    async def __call__(self, request):
        self.started += 1
        if self.started >= 3:
            self.full.set()
        if self.on:
            await asyncio.Event().wait()
        return httpx.Response(200, json=rovers_body())


@pytest.mark.parametrize("kind", ["get", "sol_report"])
async def test_r10_cancelled_calls_release_their_slots(api, kind):
    hang = Hang()
    api.route().mock(side_effect=hang)
    http = SolIndexClient(BASE)
    tools = Tools(http)
    if kind == "get":
        tasks = [asyncio.create_task(http.get("/rovers")) for _ in range(5)]
    else:
        tasks = [asyncio.create_task(tools.sol_report("curiosity", 1))]
    async with asyncio.timeout(3):
        await hang.full.wait()

    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    hang.on = False

    async with asyncio.timeout(3):
        answers = await asyncio.gather(*(http.get("/rovers") for _ in range(3)))
    assert len(answers) == 3
    await http.aclose()


async def test_r10_http_client_is_closed_after_server_context_exits(api, monkeypatch):
    created = []
    original = httpx.AsyncClient.__init__

    def spy(self, *args, **kwargs):
        original(self, *args, **kwargs)
        if str(self.base_url).startswith(BASE):
            created.append(self)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", spy)
    api.get(f"{V2}/rovers").respond(json=rovers_body())

    async with Client(create_server()) as client:
        assert not (await client.call_tool("list_rovers", {})).is_error

    assert created
    assert all(http.is_closed for http in created)
