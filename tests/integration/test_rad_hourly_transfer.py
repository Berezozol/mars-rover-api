"""`rad export` / `rad import` in format version 2 (stage 22, AC-46)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import text

from app.services.rad_sync import MAX_LIVE_SECONDS, OVERLAP_TOLERANCE_S
from tests._rad import (
    F_4842,
    F_4843,
    REV,
    Factory,
    RadHost,
    fixture_host,
    obs_block,
    rad_daily,
    rad_dataset,
    rad_file,
    rad_files,
    rad_hourly,
    run_rad,
    synthetic_host,
    synthetic_name,
    synthetic_path,
    utc_text,
    wipe_rad,
)
from tests.integration.test_rad_transfer import read_export, write_export

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("clean_db", "rad_env", "fake_sleep"),
]

V2 = "/api/v2"


@pytest.fixture
def host(upstream_router: respx.MockRouter, events: list[tuple[str, Any]]) -> RadHost:
    return fixture_host(upstream_router, events, F_4842, F_4843)


async def load() -> None:
    assert await run_rad("sync", "--from-sol", "4842", "--to-sol", "4843") == 0


async def snapshot4(factory: Factory) -> tuple[Any, ...]:
    return (
        await rad_files(factory),
        await rad_daily(factory),
        await rad_hourly(factory),
        await rad_dataset(factory),
    )


async def test_export_has_version_2_hourly_lines_and_the_new_daily_keys_ac46(
    host: RadHost, tmp_path: Path
) -> None:
    """AC-46: version 2, schema 0021, `{"t": "hourly"}` lines, new keys in the daily lines."""
    await load()
    out = tmp_path / "rad.jsonl.gz"

    assert await run_rad("export", "--output", str(out)) == 0

    lines = read_export(out)
    meta = lines[0]
    assert (meta["version"], meta["schema_revision"]) == (2, "0021")
    hourly = [line for line in lines if line["t"] == "hourly"]
    assert [(h["sol"], h["hour"], h["n_obs"]) for h in hourly] == [(4843, 0, 2)]
    assert {"live_s", "dose_b_mean", "dose_e_mean", "bu_count"} <= set(hourly[0])
    dailies = {d["sol"]: d for d in lines if d["t"] == "daily"}
    for daily in dailies.values():
        assert {"hourly_revision", "hourly_reject", "hourly_dropped"} <= set(daily)
    assert dailies[4843]["hourly_revision"] == REV and dailies[4843]["hourly_reject"] is None
    assert dailies[4842]["hourly_reject"] == "off_sol"


async def test_export_meta_counts_include_the_hours_ac46(host: RadHost, tmp_path: Path) -> None:
    await load()
    out = tmp_path / "rad.jsonl.gz"
    assert await run_rad("export", "--output", str(out)) == 0

    assert read_export(out)[0]["counts"] == {"file": 2, "daily": 2, "hourly": 1}


async def test_import_into_an_empty_database_restores_hours_and_the_api_answer_ac46(
    host: RadHost, clean_db: Factory, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    """AC-46: after the import `/radiation/{sol}` is the same as before the export."""
    await load()
    before = await snapshot4(clean_db)
    answers = {
        sol: (await client.get(f"{V2}/rovers/curiosity/radiation/{sol}")).json()
        for sol in (4842, 4843)
    }
    out = tmp_path / "rad.jsonl.gz"
    assert await run_rad("export", "--output", str(out)) == 0
    await wipe_rad(clean_db)

    assert await run_rad("import", "--input", str(out)) == 0

    assert (await snapshot4(clean_db))[:3] == before[:3]
    for sol, answer in answers.items():
        again = (await client.get(f"{V2}/rovers/curiosity/radiation/{sol}")).json()
        assert again == answer
    assert answers[4843]["hours"][0]["observations"] == 2
    assert answers[4842]["hours"] is None


async def test_import_replaces_the_hours_of_a_non_empty_database_ac46(
    host: RadHost, clean_db: Factory, tmp_path: Path
) -> None:
    await load()
    out = tmp_path / "rad.jsonl.gz"
    assert await run_rad("export", "--output", str(out)) == 0
    hours = await rad_hourly(clean_db)
    async with clean_db() as session:
        await session.execute(text("UPDATE rad_hourly SET n_obs = 9, hour = 7"))
        await session.commit()

    assert await run_rad("import", "--input", str(out)) == 0

    assert await rad_hourly(clean_db) == hours


@pytest.mark.parametrize(
    ("version", "revision"),
    [(1, "0017"), (2, "0017"), (1, "0021"), (2, "0020")],
    ids=["v1-0017", "v2-0017", "v1-0021", "v2-0020"],
)
async def test_import_of_an_old_format_exits_2_and_changes_nothing_ac46(
    host: RadHost, clean_db: Factory, tmp_path: Path, version: int, revision: str
) -> None:
    """AC-46 (amended): a file of version 1 / schema 0017 -> exit 2, database untouched."""
    await load()
    good = tmp_path / "good.gz"
    assert await run_rad("export", "--output", str(good)) == 0
    before = await snapshot4(clean_db)
    lines = [line for line in read_export(good) if line["t"] != "hourly"]
    lines[0]["version"], lines[0]["schema_revision"] = version, revision
    lines[0]["counts"].pop("hourly", None)
    for line in lines:
        if line["t"] == "daily":
            for key in ("hourly_revision", "hourly_reject", "hourly_dropped"):
                line.pop(key, None)
    bad = write_export(tmp_path / "old.gz", lines)

    assert await run_rad("import", "--input", str(bad)) == 2
    assert await snapshot4(clean_db) == before


@pytest.mark.parametrize("how", ["orphan-hour", "dup-hour", "hour-24", "hours-for-rejected"])
async def test_import_inconsistent_hours_exit_2_and_change_nothing_ac46(
    host: RadHost, clean_db: Factory, tmp_path: Path, how: str
) -> None:
    await load()
    good = tmp_path / "good.gz"
    assert await run_rad("export", "--output", str(good)) == 0
    before = await snapshot4(clean_db)
    lines = read_export(good)
    hour = next(line for line in lines if line["t"] == "hourly")
    if how == "orphan-hour":
        lines.append({**hour, "sol": 99999})
    elif how == "dup-hour":
        lines.append(dict(hour))
    elif how == "hour-24":
        hour["hour"] = 24
    else:
        hour["sol"] = 4842  # the rejected sol has no hours
    if how in ("orphan-hour", "dup-hour"):
        lines[0]["counts"]["hourly"] += 1
    bad = write_export(tmp_path / "bad.gz", lines)

    assert await run_rad("import", "--input", str(bad)) == 2
    assert await snapshot4(clean_db) == before


async def export_lines(tmp_path: Path) -> tuple[list[dict[str, Any]], Any]:
    await load()
    good = tmp_path / "good.gz"
    assert await run_rad("export", "--output", str(good)) == 0
    return read_export(good), good


def by_kind(lines: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [line for line in lines if line["t"] == kind]


@pytest.mark.parametrize(
    "how",
    [
        "live-tiny",
        "live-1e-300",
        "bu-over-int64",
        "sum-mismatch-accepted",
        "dropped-mismatch-rejected",
    ],
)
async def test_import_review_bounds_exit_2_and_change_nothing_ac46(
    host: RadHost, clean_db: Factory, tmp_path: Path, how: str
) -> None:
    lines, _ = await export_lines(tmp_path)
    before = await snapshot4(clean_db)
    hour = by_kind(lines, "hourly")[0]
    dailies = {d["sol"]: d for d in by_kind(lines, "daily")}
    if how == "live-tiny":
        hour["live_s"] = 0.5
    elif how == "live-1e-300":
        hour["live_s"] = 1e-300
    elif how == "bu-over-int64":
        hour["bu_count"] = 2**63
    elif how == "sum-mismatch-accepted":
        dailies[4843]["hourly_dropped"] += 1
    else:
        dailies[4842]["hourly_dropped"] = 1
    bad = write_export(tmp_path / "bad.gz", lines)

    assert await run_rad("import", "--input", str(bad)) == 2
    assert await snapshot4(clean_db) == before


def long_hour_file(lines: list[dict[str, Any]], tmp_path: Path, n_obs: int, live_s: float) -> Path:
    """Rewrite the exported hour of sol 4843 to `n_obs` / `live_s`, keeping n_used consistent."""
    hour = by_kind(lines, "hourly")[0]
    daily = next(d for d in by_kind(lines, "daily") if d["sol"] == 4843)
    daily["n_used"] += n_obs - hour["n_obs"]
    hour["n_obs"], hour["live_s"] = n_obs, live_s
    return write_export(tmp_path / "long.gz", lines)


@pytest.mark.parametrize(
    ("n_obs", "live_s"),
    [(4, 3840.0), (2, 7264.0)],
    ids=["four-observations-3840s", "two-observations-7264s"],
)
async def test_import_hour_with_live_time_above_the_hour_length_is_accepted(
    host: RadHost, clean_db: Factory, tmp_path: Path, n_obs: int, live_s: float
) -> None:
    """Regression: an observation belongs to the hour of its middle, so an hour may hold more
    live time than the 3698.97 s of the Martian hour; `rad import` must not refuse it."""
    lines, _ = await export_lines(tmp_path)
    bad = long_hour_file(lines, tmp_path, n_obs, live_s)
    await wipe_rad(clean_db)

    assert await run_rad("import", "--input", str(bad)) == 0

    (stored,) = await rad_hourly(clean_db)
    assert (stored["sol"], stored["n_obs"], stored["live_s"]) == (4843, n_obs, live_s)


@pytest.mark.parametrize(
    ("n_obs", "live_s"),
    [(1, 7300.0), (2, 14_500.0)],
    ids=["one-observation-7300s", "two-observations-14500s"],
)
async def test_import_hour_above_n_obs_times_max_live_exits_2_with_line_number_and_changes_nothing(
    host: RadHost,
    clean_db: Factory,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    n_obs: int,
    live_s: float,
) -> None:
    """The upper bound is an invariant: live_s <= n_obs * MAX_LIVE_SECONDS."""
    assert live_s > n_obs * MAX_LIVE_SECONDS
    lines, _ = await export_lines(tmp_path)
    before = await snapshot4(clean_db)
    number = next(i for i, line in enumerate(lines, start=1) if line["t"] == "hourly")
    bad = long_hour_file(lines, tmp_path, n_obs, live_s)
    capsys.readouterr()

    assert await run_rad("import", "--input", str(bad)) == 2

    assert f"line {number}" in capsys.readouterr().err
    assert await snapshot4(clean_db) == before


async def test_four_long_observations_in_one_hour_survive_sync_export_import(
    upstream_router: respx.MockRouter,
    events: list[tuple[str, Any]],
    clean_db: Factory,
    tmp_path: Path,
) -> None:
    """End to end: 4 observations of 960 s with middles in hour 0 -> live_s 3840 > 3698.97 ->
    export -> import into an empty database -> the same hour row."""
    base = datetime(2026, 3, 21, 17, 18, 0, tzinfo=UTC)  # LMST about 00:06 of sol 4843
    starts = [-150, 820, 1790, 2760]  # 970 s apart: no overlap, all middles in hour 0
    blocks = [
        obs_block(i * 2, live=960, utc=utc_text(base + timedelta(seconds=s)))
        for i, s in enumerate(starts)
    ]
    body = rad_file(4843, blocks, start_time=utc_text(base + timedelta(seconds=starts[0])))
    path = synthetic_path(synthetic_name(4843))
    synthetic_host(upstream_router, events, {path: body})
    assert await run_rad("sync", "--from-sol", "4843", "--to-sol", "4843") == 0
    (hour,) = await rad_hourly(clean_db, 4843)
    assert (hour["hour"], hour["n_obs"], hour["live_s"]) == (0, 4, 3840.0)
    before = await snapshot4(clean_db)
    out = tmp_path / "rad.jsonl.gz"
    assert await run_rad("export", "--output", str(out)) == 0
    await wipe_rad(clean_db)

    assert await run_rad("import", "--input", str(out)) == 0

    assert (await snapshot4(clean_db))[:3] == before[:3]
    assert await rad_hourly(clean_db, 4843) == [hour]


async def test_observations_overlapping_within_the_tolerance_survive_sync_export_import(
    upstream_router: respx.MockRouter,
    events: list[tuple[str, Any]],
    clean_db: Factory,
    tmp_path: Path,
) -> None:
    """End to end: 4 observations of 960 s starting 920 s apart (overlap 40 s <= tolerance)
    are all kept by sync; export -> import into an empty database gives equal rows."""
    base = datetime(2026, 3, 21, 17, 18, 0, tzinfo=UTC)
    starts = [-150, 770, 1690, 2610]
    assert 960 - (starts[1] - starts[0]) <= OVERLAP_TOLERANCE_S
    blocks = [
        obs_block(i * 2, live=960, utc=utc_text(base + timedelta(seconds=s)))
        for i, s in enumerate(starts)
    ]
    body = rad_file(4843, blocks, start_time=utc_text(base + timedelta(seconds=starts[0])))
    path = synthetic_path(synthetic_name(4843))
    synthetic_host(upstream_router, events, {path: body})
    assert await run_rad("sync", "--from-sol", "4843", "--to-sol", "4843") == 0
    (hour,) = await rad_hourly(clean_db, 4843)
    assert (hour["n_obs"], hour["live_s"]) == (4, 3840.0)
    before = await snapshot4(clean_db)
    out = tmp_path / "rad.jsonl.gz"
    assert await run_rad("export", "--output", str(out)) == 0
    await wipe_rad(clean_db)

    assert await run_rad("import", "--input", str(out)) == 0

    assert (await snapshot4(clean_db))[:3] == before[:3]
    assert await rad_hourly(clean_db, 4843) == [hour]


async def test_import_daily_live_time_above_the_sol_length_is_accepted(
    host: RadHost, clean_db: Factory, tmp_path: Path
) -> None:
    """Regression: the day's live time may exceed 90000 s when n_used is large enough."""
    lines, _ = await export_lines(tmp_path)
    daily = next(d for d in by_kind(lines, "daily") if d["sol"] == 4843)
    extra = 13 - daily["n_used"]  # 13 * 7200 = 93600 >= 91000
    daily["n_used"] += extra
    daily["hourly_dropped"] += extra
    daily["live_s"] = 91_000.0
    bad = write_export(tmp_path / "long-day.gz", lines)
    await wipe_rad(clean_db)

    assert await run_rad("import", "--input", str(bad)) == 0

    stored = {d["sol"]: d for d in await rad_daily(clean_db)}
    assert stored[4843]["live_s"] == 91_000.0


