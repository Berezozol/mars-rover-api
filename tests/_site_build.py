"""Fake web-interface builds for the site-404 tests (docs/proposals/site-404.md, section 6)."""

import json
import logging
from pathlib import Path

import httpx
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app

# routes.json exactly as in section 6 of the proposal.
ROUTES_JSON: dict[str, object] = {
    "version": 1,
    "routes": [
        "/",
        "/rovers/{rover}",
        "/rovers/{rover}/timeline",
        "/rovers/{rover}/map",
        "/rovers/{rover}/flights",
        "/rovers/{rover}/samples",
        "/rovers/{rover}/sols/{sol}/conditions",
        "/photos/{photo_id}",
        "/data",
        "/data/{data_set}",
        "/search",
        "/stats",
        "/status",
        "/keys",
        "/keys/confirm",
        "/keys/manage",
        "/keys/delete",
    ],
    "params": {
        "rover": {"kind": "rover"},
        "sol": {"pattern": "^(0|[1-9][0-9]{0,9})$", "max": 2147483647},
        "photo_id": {"pattern": "^[1-9][0-9]{0,9}$"},
        "data_set": {"enum": ["samples", "radiation", "weather"]},
    },
}


def index_html(marker: str) -> str:
    return (
        "<!doctype html><html><head><title>Sol Index</title></head>"
        f'<body><div id="root"></div><!-- {marker} -->'
        '<script type="module" src="/assets/x.js"></script></body></html>'
    )


def write_build(
    root: Path,
    marker: str,
    routes: object | str | None = ROUTES_JSON,
) -> Path:
    """Create a build in ``root``. ``routes``: a JSON-able object, a raw string (written as is,
    e.g. broken JSON) or None (no routes.json)."""
    (root / "assets").mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(index_html(marker), encoding="utf-8")
    (root / "assets" / "x.js").write_bytes(b"console.log('x');\n")
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    if isinstance(routes, str):
        (root / "routes.json").write_text(routes, encoding="utf-8")
    elif routes is not None:
        (root / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
    return root


def make_app(settings: Settings, dist: Path, cache_dir: Path) -> FastAPI:
    return create_app(
        settings.model_copy(update={"frontend_dist_dir": dist, "mer_image_cache_dir": cache_dir})
    )


async def dispose(application: FastAPI) -> None:
    closer = getattr(getattr(application.state, "mer_image_service", None), "aclose", None)
    if closer is not None:
        await closer()
    await application.state.engine.dispose()


def client_for(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")


async def raw_get(
    app: FastAPI,
    path: str,
    method: str = "GET",
    headers: list[tuple[bytes, bytes]] | None = None,
    raw_path: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Call the app with an exact path: httpx would normalize ``//``.

    ``path`` is the decoded ``scope["path"]``; ``raw_path`` (default: the same string) is the
    still percent-encoded ``scope["raw_path"]`` as a server would send it."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": (path if raw_path is None else raw_path).encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"test"), *(headers or [])],
        "client": ("203.0.113.5", 50000),
        "server": ("test", 80),
    }
    messages: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    response_headers = {
        k.decode().lower(): v.decode()
        for k, v in start["headers"]  # type: ignore[attr-defined]
    }
    body = b"".join(
        m.get("body", b"")  # type: ignore[misc]
        for m in messages
        if m["type"] == "http.response.body"
    )
    return int(start["status"]), response_headers, body  # type: ignore[call-overload]


class LogCapture(logging.Handler):
    """Collects the records of one logger. ``create_app`` runs ``basicConfig(force=True)``,
    which removes pytest's root handler, so ``caplog`` misses what the app logs at startup."""

    def __init__(self, name: str) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self._logger = logging.getLogger(name)

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def __enter__(self) -> "LogCapture":
        self._logger.addHandler(self)
        return self

    def __exit__(self, *exc: object) -> None:
        self._logger.removeHandler(self)

    def warnings(self) -> list[logging.LogRecord]:
        return [r for r in self.records if r.levelno >= logging.WARNING]

    def routes_warnings(self) -> list[logging.LogRecord]:
        """Warnings other than the one about seo.json: these builds have none, and that is
        logged once on its own (search visibility, AC-10)."""
        return [r for r in self.warnings() if not r.getMessage().startswith("No usable seo.json")]
