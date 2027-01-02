"""Multi-camera taken_at sorts with a long-silent camera (503 on GET /api/v2/photos).

`list_photos_multi` runs one keys query per camera. Without an index on
(rover_id, camera_id, taken_at) the part of a silent camera walks the rover's whole
(rover_id, taken_at) index, filtering out every photo of the active cameras.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Camera
from app.repositories.photos import PhotoFilter, list_photos_multi, upsert_photos
from tests.conftest import build_record

pytestmark = pytest.mark.integration

ROVER = "perseverance"
ACTIVE, SILENT = "NAVCAM_LEFT", "MCZ_LEFT"
INDEX = "ix_photos_rover_id_camera_id_taken_at"
SORTS = ["-taken_at", "taken_at"]
OLD = datetime(2021, 3, 1, tzinfo=UTC)
NEW = datetime(2024, 3, 1, tzinfo=UTC)


def _record(source_id: str, camera: str, taken_at: datetime) -> Any:
    return build_record(
        source_id=source_id,
        camera_code=camera,
        taken_at=taken_at,
        earth_date=date(taken_at.year, taken_at.month, taken_at.day),
    )


async def _camera_ids(session: AsyncSession) -> dict[str, int]:
    stmt = select(Camera.code, Camera.id).where(
        Camera.rover_id == ROVER, Camera.code.in_([ACTIVE, SILENT])
    )
    return {code: camera_id for code, camera_id in await session.execute(stmt)}


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


async def _explain_keys_query(session: AsyncSession, camera_ids: list[int], sort: str) -> dict:
    """EXPLAIN ANALYZE of the keys query exactly as `list_photos_multi` sends it."""
    statements: list[tuple[str, Any]] = []

    def capture(conn: Any, cursor: Any, statement: str, parameters: Any, *args: Any) -> None:
        statements.append((statement, parameters))

    connection = await session.connection()
    event.listen(connection.sync_connection, "before_cursor_execute", capture)
    try:
        flt = PhotoFilter(ROVER, camera_ids=camera_ids)
        await list_photos_multi(session, [flt], sort, 25, 0)
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", capture)

    sql, parameters = statements[0]
    assert "UNION ALL" in sql  # one part per camera
    result = await connection.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", parameters)
    raw = result.scalar_one()
    return (json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]


# 12: a handful of old photos. 600: enough for the planner to walk (rover_id, taken_at) and
# filter by camera when the per-camera index is missing, as it did on production data.
@pytest.mark.parametrize("silent_count", [12, 600], ids=["silent-12", "silent-600"])
@pytest.mark.parametrize("sort", SORTS)
async def test_keys_query_of_a_silent_camera_reads_its_own_index_without_filtered_rows(
    clean_db: async_sessionmaker[AsyncSession], sort: str, silent_count: int
) -> None:
    async with clean_db() as session:
        active = [_record(f"active-{n}", ACTIVE, NEW + timedelta(minutes=n)) for n in range(5000)]
        silent = [
            _record(f"silent-{n}", SILENT, OLD + timedelta(minutes=n)) for n in range(silent_count)
        ]
        await upsert_photos(session, ROVER, active + silent)
        await session.commit()
        await session.execute(text("ANALYZE photos"))
        await session.commit()
        ids = await _camera_ids(session)

        plan = await _explain_keys_query(session, [ids[ACTIVE], ids[SILENT]], sort)

    silent_condition = f"camera_id = {ids[SILENT]})"
    scans = [
        node
        for node in _nodes(plan)
        if any(
            silent_condition in node.get(key, "")
            for key in ("Index Cond", "Recheck Cond", "Filter")
        )
    ]
    assert [(n["Node Type"], n.get("Index Name")) for n in scans] in (
        [("Index Scan", INDEX)],
        [("Index Only Scan", INDEX)],
    ), json.dumps(plan, indent=1)
    # The merge above may stop after the first row of this part, so only the bounds are fixed.
    assert 1 <= scans[0]["Actual Rows"] <= silent_count
    assert scans[0].get("Rows Removed by Filter", 0) == 0


@pytest.mark.parametrize("sort", SORTS)
async def test_pages_of_a_silent_and_an_active_camera_have_the_exact_taken_at_id_order(
    db_session: AsyncSession, sort: str
) -> None:
    """Includes taken_at ties between the two cameras, broken by id in the sort direction."""
    minutes = {
        ACTIVE: [0, 2, 100, 101, 102, 102],
        SILENT: [0, 1, 2, 3],
    }
    records = [
        _record(f"{camera}-{position}", camera, OLD + timedelta(minutes=minute))
        for camera, values in minutes.items()
        for position, minute in enumerate(values)
    ]
    await upsert_photos(db_session, ROVER, records)
    ids = await _camera_ids(db_session)
    flt = PhotoFilter(ROVER, camera_ids=[ids[SILENT], ids[ACTIVE]])

    everything = await list_photos_multi(db_session, [flt], sort, 100, 0)
    pages = [await list_photos_multi(db_session, [flt], sort, 4, offset) for offset in (0, 4)]

    expected = sorted(everything, key=lambda p: (p.taken_at, p.id), reverse=sort.startswith("-"))
    assert {p.source_id for p in everything} == {r.source_id for r in records}
    assert [p.id for p in everything] == [p.id for p in expected]
    assert [p.id for page in pages for p in page] == [p.id for p in expected[:8]]
    assert [len(page) for page in pages] == [4, 4]
