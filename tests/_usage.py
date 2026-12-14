"""Helpers for the stage 23 part B tests (API usage statistics).

Spec: docs/proposals/stage-23-analytics.md (section 2 AC-21..AC-26, 6 data model, 7 names);
contract: docs/API.md "GET /api/v2/admin/usage".

Extension points assumed here (one place to change if backend-dev names them differently):

- `app.state.usage_service.flush()` -- write the in-memory buffer now (raises on failure and
  keeps the buffer; the scheduled job `flush_usage` wraps it and logs one warning);
- `app.state.usage_service.rollup()` -- the daily job body: sums `api_clients_seen` of the days
  before `usage_service.clock().date() - 1 day` (one day of margin for late flushes, i.e.
  days < today - 1) into `api_clients_daily` and deletes those hashes; tests set
  `usage_service.clock` to look at a chosen day.

Tests never sleep: they flush by hand (`USAGE_FLUSH_SECONDS` is large) except the one test of
the interval itself, which polls the database.
"""

from datetime import UTC, date, datetime, time, timedelta

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

Factory = async_sessionmaker[AsyncSession]

USAGE_TABLES = ("api_usage_daily", "api_clients_seen", "api_clients_daily")
STATUS_CLASSES = ("2xx", "3xx", "4xx", "429", "5xx")
UNMATCHED = "(unmatched)"
# A fixed day far in the future: the startup rollup (real clock) never touches its hashes.
PINNED_DAY = date(2099, 6, 15)


async def clean_usage_tables(factory: Factory) -> None:
    """Empty the usage tables (when they exist yet)."""
    async with factory() as session:
        for table in USAGE_TABLES:
            if await session.scalar(
                text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}
            ):
                await session.execute(text(f"TRUNCATE {table}"))
        await session.commit()


async def flush(app: FastAPI) -> None:
    await app.state.usage_service.flush()


def at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=UTC)


def pin_clock(app: FastAPI, day: date = PINNED_DAY, hour: int = 12) -> None:
    """Freeze the counter and the service on `day` (no midnight flakiness, no real date)."""
    now = at(day, hour)
    app.state.usage_service.clock = lambda: now
    if app.state.usage_counter is not None:
        app.state.usage_counter.clock = lambda: now


async def roll_up(app: FastAPI, day: date) -> None:
    """Run the daily job when `day` is finished beyond any grace period: the service clock
    shows the day after next, so `day` is rolled up whichever "finished" boundary is used."""
    service = app.state.usage_service
    service.clock = lambda: at(day + timedelta(days=2), 0, 5)
    await service.rollup()


async def usage_rows(factory: Factory) -> dict[tuple[str, str, str], int]:
    """`api_usage_daily` as `{(api_version, route, status_class): requests}` (all days summed)."""
    async with factory() as session:
        result = await session.execute(
            text(
                "SELECT api_version, route, status_class, sum(requests)::bigint AS n "
                "FROM api_usage_daily GROUP BY 1, 2, 3"
            )
        )
        return {(r.api_version, r.route, r.status_class): int(r.n) for r in result}


async def usage_days(factory: Factory) -> set[date]:
    async with factory() as session:
        return set(
            (await session.execute(text("SELECT DISTINCT day FROM api_usage_daily"))).scalars()
        )


async def seen_count(factory: Factory, day: date | None = None) -> int:
    async with factory() as session:
        if day is None:
            value = await session.scalar(text("SELECT count(*) FROM api_clients_seen"))
        else:
            value = await session.scalar(
                text("SELECT count(*) FROM api_clients_seen WHERE day = :d"), {"d": day}
            )
    return int(value or 0)


async def table_dump(factory: Factory) -> str:
    """Every row of every usage table as text, to search for what must not be stored."""
    parts: list[str] = []
    async with factory() as session:
        for table in USAGE_TABLES:
            rows = (await session.execute(text(f"SELECT t::text FROM {table} t"))).scalars()
            parts.extend(rows)
    return "\n".join(parts)


async def insert_usage(
    factory: Factory,
    day: date,
    api_version: str,
    route: str,
    status_class: str,
    requests: int,
) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO api_usage_daily (day, api_version, route, status_class, requests) "
                "VALUES (:day, :v, :route, :c, :n)"
            ),
            {"day": day, "v": api_version, "route": route, "c": status_class, "n": requests},
        )
        await session.commit()


async def insert_clients(factory: Factory, day: date, clients: int) -> None:
    async with factory() as session:
        await session.execute(
            text("INSERT INTO api_clients_daily (day, clients) VALUES (:day, :n)"),
            {"day": day, "n": clients},
        )
        await session.commit()


async def insert_seen(factory: Factory, day: date, count: int, seed: int = 0) -> None:
    """`count` fake 16-byte client hashes for `day`."""
    async with factory() as session:
        for i in range(count):
            await session.execute(
                text(
                    "INSERT INTO api_clients_seen (day, client_hash) "
                    "VALUES (:day, decode(lpad(to_hex(CAST(:i AS integer)), 32, '0'), 'hex'))"
                ),
                {"day": day, "i": seed * 1000 + i + 1},
            )
        await session.commit()


async def daily_clients(factory: Factory) -> dict[date, int]:
    async with factory() as session:
        result = await session.execute(text("SELECT day, clients FROM api_clients_daily"))
        return {r.day: int(r.clients) for r in result}
