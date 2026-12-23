"""Protection of the mail requests of self-service keys (stage 20, part B).

Three in-memory parts, none of them stores an address, a network, a challenge or a nonce in a
log: ``PowGuard`` (proof-of-work challenges signed with a per-process secret, spent once),
``SignupStats`` (today's rejections, for admin) and ``SignupAlerts`` (Telegram alerts when the
daily mail limit is half and fully used).
"""

import asyncio
import base64
import hashlib
import hmac
import logging
import math
import secrets
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from app.core.config import Settings
from app.core.errors import InvalidChallenge, InvalidParam, ServiceBusy
from app.services.alerts import TelegramNotifier, signup_budget_message
from app.services.api_keys import Clock, utc_now

logger = logging.getLogger(__name__)

ALGORITHM: Literal["sha256-leading-zero-bits"] = "sha256-leading-zero-bits"
VERSION = "v1"
# A challenge issued this far in the future is not valid (clock skew allowance).
FUTURE_SKEW_SECONDS = 5
MAC_BYTES = 16
RAND_BYTES = 16
# Most spent challenges kept; more means a flood, answered with 503 service_busy.
MAX_USED = 20_000
REJECTION_REASONS = ("ip", "network", "challenge", "honeypot")


@dataclass(frozen=True)
class Challenge:
    """An issued proof-of-work challenge."""

    challenge: str
    algorithm: Literal["sha256-leading-zero-bits"]
    difficulty: int
    expires_at: datetime


@dataclass(frozen=True)
class PowSolution:
    """A solved challenge: the challenge string and the decimal nonce."""

    challenge: str
    nonce: str


def pow_leading_zero_bits(digest: bytes) -> int:
    """The number of zero bits at the start of ``digest`` (all zero: 8 * len)."""
    value = int.from_bytes(digest, "big")
    return len(digest) * 8 - value.bit_length()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _mac(secret: bytes, body: str) -> str:
    return _b64(hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()[:MAC_BYTES])


def make_challenge(
    secret: bytes, issued_at: int, difficulty: int, rand: bytes | None = None
) -> str:
    """``v1.{issued_at}.{difficulty}.{rand}.{mac}``; the mac covers everything before it."""
    body = f"{VERSION}.{issued_at}.{difficulty}.{_b64(rand or secrets.token_bytes(RAND_BYTES))}"
    return f"{body}.{_mac(secret, body)}"


def verify_challenge(
    secret: bytes,
    pow: PowSolution,
    now: datetime,
    ttl_seconds: int,
    min_difficulty: int,
) -> str | None:
    """The ``rand`` part of a valid solved challenge, else None.

    Valid: the format, the signature, the age (not issued more than 5 s ahead, not older than
    ``ttl_seconds``), the difficulty of the challenge at least ``min_difficulty`` and a nonce
    that gives that many zero bits.
    """
    challenge = pow.challenge
    parts = challenge.split(".")
    if len(parts) != 5 or parts[0] != VERSION or not challenge.isascii():
        return None
    if not (
        parts[1].isascii() and parts[1].isdigit() and parts[2].isascii() and parts[2].isdigit()
    ):
        return None
    issued_at, difficulty = int(parts[1]), int(parts[2])
    expected = _mac(secret, ".".join(parts[:4]))
    if not hmac.compare_digest(expected.encode("ascii"), parts[4].encode("ascii")):
        return None
    seconds = now.timestamp()
    if issued_at > seconds + FUTURE_SKEW_SECONDS or seconds > issued_at + ttl_seconds:
        return None
    if difficulty < min_difficulty:
        return None
    digest = hashlib.sha256(f"{challenge}:{pow.nonce}".encode("ascii")).digest()
    if pow_leading_zero_bits(digest) < difficulty:
        return None
    return parts[3]


class PowGuard:
    """Issues proof-of-work challenges and checks solved ones; no challenge is stored until
    it is spent. Everything is synchronous: with one event loop a ``check`` followed by
    ``spend`` (no ``await`` between) cannot interleave with another request."""

    def __init__(self, secret: bytes, settings: Settings, clock: Clock = utc_now) -> None:
        self._secret = secret
        self._settings = settings
        self.clock = clock
        # rand -> time after which the challenge is not valid anyway; ordered by insertion,
        # and the expiry of an inserted entry never decreases.
        self.used: OrderedDict[str, float] = OrderedDict()

    @property
    def difficulty(self) -> int:
        return self._settings.key_signup_pow_difficulty

    def issue(self) -> Challenge:
        issued_at = int(self.clock().timestamp())
        ttl = self._settings.key_signup_pow_ttl_seconds
        return Challenge(
            challenge=make_challenge(self._secret, issued_at, self.difficulty),
            algorithm=ALGORITHM,
            difficulty=self.difficulty,
            expires_at=datetime.fromtimestamp(issued_at + ttl, UTC),
        )

    def check(self, pow: PowSolution | None) -> str | None:
        """The ``rand`` of a valid unspent challenge; None when the difficulty is 0 (nothing
        to check). ``InvalidChallenge`` if it is not valid or already spent; ``InvalidParam``
        if ``pow`` is missing."""
        if self.difficulty == 0:
            return None
        if pow is None:
            raise InvalidParam("pow", "Field required")
        rand = verify_challenge(
            self._secret,
            pow,
            self.clock(),
            self._settings.key_signup_pow_ttl_seconds,
            self.difficulty,
        )
        if rand is None or rand in self.used:
            raise InvalidChallenge()
        return rand

    def spend(self, rand: str) -> bool:
        """Mark a challenge used; False if it already was. ``ServiceBusy`` if the set is full."""
        now = self.clock().timestamp()
        self._forget_expired(now)
        if rand in self.used:
            return False
        if len(self.used) >= MAX_USED:
            raise ServiceBusy()
        self.used[rand] = now + self._settings.key_signup_pow_ttl_seconds + FUTURE_SKEW_SECONDS
        return True

    def _forget_expired(self, now: float) -> None:
        while self.used:
            rand, expires = next(iter(self.used.items()))
            if expires >= now:
                break
            del self.used[rand]


