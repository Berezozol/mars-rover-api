"""Migration 0023 (`ix_photos_rover_id_camera_id_taken_at`): up, down, up, no drift.

Same safety rules as test_taken_at_index_migration.py (module marker, head restored in
`finally`). The index `(rover_id, camera_id, taken_at DESC, id DESC)` serves the per-camera
parts of a multi-camera taken_at sort; nothing else changes.
"""

import asyncio

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from tests.integration.test_ingenuity_roundtrip import _autocommit
from tests.integration.test_migrations_roundtrip import _db_state, _fetch

pytestmark = [pytest.mark.integration, pytest.mark.migrations_roundtrip]

INDEX = "ix_photos_rover_id_camera_id_taken_at"
_INDEX_SQL = f"SELECT indexdef FROM pg_indexes WHERE tablename = 'photos' AND indexname = '{INDEX}'"
_NAMES_SQL = "SELECT indexname FROM pg_indexes WHERE tablename = 'photos'"
_EXPECTED_DEF = (
    f"CREATE INDEX {INDEX} ON public.photos USING btree "
    "(rover_id, camera_id, taken_at DESC, id DESC)"
)


def _index_names(url: str) -> set[str]:
    return {row["indexname"] for row in asyncio.run(_fetch(url, _NAMES_SQL))}


def test_migration_0023_follows_0022(alembic_cfg: AlembicConfig) -> None:
    revision = ScriptDirectory.from_config(alembic_cfg).get_revision("0023")

    assert revision is not None
    assert revision.down_revision == "0022"


def test_up_creates_exactly_the_camera_taken_at_index(migrated_db: str) -> None:
    rows = asyncio.run(_fetch(migrated_db, _INDEX_SQL))

    assert [" ".join(row["indexdef"].split()) for row in rows] == [_EXPECTED_DEF]


def test_the_index_is_valid_and_ready(migrated_db: str) -> None:
    """A failed CREATE INDEX CONCURRENTLY leaves an invalid index behind."""
    rows = asyncio.run(
        _fetch(
            migrated_db,
            "SELECT i.indisvalid, i.indisready FROM pg_index i "
            f"JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = '{INDEX}'",
        )
    )

    assert rows == [{"indisvalid": True, "indisready": True}]


def test_down_drops_only_the_index_and_up_restores_it(
    migrated_db: str, alembic_cfg: AlembicConfig
) -> None:
    try:
        command.upgrade(alembic_cfg, "0023")
        before = _index_names(migrated_db)
        assert INDEX in before

        command.downgrade(alembic_cfg, "0022")
        assert asyncio.run(_db_state(migrated_db))["versions"] == ["0022"]
        assert _index_names(migrated_db) == before - {INDEX}

        command.upgrade(alembic_cfg, "0023")
        assert asyncio.run(_db_state(migrated_db))["versions"] == ["0023"]
        rows = asyncio.run(_fetch(migrated_db, _INDEX_SQL))
        assert [" ".join(row["indexdef"].split()) for row in rows] == [_EXPECTED_DEF]
    finally:
        command.upgrade(alembic_cfg, "head")


@pytest.mark.parametrize("valid", [False, True], ids=["invalid-leftover", "already-built"])
def test_rerun_after_an_interrupted_upgrade(
    migrated_db: str, alembic_cfg: AlembicConfig, valid: bool
) -> None:
    """A crash during the build leaves an INVALID index (replaced by the rerun); a crash before
    the version is stored leaves a valid one (kept)."""
    oid_sql = f"SELECT indexrelid::bigint AS oid, indisvalid FROM pg_index WHERE indexrelid = '{INDEX}'::regclass"  # noqa: E501
    try:
        command.downgrade(alembic_cfg, "0022")
        asyncio.run(
            _autocommit(
                migrated_db,
                _EXPECTED_DEF,
                f"UPDATE pg_index SET indisvalid = {valid} WHERE indexrelid = '{INDEX}'::regclass",
            )
        )
        left = asyncio.run(_fetch(migrated_db, oid_sql))[0]
        assert left["indisvalid"] is valid

        command.upgrade(alembic_cfg, "0023")

        assert asyncio.run(_db_state(migrated_db))["versions"] == ["0023"]
        now = asyncio.run(_fetch(migrated_db, oid_sql))[0]
        assert now["indisvalid"] is True
        assert (now["oid"] == left["oid"]) is valid
    finally:
        command.upgrade(alembic_cfg, "head")


def test_alembic_check_reports_no_drift(alembic_cfg: AlembicConfig) -> None:
    """Models and migrations agree (the index is declared in app/db/models.py)."""
    command.check(alembic_cfg)
