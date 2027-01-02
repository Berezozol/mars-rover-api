"""Small read-only HTTP client of the public Sol Index API v2."""

import asyncio
import json
import logging
import os
import re
import unicodedata
import weakref
from collections.abc import Mapping
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from solindex_mcp import __version__

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.solindex.net"
BASE_URL_ENV = "SOLINDEX_BASE_URL"
TIMEOUT_SECONDS = 15  # per connect/read/write step
TOTAL_TIMEOUT_SECONDS = 30  # the whole request, including the body
MAX_BODY_BYTES = 5 * 1024 * 1024  # after decompression
MAX_CONCURRENT_REQUESTS = 3
_LOCAL_HOSTS = {"127.0.0.1", "localhost"}
_MAX_DETAIL = 200
_MAX_DETAIL_HEAD = 100
_ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,60}")
_INVALID_RESPONSE = "The Sol Index API returned an invalid response. Retry later."

# One limit for the whole process. Keyed by event loop because a semaphore cannot move between
# loops; the server itself runs a single loop.
_limits: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


class ApiError(ToolError):
    """A failed API request; the message is written for the model."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def invalid_response() -> ApiError:
    return ApiError(_INVALID_RESPONSE, 200)


def clean_message(value: str) -> str:
    """Drop control, format and surrogate characters from a text that goes into a message."""
    kept = (" " if unicodedata.category(char)[0] == "C" else char for char in value)
    return " ".join("".join(kept).split())


def _is_local_http(url: httpx.URL) -> bool:
    return url.scheme == "http" and url.host in _LOCAL_HOSTS


def base_url_from_env() -> str:
    """API address from ``SOLINDEX_BASE_URL``: https, or http on the local machine only."""
    raw = os.environ.get(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
    # The value may carry credentials, so the error never repeats it.
    error = ValueError(f"{BASE_URL_ENV} must be an https:// URL, or http:// on 127.0.0.1/localhost")
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL:
        raise error from None
    allowed = url.scheme == "https" or _is_local_http(url)
    # The raw text is checked because httpx reports a bare "?" or "#" as empty.
    if not allowed or not url.host or url.userinfo or "?" in raw or "#" in raw:
        raise error
    return raw.rstrip("/")


def _limit() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    if loop not in _limits:
        _limits[loop] = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    return _limits[loop]


class SolIndexClient:
    """GET requests to ``/api/v2`` without retries and without following redirects."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"User-Agent": f"solindex-mcp/{__version__}"},
                timeout=TIMEOUT_SECONDS,
                follow_redirects=False,
                # A proxy from the environment must not see requests meant for this machine.
                trust_env=not _is_local_http(httpx.URL(self.base_url)),
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            http, self._http = self._http, None
            await http.aclose()

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Return the JSON object of ``/api/v2{path}``; ``None`` parameters are not sent."""
        query = {key: value for key, value in (params or {}).items() if value is not None}
        async with _limit():
            try:
                async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
                    status, headers, body = await self._fetch(f"/api/v2{path}", query)
            except TimeoutError:
                raise ApiError(
                    "The Sol Index API request timed out (the answer was not complete within "
                    f"{TOTAL_TIMEOUT_SECONDS} seconds). Retry in about 30 seconds."
                ) from None
            except httpx.TimeoutException:
                raise ApiError(
                    f"The Sol Index API request timed out (no answer within {TIMEOUT_SECONDS} "
                    "seconds). Retry in about 30 seconds."
                ) from None
            except httpx.HTTPError as exc:
                logger.warning("Request to the API failed: %s", type(exc).__name__)
                raise ApiError(
                    "Could not reach the Sol Index API. Check the network connection and "
                    "retry in about 30 seconds."
                ) from None
        if status != 200:
            raise _error_from(status, headers, body)
        if body is None:
            raise ApiError(
                "The Sol Index API answer is too large (over "
                f"{MAX_BODY_BYTES // (1024 * 1024)} MB). Narrow the request.",
                status,
            )
        return _json_object(body)

    async def _fetch(
        self, url: str, query: Mapping[str, Any]
    ) -> tuple[int, httpx.Headers, bytes | None]:
        """Status, headers and body; the body is ``None`` when it exceeds the size limit."""
        async with self._client().stream("GET", url, params=query) as response:
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    return response.status_code, response.headers, None
            return response.status_code, response.headers, bytes(body)


def _parse(body: bytes | None) -> Any:
    if body is None:
        return None
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


def _json_object(body: bytes) -> dict[str, Any]:
    parsed = _parse(body)
    if not isinstance(parsed, dict):
        raise invalid_response()
    return parsed


def _error_body(body: bytes | None) -> dict[str, Any]:
    parsed = _parse(body)
    error = parsed.get("error") if isinstance(parsed, dict) else None
    return error if isinstance(error, dict) else {}


def _wait(headers: httpx.Headers) -> str:
    value = headers.get("Retry-After", "")
    if value.isascii() and value.isdigit() and len(value) <= 6:
        return f"Retry after {value} seconds."
    return "Retry after about 60 seconds."


def _detail(error: dict[str, Any]) -> str:
    """The API's explanation of a rejected request, quoted so that it reads as data."""
    head = str(error.get("message") or "no details")
    details = error.get("details")
    fields = [
        f"{item.get('field')}: {item.get('message')}"
        for item in (details if isinstance(details, list) else [])
        if isinstance(item, dict)
    ]
    # With field errors the general message must not push them out of the limit.
    parts = [head[:_MAX_DETAIL_HEAD] if fields else head, *fields]
    return json.dumps(clean_message("; ".join(parts))[:_MAX_DETAIL], ensure_ascii=False)


def _error_from(status: int, headers: httpx.Headers, body: bytes | None) -> ApiError:
    error = _error_body(body)
    raw_code = str(error.get("code") or "")
    code = raw_code if _ERROR_CODE.fullmatch(raw_code) else None
    if status == 429:
        message = f"Sol Index API rate limit reached (HTTP 429). {_wait(headers)}"
    elif status == 503:
        message = f"Sol Index API is busy or unavailable (HTTP 503). {_wait(headers)}"
    elif status in (404, 422):
        message = (
            f"Sol Index API rejected the request (HTTP {status}, {code or 'unknown'}). "
            f"API message (data): {_detail(error)}. Correct the parameters and call again."
        )
    else:
        message = f"Sol Index API error (HTTP {status}). Retry later."
    return ApiError(message, status, code)