class SignupStats:
    """Rejections of mail requests since 00:00 UTC, by reason (memory only)."""

    def __init__(self, clock: Clock = utc_now) -> None:
        self.clock = clock
        self._day = self._today()
        self._counts = dict.fromkeys(REJECTION_REASONS, 0)

    def _today(self) -> date:
        return self.clock().astimezone(UTC).date()

    def _roll(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self._counts = dict.fromkeys(REJECTION_REASONS, 0)

    def record_rejection(self, reason: str) -> None:
        if reason not in self._counts:
            raise ValueError(f"Unknown rejection reason: {reason}")
        self._roll()
        self._counts[reason] += 1
        logger.info("Mail request rejected reason=%s", reason)

    def rejected_today(self) -> dict[str, int]:
        self._roll()
        return dict(self._counts)


@dataclass
class _Threshold:
    used: int
    # "sending": a send is in flight; "pending": it failed and waits for ``retry_pending``.
    state: str


class SignupAlerts:
    """One Telegram message per threshold and UTC day, sent when a stored request brings the
    day's count to the threshold: ``ceil(limit * KEY_SIGNUP_ALERT_PERCENT / 100)``, the closing
    of key requests (``limit - KEY_SIGNUP_DELETE_RESERVE``) and the limit; thresholds that
    coincide give one message. A message Telegram did not take is repeated by
    ``retry_pending`` (called by the periodic ``AlertMonitor.check``). The state is in memory:
    a restart forgets it, but the count itself
    is in the database, so a threshold already passed is not announced again."""

    def __init__(
        self,
        notifier: TelegramNotifier | None,
        settings: Settings,
        clock: Clock = utc_now,
        stats: SignupStats | None = None,
    ) -> None:
        self._notifier = notifier
        self._settings = settings
        self.clock = clock
        self._stats = stats or SignupStats(clock)
        self._states: dict[tuple[date, int], _Threshold] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def thresholds(self) -> list[int]:
        limit = self._settings.key_signup_global_per_day
        percent = self._settings.key_signup_alert_percent
        closed = limit - self._settings.key_signup_delete_reserve
        return sorted({math.ceil(limit * percent / 100), closed, limit})

    def on_request(self, day: date | datetime, total: int) -> None:
        """Called after a request is stored; ``total`` is the day's count including it."""
        if total not in self.thresholds:
            return
        key = (day.date() if isinstance(day, datetime) else day, total)
        if key in self._states:
            return
        self._states[key] = _Threshold(total, "sending")
        task = asyncio.get_running_loop().create_task(self._send(key))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for the sends in flight (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def retry_pending(self) -> list[str]:
        """Send the messages that failed earlier today; returns the texts sent."""
        today = self._today()
        for key in [key for key in self._states if key[0] < today]:
            del self._states[key]
        sent = []
        for key, entry in list(self._states.items()):
            if entry.state == "pending":
                entry.state = "sending"
                text = await self._deliver(key)
                if text:
                    sent.append(text)
        return sent

    def _today(self) -> date:
        return self.clock().astimezone(UTC).date()

    async def _send(self, key: tuple[date, int]) -> None:
        await self._deliver(key)

    async def _deliver(self, key: tuple[date, int]) -> str | None:
        entry = self._states.get(key)
        if entry is None:
            return None
        limit = self._settings.key_signup_global_per_day
        text = signup_budget_message(
            entry.used,
            limit,
            self._stats.rejected_today(),
            self._settings.key_signup_delete_reserve,
        )
        if self._notifier is None:
            logger.warning(
                "Key sign-up mail requests used today: %d of %d (no Telegram configured)",
                entry.used,
                limit,
            )
            entry.state = "sent"
            return None
        try:
            ok = await self._notifier.send(text)
        except Exception:
            ok = False
        entry.state = "sent" if ok else "pending"
        return text if ok else None
