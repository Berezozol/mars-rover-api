"""Stage 23: move the automated sessions of Umami to a second website (AC-1...AC-6).

Spec: docs/proposals/stage-23-bot-filter.md, sections 1-3 and 7. The SQL files under test are
executed the way the caller of section 7 does it: one transaction opened by the caller,
`:'main_id'` / `:'bot_id'` substituted as string literals, unqualified table names resolved
through `search_path`. Each test builds minimal Umami tables in its own temporary schema of
the test database and drops it afterwards. Event ages are computed by the database clock
relative to `now()`, far enough from the one hour limit to be deterministic.
"""

import re
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.integration

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "vps"
SPLIT_SQL = _DEPLOY / "umami-split-bots.sql"
UNDO_SQL = _DEPLOY / "umami-split-bots-undo.sql"

MAIN_ID = "11111111-1111-4111-8111-111111111111"
BOT_ID = "22222222-2222-4222-8222-222222222222"
OTHER_ID = "33333333-3333-4333-8333-333333333333"

# The robot signature of spec section 1, in the spelling Umami stores it.
SIGNATURE = {"browser": "chrome", "os": "Linux", "screen": "1920x1080", "language": "en-US"}

PAGEVIEW = 1
CUSTOM_EVENT = 2
OLD = 24 * 60  # minutes: a comfortably old event

_SCHEMA_DDL = """
CREATE TABLE website (website_id uuid PRIMARY KEY);
CREATE TABLE session (
    session_id uuid PRIMARY KEY,
    website_id uuid NOT NULL,
    browser varchar(20),
    os varchar(20),
    device varchar(20),
    screen varchar(11),
    language varchar(35),
    country char(2),
    region varchar(20),
    city varchar(50),
    created_at timestamptz,
    distinct_id varchar(50)
);
CREATE TABLE website_event (
    event_id uuid PRIMARY KEY,
    website_id uuid NOT NULL,
    session_id uuid NOT NULL,
    visit_id uuid NOT NULL,
    created_at timestamptz,
    url_path varchar(500) NOT NULL,
    event_type integer NOT NULL
);
CREATE TABLE event_data (
    event_data_id uuid PRIMARY KEY,
    website_id uuid NOT NULL,
    website_event_id uuid NOT NULL
);
CREATE TABLE session_data (
    session_data_id uuid PRIMARY KEY,
    website_id uuid NOT NULL,
    session_id uuid NOT NULL
);
"""


@dataclass(frozen=True)
class Event:
    visit: str  # label; equal labels within one session share a visit_id
    path: str
    age: int = OLD  # minutes before now()
    event_type: int = PAGEVIEW


# --- psql-like execution of a script -------------------------------------------------------

_TOKEN = re.compile(
    r"""
      (?P<line_comment>--[^\n]*)
    | (?P<block_comment>/\*.*?\*/)
    | (?P<string>'(?:[^']|'')*')
    | (?P<ident>"(?:[^"]|"")*")
    | (?P<dollar>(?P<tag>\$[A-Za-z_]*\$).*?(?P=tag))
    | (?P<variable>:'(?P<name>\w+)')
    | (?P<end>;)
    | (?P<backslash>\\)
    | (?P<other>.)
    """,
    re.VERBOSE | re.DOTALL,
)
_TRANSACTION_WORDS = {"begin", "commit", "rollback", "start", "end", "abort"}


def _statements(script: str, variables: dict[str, str]) -> list[str]:
    """Split a script into statements, substituting `:'name'` only where psql would.

    Also enforces the interface of spec section 7: no psql commands, no transaction control.
    """
    statements: list[str] = []
    current: list[str] = []
    for match in _TOKEN.finditer(script):
        kind, value = match.lastgroup, match.group()
        if kind in ("line_comment", "block_comment"):
            current.append(" ")
        elif kind == "variable":
            name = match.group("name")
            assert name in variables, f"unknown substitution {value}"
            current.append("'" + variables[name].replace("'", "''") + "'")
        elif kind == "end":
            statements.append("".join(current).strip())
            current = []
        else:
            assert kind != "backslash", "psql commands are not allowed in the script"
            current.append(value)
    statements.append("".join(current).strip())
    statements = [s for s in statements if s]
    assert statements, "the script has no statements"
    for statement in statements:
        first_word = statement.split(None, 1)[0].lower()
        assert first_word not in _TRANSACTION_WORDS, f"transaction control: {statement!r}"
    return statements


