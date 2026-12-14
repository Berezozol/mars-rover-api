"""Stage 23 part B: API usage statistics (AC-21, AC-22, AC-23, AC-25).

Counters per day / API version / route template / status class are kept in memory and written
to `api_usage_daily` by a flush; distinct clients are salted hashes in `api_clients_seen`,
rolled up into `api_clients_daily` by a daily job. No address and no `User-Agent` is stored.

The app runs inside its real lifespan with test routes (`tests/_apikeys.py`); the flush is
called by hand (extension point in `tests/_usage.py`), except in the interval test.
"""

import asyncio
import hashlib
import ipaddress
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.services.usage import flush_usage
from tests._apikeys import (
    BOOM_V2,
    IP_A,
    IP_B,
    IP_C,
    SMALL_V1,
    SMALL_V2,
    KeysApp,
    keys_app,
)
from tests._usage import (
    PINNED_DAY,
    UNMATCHED,
    at,
    clean_usage_tables,
    daily_clients,
    flush,
    insert_seen,
    insert_usage,
    pin_clock,
    roll_up,
    seen_count,
    table_dump,
    usage_days,
    usage_rows,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("clean_db")]

Factory = async_sessionmaker[AsyncSession]

PHOTOS = "/api/v2/photos"
ROVERS = "/api/v2/rovers"
V1_PHOTOS_404 = "/mars-photos/api/v1/rovers/x/photos"
V1_PHOTOS_TEMPLATE = "/mars-photos/api/v1/rovers/{rover}/photos"
USER_AGENT = "SecretBrowser/13.37 (X11; very-unique-agent-marker)"
WAIT_SECONDS = 15


@pytest.fixture
async def usage_db(session_factory: Factory) -> AsyncIterator[Factory]:
    await clean_usage_tables(session_factory)
    try:
        yield session_factory
    finally:
        await clean_usage_tables(session_factory)


@asynccontextmanager
async def usage_app(settings: Settings, **extra: Any) -> AsyncIterator[KeysApp]:
    values: dict[str, Any] = {
        "api_keys_enabled": False,
        "usage_stats_enabled": True,
        "usage_flush_seconds": 3600,
    }
    values.update(extra)
    async with keys_app(settings, **values) as env:
        pin_clock(env.app)  # every counted request belongs to PINNED_DAY
        yield env


@contextmanager
def usage_warnings() -> Iterator[list[logging.LogRecord]]:
    """Warnings of `app.services.usage` (the app configures logging itself: attach to it)."""
    records: list[logging.LogRecord] = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = records.append  # type: ignore[method-assign]
    usage_logger = logging.getLogger("app.services.usage")
    usage_logger.addHandler(handler)
    try:
        yield records
    finally:
        usage_logger.removeHandler(handler)


# --- AC-21: counters per day / version / route template / status class ---------------------


