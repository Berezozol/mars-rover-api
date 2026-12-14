"""Reference solver of the sign-up proof-of-work (docs/API.md, `GET /api/v2/keys/challenge`).

The task is an opaque string `challenge`; the solution is a decimal `nonce` such that SHA-256
of the ASCII bytes of `challenge + ":" + nonce` starts with at least `difficulty` zero bits.
This is an independent copy of the algorithm of the contract, not the code of the application.
"""

import hashlib
import itertools


def pow_digest(challenge: str, nonce: str | int) -> bytes:
    return hashlib.sha256(f"{challenge}:{nonce}".encode("ascii")).digest()


def zero_bits(digest: bytes) -> int:
    """Number of leading zero bits (256 for an all-zero digest)."""
    value = int.from_bytes(digest, "big")
    return 256 - value.bit_length()


def is_solution(challenge: str, nonce: str | int, difficulty: int) -> bool:
    return zero_bits(pow_digest(challenge, nonce)) >= difficulty


def solve(challenge: str, difficulty: int, start: int = 0) -> str:
    """The first nonce from `start` (0, 1, 2 ...) that gives `difficulty` zero bits."""
    for n in itertools.count(start):
        if is_solution(challenge, n, difficulty):
            return str(n)
    raise AssertionError("unreachable")


def non_solution(challenge: str, difficulty: int, start: int = 0) -> str:
    """The first nonce from `start` that does NOT give `difficulty` zero bits."""
    assert difficulty >= 1, "every nonce is a solution at difficulty 0"
    for n in itertools.count(start):
        if not is_solution(challenge, n, difficulty):
            return str(n)
    raise AssertionError("unreachable")
