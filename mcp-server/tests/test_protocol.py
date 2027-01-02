"""AC-1: the five read-only tools over the in-memory client and over real stdio."""

import asyncio
import json
import os
import sys

import pytest
from api_fakes import TOOLS, V2, call, rovers_body, server, text_of
from mcp import Client, StdioServerParameters

pytestmark = pytest.mark.integration


async def test_ac1_server_lists_exactly_five_described_read_only_tools():
    async with Client(server()) as client:
        tools = (await client.list_tools()).tools

    assert sorted(t.name for t in tools) == sorted(TOOLS)
    for tool in tools:
        assert tool.description and tool.description.strip(), tool.name
        assert tool.input_schema["type"] == "object", tool.name
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name


async def test_ac1_answer_is_single_text_copy_without_structured_content(api):
    api.get(f"{V2}/rovers").respond(json=rovers_body())

    result = await call("list_rovers")

    assert len(result.content) == 1
    assert result.structured_content is None
    assert json.loads(text_of(result))


def _env(base_url):
    return {**os.environ, "SOLINDEX_BASE_URL": base_url, "PYTHONIOENCODING": "utf-8"}


async def test_ac1_stdio_client_sees_five_tools():
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "solindex_mcp"], env=_env("http://127.0.0.1:9")
    )
    async with asyncio.timeout(30):
        async with Client(params) as client:
            tools = (await client.list_tools()).tools

    assert sorted(t.name for t in tools) == sorted(TOOLS)
    assert all(t.annotations.read_only_hint for t in tools)


async def test_ac1_stdio_stdout_carries_only_protocol_messages():
    """A stray print or log line on stdout would break the protocol."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "solindex_mcp",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_env("http://127.0.0.1:9"),
    )
    lines = []

    async def send(message):
        proc.stdin.write((json.dumps({"jsonrpc": "2.0"} | message) + "\n").encode())
        await proc.stdin.drain()

    async def answer(request_id):
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), 20)
            assert line, "server closed stdout"
            lines.append(line)
            message = json.loads(line)
            if message.get("id") == request_id:
                return message

    try:
        await send(
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            }
        )
        await answer(1)
        await send({"method": "notifications/initialized"})
        await send({"id": 2, "method": "tools/list"})
        listed = await answer(2)
        # Rejected by validation, so no request is made; exercises the error and log path.
        await send(
            {
                "id": 3,
                "method": "tools/call",
                "params": {"name": "search_photos", "arguments": {"rovers": ["sojourner"]}},
            }
        )
        failed = await answer(3)
        proc.stdin.close()
        rest = await asyncio.wait_for(proc.stdout.read(), 20)
        await asyncio.wait_for(proc.wait(), 20)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

    assert {t["name"] for t in listed["result"]["tools"]} == TOOLS
    assert failed["result"]["isError"] is True
    lines += rest.splitlines()
    for line in filter(bytes.strip, lines):
        assert json.loads(line)["jsonrpc"] == "2.0", line
