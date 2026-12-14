"""The access log does not tie a client address to a mail address (AC-28).

For the paths of the keys and of the account the `uvicorn.access` record carries `-` instead
of the client address; method, path and status stay. Other paths are logged as before. The
record is built as uvicorn builds it (`client_addr, method, path, http_version, status`) and
captured through the configured logging.
"""

import io
import logging
import logging.config
from collections.abc import Iterator

import pytest
from uvicorn.config import LOGGING_CONFIG

from app.core.logging import configure_logging

pytestmark = pytest.mark.unit

CLIENT = "203.0.113.5"


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    configure_logging("DEBUG")
    buffer = io.StringIO()
    for handler in root.handlers:
        if isinstance(handler, logging.StreamHandler):
            handler.setStream(buffer)
    try:
        yield buffer
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)


def access(method: str, path: str, status: int) -> None:
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', f"{CLIENT}:50000", method, path, "1.1", status
    )


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        pytest.param("POST", "/api/v2/keys/requests", 202, id="keys-requests"),
        pytest.param("GET", "/api/v2/keys/challenge", 200, id="keys-challenge"),
        pytest.param("POST", "/api/v2/keys/confirm", 400, id="keys-confirm-400"),
        pytest.param("GET", "/api/v2/account", 200, id="account"),
        pytest.param("DELETE", "/api/v2/account", 204, id="account-delete"),
        pytest.param("POST", "/api/v2/account/keys", 201, id="account-keys"),
        pytest.param("DELETE", "/api/v2/account/keys/7", 404, id="account-key-404"),
        pytest.param("POST", "/api/v2/account/deletion-requests", 503, id="deletion-503"),
        pytest.param("POST", "/api/v2/account/deletion-confirm", 204, id="deletion-confirm"),
        pytest.param("GET", "/api/v2/keys/challenge?x=1", 200, id="with-query"),
        pytest.param("GET", "/api/v2/keys", 404, id="bare-keys"),
        pytest.param("GET", "/api/v2/keys?x=1", 404, id="bare-keys-with-query"),
        pytest.param("POST", "/API/V2/KEYS/requests", 202, id="upper-case"),
        pytest.param("POST", "//api/v2//keys/requests", 202, id="repeated-slashes"),
    ],
)
def test_ac28_the_client_address_is_not_in_the_record_of_a_key_or_account_path(
    captured: io.StringIO, method: str, path: str, status: int
) -> None:
    access(method, path, status)

    output = captured.getvalue()
    assert CLIENT not in output
    assert f'- - "{method} {path} HTTP/1.1" {status}' in output


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/api/v2/rovers", id="rovers"),
        pytest.param("/api/v2/rovers/curiosity/photos?sol=1", id="photos"),
        pytest.param("/api/v1/rovers/curiosity/photos", id="v1"),
        pytest.param("/health", id="health"),
    ],
)
def test_ac28_other_paths_keep_the_client_address(captured: io.StringIO, path: str) -> None:
    access("GET", path, 200)

    assert f'{CLIENT}:50000 - "GET {path} HTTP/1.1" 200' in captured.getvalue()


# --- configured like production: uvicorn's own logging config, then `configure_logging` ---

TOUCHED = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "sqlalchemy.engine")


@pytest.fixture
def production_like() -> Iterator[io.StringIO]:
    saved = {}
    for name in TOUCHED:
        logger = logging.getLogger(name)
        saved[name] = (
            list(logger.handlers),
            logger.level,
            list(logger.filters),
            logger.propagate,
            logger.disabled,
        )
    handler_filters = {h: list(h.filters) for h in logging.getLogger().handlers}
    try:
        logging.config.dictConfig(LOGGING_CONFIG)
        configure_logging("INFO")
        buffer = io.StringIO()
        for handler in logging.getLogger("uvicorn.access").handlers:
            assert isinstance(handler, logging.StreamHandler)
            handler.setStream(buffer)
        yield buffer
    finally:
        for name, (handlers, level, filters, propagate, disabled) in saved.items():
            logger = logging.getLogger(name)
            logger.handlers[:] = handlers
            logger.setLevel(level)
            logger.filters[:] = filters
            logger.propagate = propagate
            logger.disabled = disabled
        for handler, filters in handler_filters.items():
            handler.filters[:] = filters


@pytest.mark.parametrize(
    ("path", "hidden"),
    [
        pytest.param("/api/v2/keys/requests", True, id="keys-requests"),
        pytest.param("/api/v2/keys", True, id="bare-keys"),
        pytest.param("/api/v2/keys?x=1", True, id="bare-keys-with-query"),
        pytest.param("/API/V2/KEYS/requests", True, id="upper-case"),
        pytest.param("//api/v2//keys/requests", True, id="repeated-slashes"),
        pytest.param("/api/v2/account/keys", True, id="account"),
        pytest.param("/api/v2/rovers", False, id="rovers"),
    ],
)
def test_ac28_the_production_handler_prints_a_dash_for_the_hidden_paths(
    production_like: io.StringIO, path: str, hidden: bool
) -> None:
    access("POST", path, 202)

    output = production_like.getvalue()
    assert output, "the uvicorn.access handler printed nothing"
    assert (CLIENT not in output) is hidden, output
    assert f"POST {path} HTTP/1.1" in output
    assert "202" in output
    if hidden:
        assert f'- - "POST {path}' in output.replace("\x1b[0m", "")
