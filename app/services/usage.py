"""API usage statistics (stage 23, part B).

``UsageCounter`` keeps the counts of the current interval in memory: one counter per
(day, API version, route template, status class) and the salted hashes of the clients of the
day. Only the hash of the address (an IPv4 address or an IPv6 /64 network) with the salt of the
day is kept, never the address or the ``User-Agent``. The salt lives in memory only and changes
at 00:00 UTC (after a restart a client may be counted twice that day).

``UsageService`` writes the counters (``ON CONFLICT`` adds to the day's row), sums the hashes
of a finished day into ``api_clients_daily`` (under an advisory lock) and builds the report of
the admin endpoint.
"""

import asyncio
import hashlib
import logging
import secrets
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import InvalidParam
from app.repositories import usage as repo

logger = logging.getLogger(__name__)

UNMATCHED_ROUTE = "(unmatched)"
STATUS_CLASSES = ("2xx", "3xx", "4xx", "429", "5xx")
VERSIONS = ("v1", "v2")
# Buffer limits: what does not fit is dropped (counted in ``dropped`` and
# ``dropped_clients``).
MAX_KEYS = 10_000
MAX_HASHES = 100_000
# Bounds of the ``from``/``to`` parameters.
MIN_DAY = date(2026, 1, 1)
MAX_RANGE_DAYS = 366
DEFAULT_DAYS = 30

Clock = Callable[[], datetime]
type CountKey = tuple[date, str, str, str]


def utc_now() -> datetime:
    return datetime.now(UTC)


def status_class(status: int) -> str:
    """``2xx``, ``3xx``, ``4xx``, ``5xx``; ``429`` has a class of its own."""
    if status == 429:
        return "429"
    return f"{min(max(status // 100, 2), 5)}xx"


class UsageCounter:
    """In-memory buffer; ``add`` runs once per answered request and never awaits."""

    def __init__(self, clock: Clock = utc_now) -> None:
        self.clock = clock
        self.dropped = 0  # requests whose key did not fit
        self.dropped_clients = 0  # client hashes that did not fit (the request is counted)
        self._counts: dict[CountKey, int] = defaultdict(int)
        self._hashes: set[tuple[date, bytes]] = set()
        self._salt = secrets.token_bytes(32)
        self._salt_day: date | None = None

    def add(self, api_version: str, route: str, status: str, client: str) -> None:
        now = self.clock()
        day = now.date()
        key = (day, api_version, route, status)
        if key in self._counts or len(self._counts) < MAX_KEYS:
            self._counts[key] += 1
        else:
            self.dropped += 1
        self._add_hash((day, self._client_hash(day, client)))

    def _add_hash(self, item: tuple[date, bytes]) -> None:
        if item in self._hashes:
            return
        if len(self._hashes) < MAX_HASHES:
            self._hashes.add(item)
        else:
            self.dropped_clients += 1

    def take_dropped(self) -> tuple[int, int]:
        """``(requests, client hashes)`` dropped since the last call; the counts are reset."""
        dropped = (self.dropped, self.dropped_clients)
        self.dropped = self.dropped_clients = 0
        return dropped

    @property
    def pending(self) -> int:
        """Requests counted and not written yet."""
        return sum(self._counts.values())

    def take(self) -> tuple[dict[CountKey, int], set[tuple[date, bytes]]]:
        counts, hashes = dict(self._counts), self._hashes
        self._counts, self._hashes = defaultdict(int), set()
        return counts, hashes

    def restore(self, counts: dict[CountKey, int], hashes: set[tuple[date, bytes]]) -> None:
        """Put back what could not be written, within the limits."""
        for key, value in counts.items():
            if key in self._counts or len(self._counts) < MAX_KEYS:
                self._counts[key] += value
            else:
                self.dropped += value
        for item in hashes:
            self._add_hash(item)

    def _client_hash(self, day: date, client: str) -> bytes:
        if day != self._salt_day:
            self._salt, self._salt_day = secrets.token_bytes(32), day
        return hashlib.blake2b(self._salt + client.encode(), digest_size=16).digest()


@dataclass(frozen=True)
class DayUsage:
    day: date
    requests: int
    clients: int
    by_version: dict[str, int]
    by_status: dict[str, int]


@dataclass(frozen=True)
class RouteUsage:
    api_version: str
    route: str
    requests: int
    by_status: dict[str, int]


