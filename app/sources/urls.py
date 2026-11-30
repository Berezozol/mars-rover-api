"""Allow-list check for media and link URLs taken from source feeds and stored in the database.

One function serves both ingestion and the ``/photos/{id}/image`` redirect, so the rules
cannot drift apart. The list of hosts is a security policy, not a deployment setting: a new
host is added by changing this module (with a test).
"""

import re
from urllib.parse import urlsplit

# A host is allowed if it equals an entry or ends with "." + the entry.
# Images, thumbnails and source links: NASA hosts only.
MEDIA_HOST_SUFFIXES: tuple[str, ...] = ("nasa.gov",)
# Sample dossiers also live on the PDS Geosciences node.
DOSSIER_HOST_SUFFIXES: tuple[str, ...] = ("nasa.gov", "pds-geosciences.wustl.edu")
MAX_MEDIA_URL_LENGTH = 2048

_HTTPS_PORT = 443
# LDH host name: letters, digits and hyphens in non-empty labels (no %, ;, &, _).
_LDH_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*")


def _has_forbidden_chars(value: str) -> bool:
    """Whitespace, control characters (including DEL) or a backslash anywhere in the URL."""
    return any(
        char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F or char == "\\" for char in value
    )


def _host_allowed(host: str, suffixes: tuple[str, ...]) -> bool:
    host = host.lower()
    if _LDH_HOST.fullmatch(host) is None:
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


def safe_media_url(
    value: str | None, *, host_suffixes: tuple[str, ...] = MEDIA_HOST_SUFFIXES
) -> str | None:
    """``value`` unchanged if it is an allowed https URL, else ``None``.

    Allowed: scheme ``https``, host (LDH name, so no IP address) equal to or under one of
    ``host_suffixes`` (default ``MEDIA_HOST_SUFFIXES``), no userinfo, port absent or 443, no
    whitespace, control characters or backslash, at most ``MAX_MEDIA_URL_LENGTH`` characters.
    The value is not normalised: relative, scheme-relative and ``http`` URLs are rejected,
    not repaired.
    """
    if not isinstance(value, str) or not value or len(value) > MAX_MEDIA_URL_LENGTH:
        return None
    if _has_forbidden_chars(value):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if value[:8].lower() != "https://":
        return None
    if "@" in parts.netloc or parts.netloc.endswith(":"):
        return None
    if port is not None and port != _HTTPS_PORT:
        return None
    host = parts.hostname
    if not host or not _host_allowed(host, host_suffixes):
        return None
    return value
