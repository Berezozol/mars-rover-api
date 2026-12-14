"""API usage statistics: daily request counters and client hashes (stage 23, part B)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import batched

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiClientsDaily, ApiClientsSeen, ApiUsageDaily

# Key of the advisory lock of the daily summing up (one process does it at a time).
ROLLUP_LOCK_KEY = 20_261_213

# Rows per statement (asyncpg allows 32 767 bind parameters).
_USAGE_BATCH = 5000
_HASH_BATCH = 10_000

# Routes shown by ``group=route``.
MAX_ROUTES = 200


@dataclass(frozen=True)
class UsageRow:
    day: date
    api_version: str
    route: str
    status_class: str
    requests: int


@dataclass(frozen=True)
class DayStatusRow:
    day: date
    api_version: str
    status_class: str
    requests: int


@dataclass(frozen=True)
class RouteStatusRow:
    api_version: str
    route: str
    status_class: str
    requests: int


async def upsert_usage(session: AsyncSession, rows: Sequence[UsageRow]) -> None:
    """Add the counts to the rows of the day (created when missing)."""
    for chunk in batched(rows, _USAGE_BATCH):
        statement = insert(ApiUsageDaily).values(
            [
                {
                    "day": r.day,
                    "api_version": r.api_version,
                    "route": r.route,
                    "status_class": r.status_class,
                    "requests": r.requests,
                }
                for r in chunk
            ]
        )
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=["day", "api_version", "route", "status_class"],
                set_={"requests": ApiUsageDaily.requests + statement.excluded.requests},
            )
        )


async def insert_clients(session: AsyncSession, hashes: Iterable[tuple[date, bytes]]) -> None:
    """Remember the client hashes of the day (already known ones are skipped)."""
    for chunk in batched(hashes, _HASH_BATCH):
        statement = insert(ApiClientsSeen).values(
            [{"day": day, "client_hash": value} for day, value in chunk]
        )
        await session.execute(statement.on_conflict_do_nothing())


async def try_rollup_lock(session: AsyncSession) -> bool:
    """Take the transaction-level advisory lock of the daily summing up, if it is free."""
    return bool(await session.scalar(select(func.pg_try_advisory_xact_lock(ROLLUP_LOCK_KEY))))


async def rollup_clients(session: AsyncSession, before: date) -> int:
    """Sum the hashes of the days before ``before`` into ``api_clients_daily`` and delete them;
    returns the number of days written. Repeating it changes nothing."""
    counts = (
        select(ApiClientsSeen.day, func.count().label("clients"))
        .where(ApiClientsSeen.day < before)
        .group_by(ApiClientsSeen.day)
    )
    rows = (await session.execute(counts)).all()
    if not rows:
        return 0
    statement = insert(ApiClientsDaily).values(
        [{"day": row.day, "clients": row.clients} for row in rows]
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["day"],
            # Never lower an existing count (late hashes of a day that was summed up).
            set_={"clients": func.greatest(ApiClientsDaily.clients, statement.excluded.clients)},
        )
    )
    await session.execute(delete(ApiClientsSeen).where(ApiClientsSeen.day < before))
    return len(rows)


async def day_rows(session: AsyncSession, start: date, end: date) -> list[DayStatusRow]:
    statement = (
        select(
            ApiUsageDaily.day,
            ApiUsageDaily.api_version,
            ApiUsageDaily.status_class,
            func.sum(ApiUsageDaily.requests).label("requests"),
        )
        .where(ApiUsageDaily.day.between(start, end), ApiUsageDaily.api_version.in_(("v1", "v2")))
        .group_by(ApiUsageDaily.day, ApiUsageDaily.api_version, ApiUsageDaily.status_class)
        .order_by(ApiUsageDaily.day)
    )
    return [
        DayStatusRow(r.day, r.api_version, r.status_class, int(r.requests))
        for r in await session.execute(statement)
    ]


async def client_counts(session: AsyncSession, start: date, end: date) -> dict[date, int]:
    """Clients per day: the finished days from ``api_clients_daily``, the days still held as
    hashes counted from ``api_clients_seen`` (the daily row wins when both exist)."""
    seen = (
        select(ApiClientsSeen.day, func.count().label("clients"))
        .where(ApiClientsSeen.day.between(start, end))
        .group_by(ApiClientsSeen.day)
    )
    result = {row.day: int(row.clients) for row in await session.execute(seen)}
    daily = select(ApiClientsDaily.day, ApiClientsDaily.clients).where(
        ApiClientsDaily.day.between(start, end)
    )
    result.update({row.day: int(row.clients) for row in await session.execute(daily)})
    return result


async def route_rows(session: AsyncSession, start: date, end: date) -> list[RouteStatusRow]:
    """The busiest ``MAX_ROUTES`` routes of the period with their counts per status class."""
    total = func.sum(ApiUsageDaily.requests)
    top = (
        select(ApiUsageDaily.api_version, ApiUsageDaily.route)
        .where(ApiUsageDaily.day.between(start, end), ApiUsageDaily.api_version.in_(("v1", "v2")))
        .group_by(ApiUsageDaily.api_version, ApiUsageDaily.route)
        .order_by(total.desc(), ApiUsageDaily.api_version, ApiUsageDaily.route)
        .limit(MAX_ROUTES)
    )
    keys = [(r.api_version, r.route) for r in await session.execute(top)]
    if not keys:
        return []
    statement = (
        select(
            ApiUsageDaily.api_version,
            ApiUsageDaily.route,
            ApiUsageDaily.status_class,
            total.label("requests"),
        )
        .where(
            ApiUsageDaily.day.between(start, end),
            tuple_(ApiUsageDaily.api_version, ApiUsageDaily.route).in_(keys),
        )
        .group_by(ApiUsageDaily.api_version, ApiUsageDaily.route, ApiUsageDaily.status_class)
    )
    return [
        RouteStatusRow(r.api_version, r.route, r.status_class, int(r.requests))
        for r in await session.execute(statement)
    ]