def _load(path: Path) -> list[str]:
    assert path.is_file(), f"not written yet: {path.name}"
    return _statements(path.read_text(encoding="utf-8"), {"main_id": MAIN_ID, "bot_id": BOT_ID})


class Umami:
    """Minimal Umami database in a private schema."""

    def __init__(self, dsn: str, schema: str, conn: Any) -> None:
        self._dsn = dsn
        self._schema = schema
        self._conn = conn

    async def add_session(
        self,
        events: Sequence[Event],
        *,
        site: str = MAIN_ID,
        age: int = OLD,
        **fields: str | None,
    ) -> uuid.UUID:
        """Insert a session with the robot signature (unless overridden) and its events."""
        session_id = uuid.uuid4()
        values = {**SIGNATURE, **fields}
        await self._conn.execute(
            "INSERT INTO session (session_id, website_id, browser, os, device, screen, "
            "language, country, created_at) VALUES ($1, $2, $3, $4, 'desktop', $5, $6, 'US', "
            "now() - make_interval(mins => $7))",
            session_id,
            uuid.UUID(site),
            values["browser"],
            values["os"],
            values["screen"],
            values["language"],
            age,
        )
        visits: dict[str, uuid.UUID] = {}
        for event in events:
            await self._conn.execute(
                "INSERT INTO website_event (event_id, website_id, session_id, visit_id, "
                "created_at, url_path, event_type) VALUES ($1, $2, $3, $4, "
                "now() - make_interval(mins => $5), $6, $7)",
                uuid.uuid4(),
                uuid.UUID(site),
                session_id,
                visits.setdefault(event.visit, uuid.uuid4()),
                event.age,
                event.path,
                event.event_type,
            )
        return session_id

    async def add_event(self, session_id: uuid.UUID, path: str, *, age: int) -> None:
        """A new event of an existing session, recorded under the public website."""
        await self._conn.execute(
            "INSERT INTO website_event (event_id, website_id, session_id, visit_id, "
            "created_at, url_path, event_type) VALUES ($1, $2, $3, $4, "
            "now() - make_interval(mins => $5), $6, $7)",
            uuid.uuid4(),
            uuid.UUID(MAIN_ID),
            session_id,
            uuid.uuid4(),
            age,
            path,
            PAGEVIEW,
        )

    async def age_events(self, minutes: int) -> None:
        """Make every session and event older, as if time had passed."""
        for table in ("session", "website_event"):
            await self._conn.execute(
                f"UPDATE {table} SET created_at = created_at - make_interval(mins => $1)",
                minutes,
            )

    async def run(self, path: Path) -> dict[str, int]:
        """Execute a script like the caller does; return the `(what, n)` rows of its end."""
        statements = _load(path)
        # A new connection per run, like a new psql process.
        conn = await asyncpg.connect(self._dsn, server_settings={"search_path": self._schema})
        try:
            async with conn.transaction():
                for statement in statements[:-1]:
                    await conn.execute(statement)
                rows = await conn.fetch(statements[-1])
        finally:
            await conn.close()
        report = {row["what"]: row["n"] for row in rows}
        assert len(report) == len(rows), f"duplicate rows in the report: {rows}"
        assert {"session", "website_event"} <= report.keys(), report
        return report

    async def sites(self, session_id: uuid.UUID) -> tuple[str, set[str]]:
        """Website of the session row and the set of websites of its events."""
        site = await self._conn.fetchval(
            "SELECT website_id FROM session WHERE session_id = $1", session_id
        )
        rows = await self._conn.fetch(
            "SELECT DISTINCT website_id FROM website_event WHERE session_id = $1", session_id
        )
        return str(site), {str(row["website_id"]) for row in rows}

    async def snapshot(self) -> dict[str, list[tuple[Any, ...]]]:
        """All rows of the data tables, in a stable order."""
        result = {}
        for table, key in (("session", "session_id"), ("website_event", "event_id")):
            rows = await self._conn.fetch(f"SELECT * FROM {table} ORDER BY {key}")
            result[table] = [tuple(row.values()) for row in rows]
        return result

    async def totals(self) -> dict[str, int]:
        """Rows of each table over the main and the robot websites together."""
        return {
            table: await self._conn.fetchval(
                f"SELECT count(*) FROM {table} WHERE website_id = ANY($1::uuid[])",
                [uuid.UUID(MAIN_ID), uuid.UUID(BOT_ID)],
            )
            for table in ("session", "website_event")
        }


