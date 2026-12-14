"""Admin `GET /api/v2/admin/key-mail` after the protection of the sign-up (AC-15).

Besides the queue counters it tells the daily budget (`requests_today`, `global_limit`,
`delete_reserve`), the difficulty of the proof-of-work and the refusals since 00:00 UTC
(`rejected_today`: `ip`, `network`, `challenge`, `honeypot`; in memory) - never an address.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests._keysignup import KEY_MAIL, make_signup_app, set_clock

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
FIELDS = [
    "pending",
    "sent_24h",
    "failed_24h",
    "global_limit",
    "delete_reserve",
    "requests_today",
    "pow_difficulty",
    "rejected_today",
    "last_success_at",
    "last_error_at",
]
BAD_POW = {"challenge": "not-a-task", "nonce": "12345678901234567890"}


async def admin_view(se: Any) -> dict[str, Any]:
    response = await se.env.admin().get(KEY_MAIL)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body: dict[str, Any] = response.json()
    return body


async def test_ac15_a_fresh_server_shows_the_budget_and_zero_refusals(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=6)

    body = await admin_view(se)

    assert sorted(body) == sorted(FIELDS)
    assert body["global_limit"] == 50
    assert body["delete_reserve"] == 5
    assert body["pow_difficulty"] == 6
    assert body["requests_today"] == 0
    assert body["rejected_today"] == {"ip": 0, "network": 0, "challenge": 0, "honeypot": 0}


async def test_ac15_the_refusals_of_the_day_are_counted_by_reason(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_per_ip_per_day=1, key_signup_per_network_per_day=2
    )
    assert (await se.request_key("a@example.org", "198.51.100.1")).status_code == 202
    assert (await se.request_key("b@example.org", "198.51.100.1")).status_code == 429  # ip
    assert (await se.request_key("c@example.org", "198.51.100.2")).status_code == 202
    assert (await se.request_key("d@example.org", "198.51.100.3")).status_code == 429  # network
    for _ in range(2):  # challenge
        refused = await se.request_key("e@example.org", "203.0.113.4", pow_=BAD_POW)
        assert refused.status_code == 400
    assert (await se.request_key("f@example.org", "203.0.113.5", website="x")).status_code == 202

    body = await admin_view(se)

    assert body["rejected_today"] == {"ip": 1, "network": 1, "challenge": 2, "honeypot": 1}
    assert body["requests_today"] == 2  # the traps and the refused ones are not in the budget


async def test_ac15_requests_today_counts_every_row_of_the_day_in_the_budget(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_email_per_day=1)
    await se.request_key("a@example.org")
    await se.request_key("a@example.org")  # over the address limit: a `skipped` row, still counted
    await se.request_deletion("nobody@example.org")  # an unknown address: a `skipped` row

    assert (await admin_view(se))["requests_today"] == 3


async def test_ac15_the_answer_has_no_address_network_or_task(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=1)
    task = await se.challenge()
    await se.request_key("secret.person@example.org", "198.51.100.77")
    await se.request_key("secret.person@example.org", "198.51.100.77")  # refused by the address

    text = (await se.env.admin().get(KEY_MAIL)).text

    for needle in ("@", "example.org", "198.51.100", task["challenge"]):
        assert needle not in text, needle


async def test_ac15_without_the_admin_token_is_401(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.client().get(KEY_MAIL)

    assert response.status_code == 401


async def test_ac15_the_refusal_counters_start_again_with_the_next_utc_day(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app)
    stats = getattr(se.env.app.state, "signup_stats", None)
    assert stats is not None
    assert (await se.request_key("x@example.org", website="x")).status_code == 202
    assert (await admin_view(se))["rejected_today"]["honeypot"] == 1

    tomorrow = datetime.now(UTC).replace(hour=1, minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    set_clock(stats, tomorrow)

    assert (await admin_view(se))["rejected_today"]["honeypot"] == 0


async def test_ac15_key_mail_is_404_when_keys_are_on_but_sign_up_is_off(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_enabled=False, smtp_host=None)

    response = await se.env.admin().get(KEY_MAIL)

    assert response.status_code == 404, response.text
