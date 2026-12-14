"""Request an API key in three steps: get a proof-of-work challenge, solve it, send the request.

Standard library only (Python 3.9+). Usage:

    python examples/request_key.py https://your-host.example user@example.org

The answer is the same for any valid address. The key itself is never in the answer: it comes
in an email as a one-time link, and the key is shown once on that page.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import sys
import urllib.error
import urllib.request
from typing import Any

USER_AGENT = "request-key-example/1.0"


def solve(challenge: str, difficulty: int) -> str:
    """Return the nonce, as a decimal string, for the challenge from GET /api/v2/keys/challenge.

    The nonce is right when SHA-256 of the bytes of "challenge:nonce" starts with
    `difficulty` zero bits. With difficulty 0 the first nonce (0) is returned.
    """
    for n in itertools.count():
        digest = hashlib.sha256(f"{challenge}:{n}".encode("ascii")).digest()
        if int.from_bytes(digest, "big") >> (256 - difficulty) == 0:
            return str(n)
    raise AssertionError("unreachable")  # itertools.count() never ends


def call(method: str, url: str, body: dict | None = None) -> tuple[int, Any, bytes]:
    """Send one request and return (status, headers, body). HTTP errors are returned, not raised."""
    headers = {"User-Agent": USER_AGENT}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def main() -> int:
    parser = argparse.ArgumentParser(description="Request an API key (proof-of-work sign-up).")
    parser.add_argument("base_url", help="server, for example https://your-host.example")
    parser.add_argument("email", help="the address the key link is sent to")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    # 1. Take a challenge. It is valid for 10 minutes and for one request only.
    status, _, raw = call("GET", f"{base}/api/v2/keys/challenge")
    if status != 200:
        print(f"GET /api/v2/keys/challenge -> {status}: {raw.decode('utf-8', 'replace')}")
        print("404 means that key sign-up is turned off on this server.")
        return 1
    challenge = json.loads(raw)

    # 2. Solve it (a fraction of a second in Python for difficulty 18).
    nonce = solve(challenge["challenge"], challenge["difficulty"])

    # 3. Send the request with the solved challenge.
    body = {"email": args.email, "pow": {"challenge": challenge["challenge"], "nonce": nonce}}
    status, headers, raw = call("POST", f"{base}/api/v2/keys/requests", body)
    print(f"POST /api/v2/keys/requests -> {status} {raw.decode('utf-8', 'replace')}")
    if status == 429 and headers.get("Retry-After"):
        print(f"Retry after {headers['Retry-After']} seconds.")
    if status == 400:
        print("400 invalid_challenge: run the script again to take a new challenge.")
    return 0 if status == 202 else 1


if __name__ == "__main__":
    sys.exit(main())
