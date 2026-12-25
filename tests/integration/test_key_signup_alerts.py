"""Telegram alerts of the daily limit of mail requests (stage 20B protection, AC-12 ... AC-27).

The alert goes out when a request brings the count of the UTC day to `ceil(limit * percent /
100)`, to `limit - reserve` (the close of key requests, AC-27) and to the limit itself: once
per threshold and day (thresholds that coincide give one message), in a background task, so
the answer never waits for Telegram. What was not delivered is repeated by
`AlertMonitor.check()`. The state lives in memory: a restart does not repeat a threshold that
was already crossed. Telegram is a respx route; the freshness alerts of the monitor share it,
so the sign-up ones are picked by their text ("Key sign-up").
"""

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.services.scheduler import AlertScheduler
from tests._keysignup import fresh_ip, insert_request, make_signup_app

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
TOKEN = "555000:AAKeySignup-Secret-Token"
CHAT_ID = "4242"
API_BASE = "https://telegram.example.test"
PREFIX = "[mars-rover-api]"
MARKER = "Key sign-up"
IPV4_RE = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}")


@pytest.fixture(autouse=True)
def no_periodic_alert_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the tests call `AlertMonitor.check()`: the application's scheduler runs the first
    one at start-up, and it may arrive after a failed send and repeat it at any moment."""
    monkeypatch.setattr(AlertScheduler, "start", lambda self: None)


@dataclass
class Telegram:
    """What the fake Telegram saw; `fail` makes the next sign-up messages answer 500."""

    texts: list[str] = field(default_factory=list)
    fail: int = 0
    raise_error: bool = False

    @property
    def signup(self) -> list[str]:
        return [t for t in self.texts if MARKER in t]


def mock_telegram(router: respx.MockRouter) -> Telegram:
    state = Telegram()

    def respond(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["text"]
        state.texts.append(text)
        if MARKER in text and state.raise_error:
            raise httpx.ConnectError("telegram is down")
        if MARKER in text and state.fail > 0:
            state.fail -= 1
            return httpx.Response(500, json={"ok": False})
        return httpx.Response(200, json={"ok": True})

    router.post(url=f"{API_BASE}/bot{TOKEN}/sendMessage").mock(side_effect=respond)
    return state


def telegram_settings() -> dict[str, Any]:
    return {
        "telegram_bot_token": SecretStr(TOKEN),
        "telegram_chat_id": CHAT_ID,
        "telegram_api_base": API_BASE,
    }


async def settle(state: Telegram, expected: int) -> None:
    """Let the background sends finish: wait for `expected` sign-up messages, then some more
    turns of the loop to catch an unexpected extra one. Nothing sleeps for real."""
    for _ in range(3000):
        if len(state.signup) >= expected:
            break
        await asyncio.sleep(0)
    for _ in range(200):
        await asyncio.sleep(0)


def day_start() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def assert_clean_text(text: str) -> None:
    assert text.startswith(PREFIX), text
    assert TOKEN not in text
    assert "@" not in text, "an e-mail address in the alert"
    assert not IPV4_RE.search(text), "an IP address in the alert"
    assert "/24" not in text and "/40" not in text and "/48" not in text
    assert "v1." not in text, "a proof-of-work task in the alert"


async def small_app(make_keys_app: MakeApp, **extra: Any) -> Any:
    return await make_signup_app(
        make_keys_app,
        key_signup_global_per_day=4,
        key_signup_delete_reserve=0,
        **telegram_settings(),
        **extra,
    )


# --- AC-12: one message per threshold and day ---


async def test_ac12_one_message_at_half_one_at_the_limit_and_none_in_between(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app)
    bad = {"challenge": "not-a-task", "nonce": "1"}
    assert (await se.request_key("bad@example.org", pow_=bad)).status_code == 400

    assert (await se.request_key("u1@example.org")).status_code == 202
    await settle(state, 0)
    assert state.signup == []

    assert (await se.request_key("u2@example.org")).status_code == 202
    await settle(state, 1)
    assert len(state.signup) == 1
    half = state.signup[0]
    assert "2 of 4" in half
    assert re.search(r"challenge\D{0,3}1\b", half), half  # the counters of the refusals
    assert_clean_text(half)

    assert (await se.request_key("u3@example.org")).status_code == 202
    await settle(state, 1)
    assert len(state.signup) == 1

    assert (await se.request_key("u4@example.org")).status_code == 202
    await settle(state, 2)
    assert len(state.signup) == 2
    assert "limit reached" in state.signup[1]
    assert "4 of 4" in state.signup[1]
    assert_clean_text(state.signup[1])

    refused = await se.request_key("u5@example.org")  # the budget is spent: 503, no alert
    await settle(state, 2)
    assert refused.status_code == 503
    assert len(state.signup) == 2


async def test_ac12_a_refusal_at_the_limit_sends_no_alert_for_either_kind_of_request(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app)
    for i in range(3):
        assert (await se.request_key(f"u{i}@example.org")).status_code == 202
    await settle(state, 1)
    assert [("2 of 4" in t) for t in state.signup] == [True]

    assert (await se.request_deletion("gone@example.org")).status_code == 202  # fills the day
    await settle(state, 2)
    assert "limit reached" in state.signup[1] and "4 of 4" in state.signup[1]

    refused = await se.request_key("late@example.org")
    refused_again = await se.request_deletion("later@example.org")
    await settle(state, 2)

    assert refused.status_code == 503 and refused_again.status_code == 503
    assert len(state.signup) == 2, "a refused request must not send an alert"


async def test_ac12_the_next_utc_day_has_its_own_alerts(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app)
    for i in range(2):
        await se.request_key(f"d1-{i}@example.org")
    await settle(state, 1)
    assert len(state.signup) == 1

    se.freeze_signup_clock(day_start() + timedelta(days=1, hours=1))
    assert (await se.request_key("d2-0@example.org")).status_code == 202
    await settle(state, 1)
    assert len(state.signup) == 1
    assert (await se.request_key("d2-1@example.org")).status_code == 202
    await settle(state, 2)

    assert len(state.signup) == 2
    assert "2 of 4" in state.signup[1]


async def test_ac12_requests_at_once_on_a_threshold_send_one_alert_per_threshold(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app)

    answers = await asyncio.gather(
        *(se.request_key(f"c{i}@example.org", fresh_ip()) for i in range(3)),
        se.request_deletion("c-del@example.org", fresh_ip()),
    )
    await settle(state, 2)

    assert [r.status_code for r in answers] == [202] * 4
    assert len(state.signup) == 2, state.signup
    assert sum("2 of 4" in t for t in state.signup) == 1
    assert sum("limit reached" in t for t in state.signup) == 1


async def test_ac12_the_percent_is_the_setting(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app, key_signup_alert_percent=25)

    await se.request_key("a@example.org")
    await settle(state, 1)

    assert len(state.signup) == 1
    assert "1 of 4" in state.signup[0]


# --- AC-13: a failing Telegram ---


async def test_ac13_a_failed_alert_is_still_a_202_and_the_monitor_repeats_it_once(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    state.fail = 1
    se = await small_app(make_keys_app)

    assert (await se.request_key("a@example.org")).status_code == 202
    assert (await se.request_key("b@example.org")).status_code == 202  # the 500 comes here
    await se.env.app.state.signup_alerts.drain()  # the failure is recorded before the check
    assert len(state.signup) == 1, "the first try"

    await se.env.app.state.alert_monitor.check(datetime.now(UTC))
    await settle(state, 2)
    assert len(state.signup) == 2, "the monitor repeats what was not delivered"
    assert state.signup[1] == state.signup[0]

    await se.env.app.state.alert_monitor.check(datetime.now(UTC))
    await settle(state, 3)
    assert len(state.signup) == 2, "a delivered alert is not repeated"


async def test_ac13_telegram_that_is_down_does_not_break_requests_or_the_monitor(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    state.raise_error = True
    se = await small_app(make_keys_app)

    codes = [(await se.request_key(f"u{i}@example.org")).status_code for i in range(3)]
    await settle(state, 1)
    await se.env.app.state.alert_monitor.check(datetime.now(UTC))

    assert codes == [202, 202, 202]


async def test_ac13_without_telegram_settings_requests_work_and_nothing_is_sent(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await make_signup_app(
        make_keys_app, key_signup_global_per_day=4, key_signup_delete_reserve=1
    )

    codes = [(await se.request_key(f"u{i}@example.org")).status_code for i in range(4)]
    await settle(state, 0)

    assert codes == [202, 202, 202, 503]
    assert state.texts == []
    assert se.env.app.state.alert_monitor is None


# --- AC-14: a restart does not repeat what was already crossed ---


async def test_ac14_a_restart_with_a_crossed_threshold_does_not_repeat_it(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    # Thresholds of 5 at 50 percent: 3 and 5 (rounded up).
    se = await make_signup_app(
        make_keys_app,
        key_signup_global_per_day=5,
        key_signup_delete_reserve=0,  # a reserve would add the close threshold (AC-27)
        **telegram_settings(),
    )
    for i in range(3):  # what the previous run of the process left behind in the database
        await insert_request(
            se.factory, f"old{i}@example.org", status="skipped", created_at=day_start()
        )

    await se.env.app.state.alert_monitor.check(datetime.now(UTC))
    await settle(state, 0)
    assert state.signup == []

    assert (await se.request_key("n1@example.org")).status_code == 202  # the 4th of the day
    await settle(state, 0)
    assert state.signup == [], "4 of 5 is not a threshold (3 and 5 are); 3 was crossed before"


async def test_ac14_the_limit_alert_follows_the_fourth_request_of_a_restarted_process(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await small_app(make_keys_app)
    for i in range(3):
        await insert_request(
            se.factory, f"old{i}@example.org", status="skipped", created_at=day_start()
        )

    await se.env.app.state.alert_monitor.check(datetime.now(UTC))
    await settle(state, 0)
    assert state.signup == []

    assert (await se.request_key("n1@example.org")).status_code == 202  # the 4th of the day
    await settle(state, 1)

    assert len(state.signup) == 1
    assert "limit reached" in state.signup[0]


# --- AC-27: the alert at the close of key requests (limit - reserve) ---


async def app_10_2(make_keys_app: MakeApp, reserve: int = 2) -> Any:
    return await make_signup_app(
        make_keys_app,
        key_signup_global_per_day=10,
        key_signup_delete_reserve=reserve,
        **telegram_settings(),
    )


async def test_ac27_the_close_of_key_requests_is_announced_once_and_the_limit_once(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await app_10_2(make_keys_app)
    for i in range(7):
        assert (await se.request_key(f"u{i}@example.org")).status_code == 202
    await settle(state, 1)
    assert len(state.signup) == 1 and "5 of 10" in state.signup[0]  # the half

    assert (await se.request_key("u7@example.org")).status_code == 202  # the 8th of the day
    await settle(state, 2)
    assert len(state.signup) == 2
    closed = state.signup[1]
    assert "key requests closed" in closed and "8 of 10" in closed
    assert_clean_text(closed)

    refused = await se.request_key("u8@example.org")  # the 9th key request
    await settle(state, 2)
    assert refused.status_code == 503
    assert len(state.signup) == 2, "a refused request sends nothing"

    assert (await se.request_deletion("d9@example.org")).status_code == 202
    await settle(state, 2)
    assert len(state.signup) == 2
    assert (await se.request_deletion("d10@example.org")).status_code == 202
    await settle(state, 3)
    assert len(state.signup) == 3
    assert "limit reached" in state.signup[2] and "10 of 10" in state.signup[2]
    assert sum("key requests closed" in t for t in state.signup) == 1


async def test_ac27_without_a_reserve_the_close_and_the_limit_are_one_message(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await make_signup_app(
        make_keys_app,
        key_signup_global_per_day=4,
        key_signup_delete_reserve=0,
        **telegram_settings(),
    )
    for i in range(4):
        assert (await se.request_key(f"u{i}@example.org")).status_code == 202
    await settle(state, 2)

    assert len(state.signup) == 2  # the half (2 of 4) and the limit
    assert "limit reached" in state.signup[1]
    assert not any("key requests closed" in t for t in state.signup)


async def test_ac27_a_restart_does_not_repeat_the_close(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    state = mock_telegram(upstream_router)
    se = await app_10_2(make_keys_app)
    for i in range(8):  # what the previous run left in the database: the close was crossed
        await insert_request(
            se.factory, f"old{i}@example.org", status="skipped", created_at=day_start()
        )

    await se.env.app.state.alert_monitor.check(datetime.now(UTC))
    assert (await se.request_key("late@example.org")).status_code == 503
    assert (await se.request_deletion("d9@example.org")).status_code == 202
    await settle(state, 0)
    assert state.signup == []

    assert (await se.request_deletion("d10@example.org")).status_code == 202
    await settle(state, 1)
    assert len(state.signup) == 1 and "limit reached" in state.signup[0]


async def test_ac27_a_close_that_coincides_with_the_half_is_one_message(
    make_keys_app: MakeApp, upstream_router: respx.MockRouter
) -> None:
    """Limit 10, 80 percent (threshold 8) and reserve 2 (close at 8): one message at the 8th."""
    state = mock_telegram(upstream_router)
    se = await make_signup_app(
        make_keys_app,
        key_signup_global_per_day=10,
        key_signup_delete_reserve=2,
        key_signup_alert_percent=80,
        **telegram_settings(),
    )
    for i in range(7):
        assert (await se.request_key(f"u{i}@example.org")).status_code == 202
    await settle(state, 0)
    assert state.signup == []

    assert (await se.request_key("u7@example.org")).status_code == 202
    await settle(state, 1)

    assert len(state.signup) == 1
    assert "key requests closed" in state.signup[0] and "8 of 10" in state.signup[0]
