"""Reading and resolving the API key of a request (docs/API.md, "Общие правила v2", stage 20).

``extract_api_key`` finds the key in a request scope (``services/api_key_resolver.py`` maps it
to an account); ``RateIdentity`` is what the rate-limit middleware decides
and the other mechanisms (response size charge, heavy-search gate) reuse, so all of them
count the same client.
"""

import ipaddress
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl

from starlette.types import Scope

from app.core.apikeys import is_our_key_format
from app.core.errors import is_legacy_path

API_KEY_HEADER = "X-Api-Key"
API_KEY_PARAM = "api_key"
IDENTITY_SCOPE_KEY = "mars.rate_identity"
UNKNOWN_CLIENT = "unknown"

KeySource = Literal["header", "query", ""]


@dataclass(frozen=True)
class RateIdentity:
    """Who a request is counted as: an account (valid key) or a client address."""

    kind: Literal["ip", "account"]
    key: str
    account_id: int | None = None
    key_id: int | None = None


def extract_api_key(scope: Scope, *, legacy: bool | None = None) -> tuple[str | None, KeySource]:
    """The key of the request and where it came from.

    The ``X-Api-Key`` header wins (a blank one counts as absent); its value is returned as is,
    whatever its format, on v2 (``legacy`` False, by default derived from the path): there a
    malformed header is an error. On v1 a header of another format counts as absent, so the
    ``api_key`` parameter is looked at. The first ``api_key`` query parameter counts only if
    it is of our format: another one (an api.nasa.gov key, ``DEMO_KEY``) is ignored, so
    (None, "query").
    """
    if legacy is None:
        legacy = is_legacy_path(scope.get("path", ""))
    header = _header_value(scope)
    if header and (not legacy or is_our_key_format(header)):
        return header, "header"
    query = _query_value(scope)
    if query is None:
        return None, ""
    return (query if is_our_key_format(query) else None), "query"


def _header_value(scope: Scope) -> str:
    wanted = API_KEY_HEADER.lower().encode("latin-1")
    for name, value in scope.get("headers", ()):
        if name == wanted:
            return str(value.decode("latin-1").strip())
    return ""


def _query_value(scope: Scope) -> str | None:
    raw = scope.get("query_string", b"")
    if not raw:
        return None
    for name, value in parse_qsl(raw.decode("latin-1"), keep_blank_values=True):
        if name == API_KEY_PARAM:
            return value
    return None


def client_key(scope: Scope) -> str:
    """The client address; an IPv6 one is reduced to its /64 network (one subscriber owns a
    whole /64, so per-address keys would make the limit free to evade)."""
    return _network_key(scope, 64)


def site_key(scope: Scope) -> str:
    """The key of the subscriber's site: an IPv6 address is reduced to its /48 network (a
    subscriber may own 65 536 /64 networks); an IPv4 address (also an IPv4-mapped one) is
    the same as ``client_key``."""
    return _network_key(scope, 48)


def signup_network_key(scope: Scope) -> str:
    """The key of the client's network for mail requests: an IPv4 address (also an
    IPv4-mapped one) is reduced to its /24 network, an IPv6 one to its /40 network."""
    return _network_key(scope, 40, 24)


def _network_key(scope: Scope, prefix: int, v4_prefix: int = 32) -> str:
    client = scope.get("client")
    if not client:
        return UNKNOWN_CLIENT
    address = client[0]
    try:
        parsed = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        # Not an address (a proxy placeholder, a test client): all such clients share one key.
        return UNKNOWN_CLIENT
    if parsed.version == 6:
        # IPv4-mapped addresses are IPv4 clients.
        mapped = parsed.ipv4_mapped
        if mapped is not None:
            return _v4_key(str(mapped), v4_prefix)
        return str(ipaddress.ip_network(f"{parsed}/{prefix}", strict=False))
    return _v4_key(address, v4_prefix)


def _v4_key(address: str, prefix: int) -> str:
    if prefix >= 32:
        return address
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def rate_identity(scope: Scope) -> RateIdentity:
    """The identity chosen by the rate-limit middleware; the client address without one."""
    identity = scope.get(IDENTITY_SCOPE_KEY)
    if isinstance(identity, RateIdentity):
        return identity
    return RateIdentity(kind="ip", key=client_key(scope))