async def test_ac21_counts_by_route_template_version_and_status_class(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        a, b = env.client(IP_A), env.client(IP_B)
        for client in (a, b, a):
            assert (await client.get(PHOTOS, params={"sol": 1})).status_code == 200
        # The spec says 404; v1 answers an unknown rover with 400 (legacy). Either is a 4xx.
        assert (await a.get(V1_PHOTOS_404)).status_code in (400, 404)

        assert await usage_rows(usage_db) == {}, "nothing is written before the flush"
        await flush(env.app)

    assert await usage_rows(usage_db) == {
        ("v2", PHOTOS, "2xx"): 3,
        ("v1", V1_PHOTOS_TEMPLATE, "4xx"): 1,
    }
    assert await usage_days(usage_db) == {PINNED_DAY}


async def test_ac21_path_parameters_and_query_strings_collapse_into_one_route(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        client = env.client(IP_A)
        for rover in ("curiosity", "perseverance", "opportunity"):
            assert (await client.get(f"{ROVERS}/{rover}", params={"x": rover})).status_code == 200
        await flush(env.app)

    assert await usage_rows(usage_db) == {("v2", f"{ROVERS}/{{rover}}", "2xx"): 3}


@pytest.mark.parametrize(
    ("path", "version", "route"),
    [
        pytest.param(f"{ROVERS}/curiosity", "v2", f"{ROVERS}/{{rover}}", id="v2-rover"),
        pytest.param(SMALL_V2, "v2", SMALL_V2, id="v2-explicit-head-route"),
        pytest.param(V1_PHOTOS_404, "v1", V1_PHOTOS_TEMPLATE, id="v1-photos"),
    ],
)
async def test_ac21_head_request_is_counted_under_its_route_template(
    settings: Settings, usage_db: Factory, path: str, version: str, route: str
) -> None:
    async with usage_app(settings) as env:
        await env.client(IP_A).head(path)  # the status does not matter, the route does
        await flush(env.app)

    rows = await usage_rows(usage_db)
    assert sum(rows.values()) == 1
    ((key, _),) = rows.items()
    assert key[:2] == (version, route), rows


async def test_ac21_not_modified_response_counts_as_3xx(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        client = env.client(IP_A)
        first = await client.get(ROVERS)
        assert first.status_code == 200
        second = await client.get(ROVERS, headers={"If-None-Match": first.headers["ETag"]})
        assert second.status_code == 304
        await flush(env.app)

    assert await usage_rows(usage_db) == {("v2", ROVERS, "2xx"): 1, ("v2", ROVERS, "3xx"): 1}


async def test_ac21_two_flushes_add_up(settings: Settings, usage_db: Factory) -> None:
    async with usage_app(settings) as env:
        client = env.client(IP_A)
        await client.get(SMALL_V2)
        await flush(env.app)
        await client.get(SMALL_V2)
        await client.get(SMALL_V2)
        await flush(env.app)
        await flush(env.app)  # an empty flush changes nothing

    assert await usage_rows(usage_db) == {("v2", SMALL_V2, "2xx"): 3}


async def test_ac21_flush_runs_by_itself_every_usage_flush_seconds(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings, usage_flush_seconds=1) as env:
        await env.client(IP_A).get(SMALL_V2)
        rows: dict[tuple[str, str, str], int] = {}
        for _ in range(WAIT_SECONDS * 5):
            rows = await usage_rows(usage_db)
            if rows:
                break
            await asyncio.sleep(0.2)

    assert rows == {("v2", SMALL_V2, "2xx"): 1}


# --- AC-22: 429, 5xx and unmatched paths ---------------------------------------------------


@pytest.mark.parametrize(
    ("path", "version"),
    [pytest.param(SMALL_V2, "v2", id="v2"), pytest.param(SMALL_V1, "v1", id="v1")],
)
async def test_ac22_rate_limited_responses_are_counted_as_429_under_the_route_template(
    settings: Settings, usage_db: Factory, path: str, version: str
) -> None:
    async with usage_app(settings, rate_limit_per_minute=2) as env:
        client = env.client(IP_A)
        statuses = [(await client.get(path)).status_code for _ in range(4)]
        assert statuses == [200, 200, 429, 429]
        await flush(env.app)

    assert await usage_rows(usage_db) == {
        (version, path, "2xx"): 2,
        (version, path, "429"): 2,
    }


async def test_ac22_rate_limited_real_route_is_counted_under_its_template(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings, rate_limit_per_minute=1) as env:
        client = env.client(IP_A)
        first = await client.get(PHOTOS, params={"sol": 1})
        second = await client.get(PHOTOS, params={"sol": 2})
        assert (first.status_code, second.status_code) == (200, 429)
        await flush(env.app)

    assert await usage_rows(usage_db) == {("v2", PHOTOS, "2xx"): 1, ("v2", PHOTOS, "429"): 1}


async def test_ac22_rate_limited_route_with_path_parameter_is_counted_under_its_template(
    settings: Settings, usage_db: Factory
) -> None:
    template = f"{ROVERS}/{{rover}}"
    async with usage_app(settings, rate_limit_per_minute=1) as env:
        client = env.client(IP_A)
        first = await client.get(f"{ROVERS}/curiosity")
        second = await client.get(f"{ROVERS}/spirit")
        assert first.status_code == 200, "the rovers are seeded by the migrations"
        assert second.status_code == 429
        await flush(env.app)

    assert await usage_rows(usage_db) == {
        ("v2", template, "2xx"): 1,
        ("v2", template, "429"): 1,
    }, "the template, not the concrete rover names"


async def test_ac22_rate_limited_unknown_api_path_falls_back_to_unmatched(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings, rate_limit_per_minute=2) as env:
        client = env.client(IP_A)
        statuses = [(await client.get(f"/api/v2/nothing-{i}")).status_code for i in range(4)]
        assert statuses == [404, 404, 429, 429]
        await flush(env.app)

    assert await usage_rows(usage_db) == {
        ("v2", UNMATCHED, "4xx"): 2,
        ("v2", UNMATCHED, "429"): 2,
    }


async def test_ac22_busy_heavy_query_gate_503_is_counted_as_5xx(
    settings: Settings, usage_db: Factory
) -> None:
    heavy = "/api/v2/rovers/curiosity/photos?date_min=2012-08-06&sample_type=full"
    async with usage_app(settings, heavy_query_concurrency=1) as env:
        gate = env.app.state.heavy_query_gate
        gate.in_use = gate.limit  # every place is taken
        try:
            response = await env.client(IP_A).get(heavy)
        finally:
            gate.in_use = 0
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "service_busy"
        await flush(env.app)

    assert await usage_rows(usage_db) == {("v2", f"{ROVERS}/{{rover}}/photos", "5xx"): 1}


async def test_ac22_unhandled_error_is_counted_as_5xx(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        response = await env.client(IP_A).get(BOOM_V2)
        assert response.status_code == 500
        await flush(env.app)

    assert await usage_rows(usage_db) == {("v2", BOOM_V2, "5xx"): 1}


async def test_ac22_scanner_and_non_api_paths_are_not_counted_at_all(
    settings: Settings, usage_db: Factory
) -> None:
    scanners = ["/wp-login.php", "/xmlrpc.php", "/.env", "/a/b/c/d", "/phpmyadmin/index.php"]
    others = ["/health", "/docs", "/openapi.json", "/", "/api", "/apiary", "/mars-photos/other"]
    async with usage_app(settings) as env:
        client = env.client(IP_C)
        for path in scanners:
            assert (await client.get(path)).status_code == 404, path
        for path in others:
            await client.get(path)  # the status does not matter, the absence of rows does
        await flush(env.app)

    assert await usage_rows(usage_db) == {}
    assert await seen_count(usage_db) == 0, "clients are counted from API requests only"


@pytest.mark.parametrize(
    ("path", "version"),
    [
        pytest.param("/api/v2/nothing-here", "v2", id="v2"),
        pytest.param("/api/v1/nothing-here", "v1", id="v1"),
        pytest.param("/mars-photos/api/v1/nothing-here", "v1", id="v1-mars-photos"),
        pytest.param("/api/v2/a/b/c/d", "v2", id="v2-deep"),
    ],
)
async def test_ac22_unknown_path_under_an_api_prefix_is_unmatched_of_that_version(
    settings: Settings, usage_db: Factory, path: str, version: str
) -> None:
    async with usage_app(settings) as env:
        response = await env.client(IP_C).get(path)
        assert response.status_code in (400, 404), response.text
        await flush(env.app)

    assert await usage_rows(usage_db) == {(version, UNMATCHED, "4xx"): 1}
    assert await seen_count(usage_db) == 1


async def test_ac22_unknown_api_path_is_unmatched_and_not_stored_raw(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        client = env.client(IP_A)
        for name in ("nothing-1", "nothing-2"):
            assert (await client.get(f"/api/v2/{name}")).status_code == 404
        await flush(env.app)

    rows = await usage_rows(usage_db)
    assert sum(rows.values()) == 2
    assert {key[1] for key in rows} == {UNMATCHED}
    assert {key[2] for key in rows} == {"4xx"}
    assert "nothing" not in await table_dump(usage_db)


# --- AC-23: distinct clients, no addresses stored ------------------------------------------

IPV6_NET_1 = ("2001:db8:1:2::1", "2001:db8:1:2:abcd:ef01:2345:6789")  # one /64
IPV6_OTHER_64 = "2001:db8:1:3::1"  # another /64 (same /48)


async def hit(env: KeysApp, ips: list[str]) -> None:
    for ip in ips:
        response = await env.client(ip, {"User-Agent": USER_AGENT}).get(SMALL_V2)
        assert response.status_code == 200, (ip, response.text)


async def test_ac23_two_ipv4_and_two_addresses_of_one_ipv6_64_are_three_clients(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        await hit(env, [IP_A, IP_B, *IPV6_NET_1])
        await flush(env.app)
        assert await seen_count(usage_db, PINNED_DAY) == 3
        await roll_up(env.app, PINNED_DAY)

    assert await daily_clients(usage_db) == {PINNED_DAY: 3}


async def test_ac23_different_ipv6_64_networks_are_different_clients(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        await hit(env, [IPV6_NET_1[0], IPV6_OTHER_64])
        await flush(env.app)

    assert await seen_count(usage_db) == 2


async def test_ac23_repeated_requests_of_one_client_count_once(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        await hit(env, [IP_A] * 5)
        await flush(env.app)
        await hit(env, [IP_A])
        await flush(env.app)

    assert await seen_count(usage_db) == 1
    assert await usage_rows(usage_db) == {("v2", SMALL_V2, "2xx"): 6}


async def test_ac23_no_address_and_no_user_agent_in_any_usage_table(
    settings: Settings, usage_db: Factory
) -> None:
    ips = [IP_A, IP_B, *IPV6_NET_1, IPV6_OTHER_64]
    async with usage_app(settings) as env:
        await hit(env, ips)
        await flush(env.app)
        await roll_up(env.app, PINNED_DAY)

    dump = await table_dump(usage_db)
    assert dump
    for ip in ips:
        assert ip not in dump, ip
        assert ipaddress.ip_address(ip).packed.hex() not in dump
    for fragment in ("203.0.113", "2001:db8", "2001:0db8", "SecretBrowser", "unique-agent"):
        assert fragment.lower() not in dump.lower(), fragment


async def test_ac23_client_hash_is_a_16_byte_salted_value_not_a_plain_hash(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        await hit(env, [IP_A])
        await flush(env.app)

    async with usage_db() as session:
        hashes = [
            bytes(value)
            for value in (await session.execute(text("SELECT client_hash FROM api_clients_seen")))
            .scalars()
            .all()
        ]
    assert len(hashes) == 1 and len(hashes[0]) == 16
    address = ipaddress.ip_address(IP_A)
    unsalted = {
        hashlib.blake2b(candidate, digest_size=16).digest()
        for candidate in (IP_A.encode(), address.packed)
    } | {hashlib.sha256(IP_A.encode()).digest()[:16], hashlib.md5(IP_A.encode()).digest()}
    assert hashes[0] not in unsalted


async def test_ac23_a_new_process_uses_a_new_salt(settings: Settings, usage_db: Factory) -> None:
    """The salt lives in memory only: after a restart the same client hashes differently."""
    for _ in range(2):
        async with usage_app(settings) as env:
            await hit(env, [IP_A])
            await flush(env.app)

    async with usage_db() as session:
        distinct = await session.scalar(
            text("SELECT count(DISTINCT client_hash) FROM api_clients_seen")
        )
    assert distinct == 2


async def test_ac23_rollup_keeps_the_aggregate_and_deletes_the_hashes_of_that_day(
    settings: Settings, usage_db: Factory
) -> None:
    old = PINNED_DAY - timedelta(days=5)
    running = PINNED_DAY + timedelta(days=2)  # the day shown by the clock in `roll_up(old)`

    async with usage_app(settings) as env:
        await insert_seen(usage_db, old, 3)
        await insert_seen(usage_db, running, 2, seed=1)
        await roll_up(env.app, old)
        assert await daily_clients(usage_db) == {old: 3}
        assert await seen_count(usage_db, old) == 0
        assert await seen_count(usage_db, running) == 2, "the running day keeps its hashes"

        await roll_up(env.app, old)  # a repeat is idempotent
        assert await daily_clients(usage_db) == {old: 3}


async def test_ac23_clients_come_from_api_requests_only(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        await env.client(IP_C).get("/wp-login.php")
        await env.client(IP_C).get("/health")
        await hit(env, [IP_A])
        await flush(env.app)

    assert await seen_count(usage_db) == 1


async def test_ac23_late_hashes_of_a_past_day_never_lower_its_client_count(
    settings: Settings, usage_db: Factory
) -> None:
    """Hashes buffered before midnight can be flushed after the rollup of their day."""
    old = PINNED_DAY - timedelta(days=5)
    async with usage_app(settings) as env:
        await insert_seen(usage_db, old, 3)
        await roll_up(env.app, old)
        assert await daily_clients(usage_db) == {old: 3}

        env.app.state.usage_counter.clock = lambda: at(old, 23, 59)
        await hit(env, [IP_A, IP_B])  # two late clients of `old`
        await flush(env.app)
        await roll_up(env.app, old)

        assert await daily_clients(usage_db) == {old: 3}, "2 late hashes < 3: never lowered"
        await roll_up(env.app, old)
        assert await daily_clients(usage_db) == {old: 3}


async def test_ac23_report_of_yesterday_stays_correct_around_midnight_and_late_hashes(
    settings: Settings, usage_db: Factory
) -> None:
    yesterday = PINNED_DAY - timedelta(days=1)
    async with usage_app(settings) as env:
        service = env.app.state.usage_service

        async def clients_of_yesterday() -> int:
            async with usage_db() as session:
                report = await service.report(session, yesterday, yesterday, "day")
            return report.days[0].clients

        await insert_usage(usage_db, yesterday, "v2", ROVERS, "2xx", 3)
        await insert_seen(usage_db, yesterday, 3)
        pin_clock(env.app)  # "today" is PINNED_DAY: the job runs just after midnight
        await service.rollup()
        assert await clients_of_yesterday() == 3

        env.app.state.usage_counter.clock = lambda: at(yesterday, 23, 59)
        await hit(env, [IP_A, IP_B])  # late hashes of yesterday arrive after the job
        await flush(env.app)
        # Yesterday is not summed up yet (one day of margin): 3 held + 2 late hashes.
        assert await clients_of_yesterday() == 5
        pin_clock(env.app, PINNED_DAY + timedelta(days=1))
        await service.rollup()
        assert await clients_of_yesterday() == 5


# --- AC-25: switch, failures --------------------------------------------------------------


async def test_ac25_disabled_counts_nothing_and_responses_are_unchanged(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as on:
        expected = await on.client(IP_A).get(ROVERS)
        expected_404 = await on.client(IP_A).get("/wp-login.php")
        await flush(on.app)
    await clean_usage_tables(usage_db)

    async with usage_app(settings, usage_stats_enabled=False) as off:
        client = off.client(IP_A, {"User-Agent": USER_AGENT})
        response = await client.get(ROVERS)
        response_404 = await client.get("/wp-login.php")
        assert off.app.state.usage_counter is None
        await flush(off.app)

    assert (response.status_code, response.content) == (expected.status_code, expected.content)
    assert response_404.status_code == expected_404.status_code
    assert await usage_rows(usage_db) == {}
    assert await seen_count(usage_db) == 0
    assert await table_dump(usage_db) == ""


async def test_ac25_database_failure_does_not_break_requests_and_logs_one_warning(
    settings: Settings, usage_db: Factory
) -> None:
    async def rename(old: str, new: str) -> None:
        async with usage_db() as session:
            await session.execute(text(f"ALTER TABLE {old} RENAME TO {new}"))
            await session.commit()

    async with usage_app(settings) as env:
        client = env.client(IP_A)
        for _ in range(3):
            assert (await client.get(SMALL_V2)).status_code == 200

        await rename("api_usage_daily", "api_usage_daily_off")
        try:
            assert env.app.state.usage_counter.pending == 3
            with usage_warnings() as records:
                await flush_usage(env.app.state.usage_service)
            assert env.app.state.usage_counter.pending == 3, "the buffer is kept"
            warnings = [r for r in records if r.levelno == logging.WARNING]
            assert len(warnings) == 1, [r.getMessage() for r in records]

            for _ in range(2):  # the API keeps answering while the writes fail
                assert (await client.get(SMALL_V2)).status_code == 200
        finally:
            await rename("api_usage_daily_off", "api_usage_daily")

        await flush(env.app)  # the buffer was kept: everything arrives with the next attempt

    assert await usage_rows(usage_db) == {("v2", SMALL_V2, "2xx"): 5}


async def test_ac25_failure_of_the_clients_table_keeps_the_whole_buffer_for_the_next_flush(
    settings: Settings, usage_db: Factory
) -> None:
    """One transaction: when the clients write fails nothing is lost and nothing is doubled."""
    async with usage_app(settings) as env:
        async with usage_db() as session:
            await session.execute(
                text("ALTER TABLE api_clients_seen RENAME TO api_clients_seen_off")
            )
            await session.commit()
        try:
            client = env.client(IP_A)
            assert (await client.get(BOOM_V2)).status_code == 500
            assert (await client.get(SMALL_V2)).status_code == 200
            with pytest.raises(Exception):  # noqa: B017 - the service reports the failure
                await flush(env.app)
            assert (await client.get(SMALL_V2)).status_code == 200
        finally:
            async with usage_db() as session:
                await session.execute(
                    text("ALTER TABLE api_clients_seen_off RENAME TO api_clients_seen")
                )
                await session.commit()
        await flush(env.app)

    rows = await usage_rows(usage_db)
    assert rows.get(("v2", BOOM_V2, "5xx")) == 1
    assert rows.get(("v2", SMALL_V2, "2xx")) == 2


async def test_ac25_dropped_counters_are_reported_by_one_warning_of_flush_usage(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        counter = env.app.state.usage_counter
        assert (await env.client(IP_A).get(SMALL_V2)).status_code == 200
        counter.dropped = 7  # as if the buffer had overflowed
        counter.dropped_clients = 3

        with usage_warnings() as records:
            await flush_usage(env.app.state.usage_service)

    assert len(records) == 1, [r.getMessage() for r in records]
    assert "dropped_requests=7 dropped_clients=3" in records[0].getMessage()
    assert await usage_rows(usage_db) == {("v2", SMALL_V2, "2xx"): 1}, "the rest is written"


async def test_ac25_flush_usage_without_drops_logs_no_warning_and_a_drop_is_reported_once(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        counter = env.app.state.usage_counter
        service = env.app.state.usage_service
        await env.client(IP_A).get(SMALL_V2)
        with usage_warnings() as quiet:
            await flush_usage(service)
        counter.dropped = 2
        counter.dropped_clients = 1
        with usage_warnings() as first:
            await flush_usage(service)
        with usage_warnings() as again:
            await flush_usage(service)

    assert quiet == []
    assert len(first) == 1
    assert again == [], "a drop is reported once, not on every flush"


async def test_ac25_shutdown_flushes_the_buffer_without_a_manual_flush(
    settings: Settings, usage_db: Factory
) -> None:
    async with usage_app(settings) as env:
        for client in (env.client(IP_A), env.client(IP_B)):
            assert (await client.get(SMALL_V2)).status_code == 200
        assert env.app.state.usage_counter.pending == 2
        assert await usage_rows(usage_db) == {}
    # Leaving the lifespan wrote the buffer: no flush was called by the test.

    assert await usage_rows(usage_db) == {("v2", SMALL_V2, "2xx"): 2}
    assert await seen_count(usage_db) == 2