async def test_import_daily_live_time_above_n_used_times_max_live_exits_2_and_changes_nothing(
    host: RadHost, clean_db: Factory, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Invariant: the daily live_s <= n_used * MAX_LIVE_SECONDS (one second above is refused)."""
    lines, _ = await export_lines(tmp_path)
    before = await snapshot4(clean_db)
    number = next(i for i, d in enumerate(lines, start=1) if d["t"] == "daily" and d["sol"] == 4843)
    n_used = lines[number - 1]["n_used"]  # 3 in this fixture (2 in hours + 1 dropped)
    lines[number - 1]["live_s"] = n_used * MAX_LIVE_SECONDS + 100
    bad = write_export(tmp_path / "bad-day.gz", lines)
    capsys.readouterr()

    assert await run_rad("import", "--input", str(bad)) == 2

    assert f"line {number}" in capsys.readouterr().err
    assert await snapshot4(clean_db) == before


async def test_import_full_v2_file_with_only_the_schema_revision_changed_exits_2_ac46(
    host: RadHost, clean_db: Factory, tmp_path: Path
) -> None:
    lines, _ = await export_lines(tmp_path)
    before = await snapshot4(clean_db)
    lines[0]["schema_revision"] = "0020"
    bad = write_export(tmp_path / "bad.gz", lines)

    assert await run_rad("import", "--input", str(bad)) == 2
    assert await snapshot4(clean_db) == before


async def test_export_and_import_print_the_number_of_hours_ac46(
    host: RadHost, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    await load()
    out = tmp_path / "rad.jsonl.gz"
    capsys.readouterr()

    assert await run_rad("export", "--output", str(out)) == 0
    exported = capsys.readouterr().out
    assert await run_rad("import", "--input", str(out)) == 0
    imported = capsys.readouterr().out

    assert "1 hours" in exported
    assert "1 hours" in imported
