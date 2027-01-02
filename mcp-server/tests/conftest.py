"""Shared fixtures: every HTTP request must be mocked, nothing reaches the network."""

import pytest
import respx


@pytest.fixture(autouse=True)
def api(monkeypatch):
    """respx router: an unmocked request is an error."""
    monkeypatch.delenv("SOLINDEX_BASE_URL", raising=False)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


@pytest.fixture
def no_api(api):
    """Catch-all route: used to prove that a call was rejected before any request."""
    api.route().respond(500, json={})
    return api
