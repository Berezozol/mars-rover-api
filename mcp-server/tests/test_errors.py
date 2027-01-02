"""AC-6: upstream failures become short messages and the server keeps working."""

import httpx
import pytest
from api_fakes import V2, error_body, photo, photo_page, server, text_of
from mcp import Client

pytestmark = pytest.mark.unit

LIMITED = httpx.Response(
    429, headers={"Retry-After": "17"}, json=error_body("rate_limited", "Rate limit exceeded")
)
BUSY = httpx.Response(
    503, headers={"Retry-After": "23"}, json=error_body("service_busy", "Server is busy")
)
NOT_JSON = httpx.Response(200, text="<html>maintenance</html>")
BAD_GATEWAY = httpx.Response(502, text="<html>Bad gateway</html>")


@pytest.mark.parametrize(
    ("failure", "mentions"),
    [
        (LIMITED, ["17"]),
        (BUSY, ["23"]),
        (httpx.ReadTimeout("t"), ["seconds"]),
        (httpx.ConnectTimeout("t"), ["seconds"]),
        (httpx.ConnectError("refused"), []),
        (httpx.RemoteProtocolError("Server disconnected"), []),
        (NOT_JSON, []),
        (BAD_GATEWAY, []),
        (httpx.Response(503, text="no retry header"), []),
    ],
    ids=[
        "429",
        "503",
        "read-timeout",
        "connect-timeout",
        "refused",
        "dropped",
        "not-json",
        "502-html",
        "503-bare",
    ],
)
async def test_ac6_failure_is_reported_without_retry_and_next_call_works(api, failure, mentions):
    ok = httpx.Response(200, json=photo_page([photo(1)]))
    route = api.get(f"{V2}/photos").mock(side_effect=[failure, ok])

    async with Client(server()) as client:
        first = await client.call_tool("search_photos", {})
        assert route.call_count == 1
        second = await client.call_tool("search_photos", {})

    message = text_of(first)
    assert first.is_error, message
    assert message.isascii() and 0 < len(message) < 600, message
    assert "Traceback" not in message and "<html>" not in message
    for mention in mentions:
        assert mention in message.lower(), message
    assert not second.is_error, text_of(second)


@pytest.mark.parametrize(
    ("tool", "args", "path"),
    [
        ("list_rovers", {}, "/rovers"),
        ("search_photos", {}, "/photos"),
        ("get_photo", {"photo_id": 5}, "/photos/5"),
        ("photo_stats", {}, "/photos/stats"),
    ],
)
async def test_ac6_rate_limit_message_has_wait_time_for_every_tool(api, tool, args, path):
    api.get(f"{V2}{path}").mock(return_value=LIMITED)

    async with Client(server()) as client:
        result = await client.call_tool(tool, args)

    assert result.is_error
    assert "17" in text_of(result)


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (404, "photo_not_found", "Photo 5 not found"),
        (422, "validation_error", "Invalid request parameters"),
    ],
)
async def test_ac6_api_error_message_is_passed_on(api, status, code, message):
    api.get(f"{V2}/photos/5").respond(status, json=error_body(code, message))

    async with Client(server()) as client:
        result = await client.call_tool("get_photo", {"photo_id": 5})

    assert result.is_error
    assert message.lower().rstrip(".") in text_of(result).lower()
