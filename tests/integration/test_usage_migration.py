"""AC-26 (stage 23 part B): migration 0022 `api_usage` (spec section 6).

Up: `api_usage_daily` (PK day, api_version, route, status_class; `requests bigint not null`),
`api_clients_seen` (PK day, client_hash bytea), `api_clients_daily` (PK day; `clients integer
not null`). Down: the three tables are dropped, nothing else is touched; up again works.
Structure tests run in the rolled-back `db_session`; the round trip changes the schema and
carries `migrations_roundtrip` (runs last), restoring head in `finally`.
"""

import asyncio

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.test_migrations_roundtrip import _db_state, _fetch

pytestmark = pytest.mark.integration
roundtrip = pytest.mark.migrations_roundtrip

TABLES = {"api_usage_daily", "api_clients_seen", "api_clients_daily"}
COLUMN_TYPES = {
    "api_usage_daily": {
        "day": "date",
        "api_version": "text",
        "route": "text",
        "status_class": "text",
        "requests": "bigint",
    },
    "api_clients_seen": {"day": "date", "client_hash": "bytea"},
    "api_clients_daily": {"day": "date", "clients": "integer"},
}
PRIMARY_KEYS = {
    "api_usage_daily": ["day", "api_version", "route", "status_class"],
    "api_clients_seen": ["day", "client_hash"],
    "api_clients_daily": ["day"],
}


def test_ac26_revision_0022_follows_0021(alembic_cfg: AlembicConfig) -> None:
    revision = ScriptDirectory.from_config(alembic_cfg).get_revision("0022")

    assert revision is not None
    assert revision.down_revision == "0021"


@pytest.mark.parametrize("table", sorted(COLUMN_TYPES))
async def test_ac26_columns_have_the_documented_types_and_are_not_null(
    db_session: AsyncSession, table: str
) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t"
            ),
            {"t": table},
        )
    ).all()

    assert {r.column_name: r.data_type for r in rows} == COLUMN_TYPES[table]
    assert {r.is_nullable for r in rows} == {"NO"}


@pytest.mark.parametrize("table", sorted(PRIMARY_KEYS))
async def test_ac26_primary_key_columns_in_order(db_session: AsyncSession, table: str) -> None:
    columns = (
        await db_session.execute(
            text(
                "SELECT a.attname FROM pg_index i "
                "JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON true "
                "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
                "WHERE i.indrelid = CAST(:t AS regclass) AND i.indisprimary ORDER BY k.ord"
            ),
            {"t": f"public.{table}"},
        )
    ).scalars()

    assert list(columns) == PRIMARY_KEYS[table]


async def test_ac26_usage_row_with_the_same_key_is_rejected(db_session: AsyncSession) -> None:
    insert = text(
        "INSERT INTO api_usage_daily (day, api_version, route, status_class, requests) "
        "VALUES ('2026-12-01', 'v2', '/api/v2/photos', '2xx', 1)"
    )
    await db_session.execute(insert)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(insert)


async def test_ac26_requests_cannot_be_null(db_session: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO api_usage_daily (day, api_version, route, status_class, requests) "
                    "VALUES ('2026-12-01', 'v2', '/api/v2/photos', '2xx', NULL)"
                )
            )


# --- round trip (changes the schema: runs last) ---


async def _tables(url: str) -> set[str]:
    state = await _db_state(url)
    return TABLES & set(state["tables"])


@roundtrip
def test_ac26_upgrade_downgrade_upgrade_creates_and_drops_the_tables(
    migrated_db: str, alembic_cfg: AlembicConfig
) -> None:
    head = ScriptDirectory.from_config(alembic_cfg).get_current_head()
    try:
        before = asyncio.run(_db_state(migrated_db))
        assert asyncio.run(_tables(migrated_db)) == TABLES

        command.downgrade(alembic_cfg, "0021")

        down = asyncio.run(_db_state(migrated_db))
        assert down["versions"] == ["0021"]
        assert asyncio.run(_tables(migrated_db)) == set()
        assert set(before["tables"]) - set(down["tables"]) == TABLES, "nothing else is dropped"

        command.upgrade(alembic_cfg, "head")

        after = asyncio.run(_db_state(migrated_db))
        assert after["versions"] == [head]
        assert asyncio.run(_tables(migrated_db)) == TABLES
        asyncio.run(
            _fetch(
                migrated_db,
                "SELECT count(*) FROM api_usage_daily UNION ALL "
                "SELECT count(*) FROM api_clients_seen UNION ALL "
                "SELECT count(*) FROM api_clients_daily",
            )
        )
    finally:
        command.upgrade(alembic_cfg, "head")