@pytest.fixture
async def umami(test_database_url: str) -> AsyncIterator[Umami]:
    dsn = (
        make_url(test_database_url)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
    schema = f"umami_split_{uuid.uuid4().hex[:12]}"
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f"CREATE SCHEMA {schema}")
        try:
            await conn.execute(f"SET search_path TO {schema}")
            await conn.execute(_SCHEMA_DDL)
            await conn.executemany(
                "INSERT INTO website (website_id) VALUES ($1)",
                [(uuid.UUID(site),) for site in (MAIN_ID, BOT_ID, OTHER_ID)],
            )
            yield Umami(dsn, schema, conn)
        finally:
            await conn.execute(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await conn.close()


MOVED = (BOT_ID, {BOT_ID})
KEPT = (MAIN_ID, {MAIN_ID})


async def _add_mixed_traffic(umami: Umami) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Robot-like and human sessions side by side; returns (to move, to keep)."""
    robots = [
        await umami.add_session([Event("v1", "/photos/1")]),
        await umami.add_session([Event("v1", "/photos/2")]),
        await umami.add_session(
            [Event("v1", "/photos/3", age=OLD), Event("v2", "/photos/4", age=OLD - 720)]
        ),
    ]
    humans = [
        await umami.add_session([Event("v1", "/"), Event("v1", "/map")]),
        await umami.add_session([Event("v1", "/")], os="Windows 10"),
        await umami.add_session([Event("v1", "/")], site=OTHER_ID),
    ]
    return robots, humans


# --- AC-1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "events",
    [
        [Event("v1", "/photos/1")],
        [Event("v1", "/photos/1"), Event("v1", "/photos/1", age=OLD - 1)],
        [Event("v1", "/photos/1"), Event("v2", "/photos/2", age=OLD - 720)],
        [Event("v1", "/"), Event("v2", "/")],
        [Event("v1", "/"), Event("v1", "/map", event_type=CUSTOM_EVENT)],
    ],
    ids=[
        "single_view",
        "same_page_twice_in_a_visit",
        "different_pages_in_different_visits",
        "same_page_in_two_visits",
        "custom_event_is_not_a_second_page",
    ],
)
async def test_ac1_signature_without_two_pages_in_a_visit_moves_session_and_events(
    umami: Umami, events: list[Event]
) -> None:
    """AC-1: the session and all of its events get the website_id of the second site."""
    session_id = await umami.add_session(events)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == MOVED
    assert report["session"] == 1
    assert report["website_event"] == len(events)


async def test_ac1_move_changes_only_website_id(umami: Umami) -> None:
    """AC-1: no other column of the moved rows changes."""
    await umami.add_session([Event("v1", "/photos/1")])
    before = await umami.snapshot()

    await umami.run(SPLIT_SQL)

    after = await umami.snapshot()
    expected = {
        table: [tuple(uuid.UUID(BOT_ID) if v == uuid.UUID(MAIN_ID) else v for v in r) for r in rows]
        for table, rows in before.items()
    }
    assert after == expected


async def test_ac1_mixed_traffic_is_judged_per_session(umami: Umami) -> None:
    """AC-1, AC-2: pages of other sessions do not count towards a session."""
    robots, _ = await _add_mixed_traffic(umami)

    report = await umami.run(SPLIT_SQL)

    assert [await umami.sites(s) for s in robots] == [MOVED] * len(robots)
    assert report["session"] == 3
    assert report["website_event"] == 4


# --- AC-2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "events",
    [
        [Event("v1", "/"), Event("v1", "/map")],
        [Event("v1", "/photos/1"), Event("v1", "/photos/2")],
        [
            Event("v1", "/", age=OLD + 600),
            Event("v2", "/"),
            Event("v2", "/map"),
            Event("v3", "/", age=OLD - 600),
        ],
        [Event("v1", "/"), Event("v1", "/"), Event("v1", "/map")],
    ],
    ids=[
        "two_pages",
        "two_photo_pages",
        "one_of_several_visits_has_two_pages",
        "reload_then_second_page",
    ],
)
async def test_ac2_two_different_pages_in_a_visit_stays_in_main_site(
    umami: Umami, events: list[Event]
) -> None:
    """AC-2: the whole session, all visits included, stays in the main site."""
    session_id = await umami.add_session(events)
    before = await umami.snapshot()

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == KEPT
    assert await umami.snapshot() == before
    assert report["session"] == 0
    assert report["website_event"] == 0


# --- AC-3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("browser", "firefox"),
        ("browser", "edge-chromium"),
        ("browser", None),
        ("os", "Windows 10"),
        ("os", "Android OS"),
        ("os", None),
        ("screen", "1920x1200"),
        ("screen", None),
        ("language", "en-GB"),
        ("language", "ru-RU"),
        ("language", None),
    ],
    ids=lambda v: "null" if v is None else str(v),
)
async def test_ac3_signature_field_differs_or_is_null_session_unchanged(
    umami: Umami, field: str, value: str | None
) -> None:
    """AC-3: any differing or NULL signature field keeps the session where it is."""
    other = await umami.add_session([Event("v1", "/photos/1")], **{field: value})
    control = await umami.add_session([Event("v1", "/photos/1")])

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(other) == KEPT
    assert await umami.sites(control) == MOVED
    assert report["session"] == 1
    assert report["website_event"] == 1


async def test_ac3_session_of_third_website_is_unchanged(umami: Umami) -> None:
    """AC-3 boundary: a robot-like session of an unrelated website is not touched."""
    third = await umami.add_session([Event("v1", "/photos/1")], site=OTHER_ID)
    before = await umami.snapshot()

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(third) == (OTHER_ID, {OTHER_ID})
    assert await umami.snapshot() == before
    assert report["session"] == 0
    assert report["website_event"] == 0


# --- AC-4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("events", "session_age"),
    [
        ([Event("v1", "/photos/1", age=1)], 1),
        ([Event("v1", "/photos/1", age=50)], 50),
        ([Event("v1", "/photos/1", age=50)], OLD),
        ([Event("v1", "/photos/1", age=OLD), Event("v2", "/photos/1", age=50)], OLD),
    ],
    ids=["just_now", "50_minutes", "old_session_fresh_view", "old_and_fresh_views"],
)
async def test_ac4_view_younger_than_an_hour_is_not_moved_in_this_run(
    umami: Umami, events: list[Event], session_age: int
) -> None:
    """AC-4: one fresh view postpones the whole session, old events included."""
    session_id = await umami.add_session(events, age=session_age)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == KEPT
    assert report["session"] == 0
    assert report["website_event"] == 0


async def test_ac4_view_older_than_an_hour_is_moved(umami: Umami) -> None:
    """AC-4 boundary: 70 minutes old is past the limit."""
    session_id = await umami.add_session([Event("v1", "/photos/1", age=70)], age=70)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == MOVED
    assert report["session"] == 1


async def test_ac4_postponed_session_is_moved_by_a_later_run(umami: Umami) -> None:
    """AC-4: the postponement lasts only until the views are old enough."""
    session_id = await umami.add_session([Event("v1", "/photos/1", age=50)], age=50)
    await umami.run(SPLIT_SQL)
    await umami.age_events(20)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == MOVED
    assert report["session"] == 1
    assert report["website_event"] == 1


async def test_ac4_new_event_of_moved_session_older_than_an_hour_is_moved_by_next_run(
    umami: Umami,
) -> None:
    """A session moved earlier sends an event (recorded under the public site): moved too."""
    session_id = await umami.add_session([Event("v1", "/photos/1")])
    await umami.run(SPLIT_SQL)
    await umami.add_event(session_id, "/photos/2", age=70)
    assert await umami.sites(session_id) == (BOT_ID, {MAIN_ID, BOT_ID})

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == MOVED
    assert report["session"] == 0  # the session row is already there
    assert report["website_event"] == 1


async def test_ac4_new_event_of_moved_session_younger_than_an_hour_waits(umami: Umami) -> None:
    """AC-4 for a moved session: a fresh event stays in the public site until it is old enough."""
    session_id = await umami.add_session([Event("v1", "/photos/1")])
    await umami.run(SPLIT_SQL)
    await umami.add_event(session_id, "/photos/2", age=50)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == (BOT_ID, {MAIN_ID, BOT_ID})
    assert report["website_event"] == 0

    await umami.age_events(20)
    later = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == MOVED
    assert later["website_event"] == 1


@pytest.mark.parametrize(
    ("session_age", "expected", "moved"),
    [(1, KEPT[0], 0), (50, KEPT[0], 0), (70, BOT_ID, 1)],
    ids=["just_created", "50_minutes", "70_minutes"],
)
async def test_ac4_session_without_events_is_moved_only_when_older_than_an_hour(
    umami: Umami, session_age: int, expected: str, moved: int
) -> None:
    """AC-4: the events of a new session may not be recorded yet, so a young one waits."""
    session_id = await umami.add_session([], age=session_age)

    report = await umami.run(SPLIT_SQL)

    assert await umami.sites(session_id) == (expected, set())
    assert report["session"] == moved
    assert report["website_event"] == 0


# --- AC-5 ----------------------------------------------------------------------------------


async def test_ac5_second_run_moves_nothing_and_keeps_totals(umami: Umami) -> None:
    """AC-5: a repeated run reports zero; the sum over both sites is unchanged."""
    await _add_mixed_traffic(umami)
    totals = await umami.totals()
    assert totals == {"session": 5, "website_event": 7}

    first = await umami.run(SPLIT_SQL)
    after_first = await umami.snapshot()
    assert await umami.totals() == totals
    second = await umami.run(SPLIT_SQL)

    assert first["session"] == 3
    assert [n for n in second.values() if n != 0] == []
    assert await umami.snapshot() == after_first
    assert await umami.totals() == totals


# --- AC-6 ----------------------------------------------------------------------------------


async def test_ac6_undo_returns_every_row_to_the_main_site(umami: Umami) -> None:
    """AC-6: after the reverse move the data equals the original, third site included."""
    robots, _ = await _add_mixed_traffic(umami)
    original = await umami.snapshot()
    totals = await umami.totals()
    moved = await umami.run(SPLIT_SQL)
    assert moved["session"] == len(robots)

    report = await umami.run(UNDO_SQL)

    assert await umami.snapshot() == original
    assert await umami.totals() == totals
    assert [await umami.sites(s) for s in robots] == [KEPT] * len(robots)
    assert report["session"] == moved["session"]
    assert report["website_event"] == moved["website_event"]


async def test_ac6_linked_data_rows_move_and_return_with_their_session(umami: Umami) -> None:
    """AC-1/AC-6: event_data and session_data follow the robot's session; a human's rows stay."""
    robot = await umami.add_session([Event("v1", "/photos/1")])
    human = await umami.add_session([Event("v1", "/"), Event("v1", "/search")])
    await umami._conn.execute(
        "INSERT INTO event_data SELECT gen_random_uuid(), website_id, event_id FROM website_event"
    )
    await umami._conn.execute(
        "INSERT INTO session_data SELECT gen_random_uuid(), website_id, session_id FROM session"
    )

    async def linked(session_id: uuid.UUID) -> set[str]:
        rows = await umami._conn.fetch(
            "SELECT d.website_id FROM session_data d WHERE d.session_id = $1 "
            "UNION ALL SELECT d.website_id FROM event_data d "
            "JOIN website_event e ON e.event_id = d.website_event_id WHERE e.session_id = $1",
            session_id,
        )
        assert len(rows) >= 2
        return {str(r["website_id"]) for r in rows}

    await umami.run(SPLIT_SQL)
    assert await linked(robot) == {BOT_ID}
    assert await linked(human) == {MAIN_ID}

    await umami.run(UNDO_SQL)
    assert await linked(robot) == {MAIN_ID}
    assert await linked(human) == {MAIN_ID}


async def test_ac6_second_undo_moves_nothing(umami: Umami) -> None:
    """AC-6: the reverse move is safe to repeat."""
    await _add_mixed_traffic(umami)
    original = await umami.snapshot()
    await umami.run(SPLIT_SQL)
    await umami.run(UNDO_SQL)

    report = await umami.run(UNDO_SQL)

    assert [n for n in report.values() if n != 0] == []
    assert await umami.snapshot() == original
