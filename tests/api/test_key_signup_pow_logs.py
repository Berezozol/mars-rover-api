"""No client address, network, task, solution or e-mail in the logs of the protection (AC-16).

The whole flow of a bad task, an address limit, a network limit, a trap and the alerts of the
daily limit runs through the real app with every log record collected. Refusals are logged as
a line with the reason (`ip`, `network`, `challenge`) and without the address.
"""

import logging
import re
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from tests._keysignup import Collector, assert_none_logged, make_signup_app
from tests.helpers.pow import non_solution

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
TOKEN = "555000:AAKeySignup-Secret-Token"
CHAT_ID = "4242"
TELEGRAM = "https://telegram.example.test"
EMAIL = "leaky.person@example.org"
LOCAL = "leaky.person"
OTHER = "other.person@example.net"
IP_BAD_POW = "203.0.113.77"
IP_USER = "198.51.100.1"
IP_NEIGHBOUR = "198.51.100.2"
IP_THIRD = "198.51.100.3"
IP_TRAP = "192.0.2.55"
SOLVED_NONCE_LIKE = "98765432109876543210"


@pytest.fixture
def logs() -> Iterator[Collector]:
    collector = Collector()
    root = logging.getLogger()
    saved_level = root.level
    root.setLevel(logging.DEBUG)
    try:
        yield collector
    finally:
        root.removeHandler(collector)
        root.setLevel(saved_level)


def attached(collector: Collector) -> None:
    """The app's `configure_logging` drops existing handlers: attach after it is built."""
    root = logging.getLogger()
    if collector not in root.handlers:
        root.addHandler(collector)
    root.setLevel(logging.DEBUG)


async def test_ac16_the_flow_of_refusals_and_alerts_leaves_no_secret_in_the_logs(
    make_keys_app: MakeApp, logs: Collector, upstream_router: respx.MockRouter
) -> None:
    upstream_router.post(url__regex=rf"{re.escape(TELEGRAM)}/bot.*/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    se = await make_signup_app(
        make_keys_app,
        key_signup_per_ip_per_day=2,
        key_signup_per_ip_per_hour=2,
        key_signup_per_network_per_day=3,
        key_signup_global_per_day=4,
        telegram_bot_token=SecretStr(TOKEN),
        telegram_chat_id=CHAT_ID,
        telegram_api_base=TELEGRAM,
    )
    attached(logs)
    bad = await se.challenge()
    spent = [bad["challenge"]]

    # AC-3: a task that does not fit
    # Guaranteed wrong for this task (a fixed nonce passes once in 2**difficulty runs).
    wrong_nonce = non_solution(bad["challenge"], bad["difficulty"], start=int(SOLVED_NONCE_LIKE))
    assert wrong_nonce.startswith(SOLVED_NONCE_LIKE[:15])  # still recognisable in the logs
    bad_pow = {"challenge": bad["challenge"], "nonce": wrong_nonce}
    assert (await se.request_key(EMAIL, IP_BAD_POW, pow_=bad_pow)).status_code == 400
    # a good request, then the address limit (AC-6)
    assert (await se.request_key(EMAIL, IP_USER)).status_code == 202
    assert (await se.request_key(EMAIL, IP_USER)).status_code == 202
    assert (await se.request_key(EMAIL, IP_USER)).status_code == 429
    # the network limit (AC-7)
    assert (await se.request_key(OTHER, IP_NEIGHBOUR)).status_code == 202
    assert (await se.request_key(OTHER, IP_THIRD)).status_code == 429
    # a trap (AC-10)
    assert (await se.request_key(EMAIL, IP_TRAP, website="http://spam.example")).status_code == 202
    # AC-12: the second accepted request of the day sent a Telegram alert on the way
    assert logs.records, "nothing was logged at all: the collector is not attached"

    assert_none_logged(
        logs,
        EMAIL,
        LOCAL,
        OTHER,
        IP_BAD_POW,
        IP_USER,
        IP_NEIGHBOUR,
        IP_THIRD,
        IP_TRAP,
        "198.51.100",
        SOLVED_NONCE_LIKE,
        wrong_nonce,
        TOKEN,
        *spent,
    )
    everything = logs.everything()
    for reason in ("ip", "network", "challenge"):
        assert re.search(rf"reason={reason}\b", everything), f"no refusal line for {reason}"


async def test_ac16_a_refusal_line_has_the_reason_and_nothing_else_about_the_client(
    make_keys_app: MakeApp, logs: Collector
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=1)
    attached(logs)
    await se.request_key(EMAIL, IP_USER)

    await se.request_key(EMAIL, IP_USER)

    lines = [r.getMessage() for r in logs.records if "reason=" in r.getMessage()]
    assert lines, "a refusal must be logged"
    assert any("reason=ip" in line for line in lines)
    for line in lines:
        assert IP_USER not in line and EMAIL not in line