@dataclass(frozen=True)
class UsageReport:
    start: date
    end: date
    days: list[DayUsage]
    routes: list[RouteUsage]


@dataclass
class UsageService:
    """Writes the counters, sums up finished days and answers the admin report."""

    session_factory: async_sessionmaker[AsyncSession]
    counter: UsageCounter | None = None
    clock: Clock = utc_now
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def flush(self) -> int:
        """Write the buffer in one transaction; on a failure it is put back and the error is
        raised. Returns the number of requests written."""
        counter = self.counter
        if counter is None:
            return 0
        async with self._lock:
            counts, hashes = counter.take()
            if not counts and not hashes:
                return 0
            try:
                async with self.session_factory() as session:
                    rows = [repo.UsageRow(d, v, r, s, n) for (d, v, r, s), n in counts.items()]
                    await repo.upsert_usage(session, rows)
                    await repo.insert_clients(session, hashes)
                    await session.commit()
            except BaseException:
                counter.restore(counts, hashes)
                raise
            return sum(counts.values())

    async def rollup(self) -> int:
        """Sum the client hashes of the finished days and delete them; returns the days."""
        # One day of margin: the hashes of yesterday may still be written (a flush right after
        # midnight, a retry after a failure), so only the days before yesterday are summed up.
        before = self.clock().date() - timedelta(days=1)
        async with self.session_factory() as session:
            if not await repo.try_rollup_lock(session):
                return 0
            days = await repo.rollup_clients(session, before)
            await session.commit()
            return days

    async def report(
        self,
        session: AsyncSession,
        start: date | None,
        end: date | None,
        group: Literal["day", "route"],
    ) -> UsageReport:
        today = self.clock().date()
        end = end or today
        start = start or today - timedelta(days=DEFAULT_DAYS - 1)
        _check_range(start, end)
        days = _days(
            await repo.day_rows(session, start, end), await repo.client_counts(session, start, end)
        )
        routes = _routes(await repo.route_rows(session, start, end)) if group == "route" else []
        return UsageReport(start, end, days, routes)


def _check_range(start: date, end: date) -> None:
    if start < MIN_DAY:
        raise InvalidParam("from", f"must not be earlier than {MIN_DAY.isoformat()}")
    if start > end:
        raise InvalidParam("from", "must not be later than to")
    if (end - start).days > MAX_RANGE_DAYS:
        raise InvalidParam("to", f"must be at most {MAX_RANGE_DAYS} days after from")


def _days(rows: list[repo.DayStatusRow], clients: dict[date, int]) -> list[DayUsage]:
    by_version: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_status: dict[date, dict[str, int]] = defaultdict(lambda: dict.fromkeys(STATUS_CLASSES, 0))
    for row in rows:
        by_version[row.day][row.api_version] += row.requests
        by_status[row.day][row.status_class] += row.requests
    result = []
    for day in sorted(by_status):
        versions = {v: by_version[day].get(v, 0) for v in VERSIONS}
        result.append(
            DayUsage(day, sum(versions.values()), clients.get(day, 0), versions, by_status[day])
        )
    return result


def _routes(rows: list[repo.RouteStatusRow]) -> list[RouteUsage]:
    grouped: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: dict.fromkeys(STATUS_CLASSES, 0)
    )
    for row in rows:
        grouped[(row.api_version, row.route)][row.status_class] += row.requests
    routes = [
        RouteUsage(version, route, sum(status.values()), status)
        for (version, route), status in grouped.items()
    ]
    return sorted(routes, key=lambda r: (-r.requests, r.api_version, r.route))


async def flush_usage(service: UsageService) -> None:
    """Scheduler job: write the buffer; a failure is one warning, the buffer is kept."""
    try:
        await service.flush()
    except Exception as exc:
        logger.warning("Writing API usage failed error=%s", type(exc).__name__)
    if service.counter is not None:
        requests, clients = service.counter.take_dropped()
        if requests or clients:
            logger.warning(
                "API usage buffer full: dropped_requests=%d dropped_clients=%d", requests, clients
            )


async def rollup_usage(service: UsageService) -> None:
    """Scheduler job: sum up the finished days; a failure is logged only."""
    try:
        days = await service.rollup()
        logger.info("API usage rollup days=%d", days)
    except Exception:
        logger.exception("API usage rollup failed")
