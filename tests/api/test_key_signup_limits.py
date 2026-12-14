"""Limits of mail requests: address, network, trap, reserve (stage 20B protection, AC-6 ... AC-11).

Mail requests (`/keys/requests` and `/account/deletion-requests` together) are limited per
address (3 an hour and 5 in 24 hours; IPv6 counted per /48) and per network (10 in 24 hours;
IPv4 /24, IPv6 /40), in memory, on the fake clock of the test app. A refused request counts
nowhere. A request with the trap field filled is answered like a normal one, writes no row and
does not count in the daily limit of the server, but counts for its address and network.
The last `KEY_SIGNUP_DELETE_RESERVE` places of the daily limit belong to deletion requests.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests._apikeys import account_with_key, create_account
from tests._keysignup import (
    ACCEPTED,
    DELETION_REQUESTS,
    REQUESTS,
    assert_error,
    count,
    fresh_ip,
    make_signup_app,
    retry_after_seconds,
)

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
DAY = 86400
KNOWN = "known@example.org"
BLOCKED = "blocked@example.org"
PATHS = [pytest.param(REQUESTS, id="key"), pytest.param(DELETION_REQUESTS, id="deletion")]


def mail(n: int) -> str:
    return f"person{n}@example.org"


# --- AC-6: the daily limit of an address ---


async def test_ac6_the_request_over_the_daily_limit_of_an_address_is_429(
    make_keys_app: MakeApp,
) -> None:
    """Five requests in 24 hours are fine, the sixth is not (the hourly limit is raised)."""
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_hour=10)
    ip = "198.51.100.20"
    for i in range(5):
        assert (await se.request_key(mail(i), ip)).status_code == 202
        se.env.clock.advance(100)

    sixth = await se.request_key(mail(5), ip)

    assert_error(sixth, 429, "rate_limited")
    # The first request leaves the window 24 hours after it was made; 500 seconds have passed.
    assert abs(retry_after_seconds(sixth) - (DAY - 500)) <= 240
    assert await count(se.factory, "api_key_requests") == 5


async def test_ac6_the_default_limits_are_3_an_hour_and_5_a_day(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)
    ip = "198.51.100.21"

    first_hour = [(await se.request_key(mail(i), ip)).status_code for i in range(4)]
    se.env.clock.advance(3601)
    second_hour = [(await se.request_key(mail(10 + i), ip)).status_code for i in range(3)]

    assert first_hour == [202, 202, 202, 429]  # was 5 an hour before the protection
    assert second_hour == [202, 202, 429]  # 3 + 2 = 5 in the day


async def test_ac6_the_hourly_refusal_waits_at_most_an_hour(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)
    ip = "198.51.100.22"
    for i in range(3):
        await se.request_key(mail(i), ip)

    refused = await se.request_key(mail(9), ip)

    assert_error(refused, 429, "rate_limited")
    assert 1 <= retry_after_seconds(refused) <= 3600


async def test_ac6_the_address_is_free_again_after_24_hours(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_hour=10)
    ip = "198.51.100.23"
    for i in range(5):
        await se.request_key(mail(i), ip)
    assert (await se.request_key(mail(5), ip)).status_code == 429

    se.env.clock.advance(DAY + 1)

    assert (await se.request_key(mail(5), ip)).status_code == 202


async def test_ac6_another_address_of_another_network_is_not_affected(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=1)
    await se.request_key(mail(0), "198.51.100.24")

    assert (await se.request_key(mail(1), "203.0.113.24")).status_code == 202


async def test_ac6_ipv6_addresses_of_one_48_network_share_the_daily_limit(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_hour=10)
    for i in range(5):  # five different /64 networks of one /48
        assert (await se.request_key(mail(i), f"2001:db8:1:{i}::1")).status_code == 202

    same_48 = await se.request_key(mail(5), "2001:db8:1:ffff::9")
    other_48 = await se.request_key(mail(6), "2001:db8:2::1")

    assert_error(same_48, 429, "rate_limited")
    assert other_48.status_code == 202


async def test_ac6_an_ipv4_mapped_ipv6_address_is_the_same_client_as_the_ipv4_one(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_hour=10)
    for i, ip in enumerate(["198.51.100.30"] * 3 + ["::ffff:198.51.100.30"] * 2):
        assert (await se.request_key(mail(i), ip)).status_code == 202

    mapped = await se.request_key(mail(5), "::ffff:198.51.100.30")
    plain = await se.request_key(mail(6), "198.51.100.30")

    assert_error(mapped, 429, "rate_limited")
    assert_error(plain, 429, "rate_limited")


# --- AC-7: the daily limit of a network ---


async def test_ac7_the_eleventh_request_of_one_ipv4_24_network_is_429(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app)
    for i in range(10):  # ten different addresses of 198.51.100.0/24
        assert (await se.request_key(mail(i), f"198.51.100.{i + 1}")).status_code == 202

    eleventh = await se.request_key(mail(10), "198.51.100.200")
    neighbour_network = await se.request_key(mail(11), "198.51.101.1")

    assert_error(eleventh, 429, "rate_limited")
    assert neighbour_network.status_code == 202
    assert await count(se.factory, "api_key_requests") == 11


@pytest.mark.parametrize(
    ("last", "refused"),
    [
        pytest.param("198.51.100.0", True, id="first-address-of-the-24"),
        pytest.param("198.51.100.255", True, id="last-address-of-the-24"),
        pytest.param("198.51.99.255", False, id="address-before-the-24"),
        pytest.param("198.51.101.0", False, id="address-after-the-24"),
    ],
)
async def test_ac7_the_edges_of_the_24_network(
    make_keys_app: MakeApp, last: str, refused: bool
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=2)
    await se.request_key(mail(0), "198.51.100.10")
    await se.request_key(mail(1), "198.51.100.11")

    response = await se.request_key(mail(2), last)

    assert (response.status_code == 429) is refused, response.text


async def test_ac7_the_network_limit_is_the_setting(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=2)
    codes = [(await se.request_key(mail(i), f"198.51.100.{i + 1}")).status_code for i in range(3)]

    assert codes == [202, 202, 429]


async def test_ac7_ipv6_addresses_of_one_40_network_share_one_counter(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=3)
    for i in range(1, 4):  # different /48 networks, one /40 (2001:db8:00xx::/40)
        assert (await se.request_key(mail(i), f"2001:db8:{i}::1")).status_code == 202

    same_40 = await se.request_key(mail(4), "2001:db8:ff::1")
    other_40 = await se.request_key(mail(5), "2001:db8:100::1")

    assert_error(same_40, 429, "rate_limited")
    assert other_40.status_code == 202


async def test_ac7_an_ipv4_mapped_address_counts_in_the_ipv4_network(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=2)
    await se.request_key(mail(0), "198.51.100.10")
    await se.request_key(mail(1), "::ffff:198.51.100.11")

    response = await se.request_key(mail(2), "198.51.100.12")

    assert_error(response, 429, "rate_limited")


async def test_ac7_the_network_is_free_again_after_24_hours(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=1)
    await se.request_key(mail(0), "198.51.100.10")
    assert (await se.request_key(mail(1), "198.51.100.11")).status_code == 429

    se.env.clock.advance(DAY + 1)

    assert (await se.request_key(mail(1), "198.51.100.11")).status_code == 202


# --- AC-8: a refused request counts nowhere; key and deletion requests share the counters ---


async def test_ac8_refusals_of_an_address_do_not_extend_its_window(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=2)
    ip = "198.51.100.40"
    await se.request_key(mail(0), ip)
    await se.request_key(mail(1), ip)
    se.env.clock.advance(1000)
    for i in range(4):  # refused later than the accepted ones
        assert (await se.request_key(mail(10 + i), ip)).status_code == 429
    assert await count(se.factory, "api_key_requests") == 2

    se.env.clock.advance(DAY - 999)  # the accepted ones are out of the window, the refused are not

    assert (await se.request_key(mail(20), ip)).status_code == 202


async def test_ac8_an_address_refused_by_the_network_keeps_its_own_budget(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_per_network_per_day=1, key_signup_per_ip_per_day=1
    )
    await se.request_key(mail(0), "198.51.100.41")
    se.env.clock.advance(1000)
    neighbour = "198.51.100.42"
    for i in range(3):
        assert (await se.request_key(mail(10 + i), neighbour)).status_code == 429

    se.env.clock.advance(DAY - 999)  # the network window is empty again

    assert (await se.request_key(mail(20), neighbour)).status_code == 202


async def test_ac8_the_network_does_not_count_what_the_address_refused(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_per_ip_per_day=1, key_signup_per_network_per_day=3
    )
    await se.request_key(mail(0), "198.51.100.43")
    for i in range(5):
        assert (await se.request_key(mail(10 + i), "198.51.100.43")).status_code == 429

    # Two more neighbours fit: the network has seen 1 request, not 6.
    assert (await se.request_key(mail(20), "198.51.100.44")).status_code == 202
    assert (await se.request_key(mail(21), "198.51.100.45")).status_code == 202
    assert (await se.request_key(mail(22), "198.51.100.46")).status_code == 429


@pytest.mark.parametrize("path", PATHS)
async def test_ac8_three_key_and_two_deletion_requests_use_up_the_day_of_an_address(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)
    ip = "198.51.100.50"
    for i in range(3):
        assert (await se.request_key(mail(i), ip)).status_code == 202
    se.env.clock.advance(3601)  # the hourly window is empty, the daily one is not
    for i in range(2):
        assert (await se.request_deletion(mail(10 + i), ip)).status_code == 202

    sixth = await se.post(path, {"email": mail(20)}, ip)

    assert_error(sixth, 429, "rate_limited")
    assert await count(se.factory, "api_key_requests") == 5


# --- AC-9: the 429 does not depend on the e-mail address ---


def comparable(response: httpx.Response) -> tuple[int, bytes, list[tuple[str, str]]]:
    skipped = {"x-request-id", "retry-after"}
    headers = [
        (k, v)
        for k, v in sorted(response.headers.items())
        if k not in skipped and not k.startswith("x-ratelimit-")
    ]
    return response.status_code, response.content, headers


async def three_kinds(se: Any) -> dict[str, str]:
    await account_with_key(se.factory, KNOWN)
    await create_account(se.factory, BLOCKED, blocked=True, block_reason="abuse")
    return {"new": "fresh@example.org", "known": KNOWN, "blocked": BLOCKED}


async def test_ac9_the_address_limit_answers_alike_for_every_kind_of_address(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=1)
    answers = {}
    for n, (kind, email) in enumerate((await three_kinds(se)).items()):
        ip = f"203.0.113.{n + 1}"
        await se.request_key(mail(n), ip)  # the only request of the address
        answers[kind] = await se.request_key(email, ip)

    reference = comparable(answers["new"])
    assert reference[0] == 429
    for kind, response in answers.items():
        assert comparable(response) == reference, kind


async def test_ac9_the_network_limit_answers_alike_for_every_kind_of_address(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=1)
    answers = {}
    for n, (kind, email) in enumerate((await three_kinds(se)).items()):
        await se.request_key(mail(n), f"198.51.{100 + n}.1")
        answers[kind] = await se.request_key(email, f"198.51.{100 + n}.2")

    reference = comparable(answers["new"])
    assert reference[0] == 429
    for kind, response in answers.items():
        assert comparable(response) == reference, kind


async def test_ac9_the_reason_of_the_429_is_not_told(make_keys_app: MakeApp) -> None:
    """Hour, day of the address and day of the network look the same from outside."""
    se = await make_signup_app(
        make_keys_app, key_signup_per_ip_per_hour=1, key_signup_per_network_per_day=2
    )
    await se.request_key(mail(0), "198.51.100.60")
    hour = await se.request_key(mail(1), "198.51.100.60")
    await se.request_key(mail(2), "198.51.100.61")
    network = await se.request_key(mail(3), "198.51.100.62")

    assert comparable(hour) == comparable(network)
    assert hour.status_code == 429


# --- AC-10: the trap field ---


@pytest.mark.parametrize("path", PATHS)
async def test_ac10_a_filled_trap_gets_the_answer_of_a_normal_request_and_no_row(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)
    normal = await se.post(path, {"email": mail(0)})

    trap = await se.post(path, {"email": mail(1), "website": "http://spam.example"})

    assert normal.status_code == 202
    assert trap.status_code == 202
    assert trap.json() == ACCEPTED == normal.json()
    assert comparable(trap) == comparable(normal)
    assert await count(se.factory, "api_key_requests") == 1  # only the normal one


async def test_ac10_a_trap_does_not_use_up_the_daily_limit_of_the_server(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_global_per_day=2)
    for i in range(6):
        assert (await se.request_key(mail(i), website="x")).status_code == 202

    first = await se.request_key("real1@example.org")
    second = await se.request_key("real2@example.org")
    third = await se.request_key("real3@example.org")

    assert [first.status_code, second.status_code] == [202, 202]
    assert_error(third, 503, "mail_unavailable")


async def test_ac10_a_trap_counts_for_its_address(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=2)
    ip = "198.51.100.70"
    assert (await se.request_key(mail(0), ip, website="x")).status_code == 202
    assert (await se.request_key(mail(1), ip, website="x")).status_code == 202

    third = await se.request_key(mail(2), ip)

    assert_error(third, 429, "rate_limited")


async def test_ac10_a_trap_counts_for_its_network(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_network_per_day=2)
    await se.request_key(mail(0), "198.51.100.71", website="x")
    await se.request_key(mail(1), "198.51.100.72", website="x")

    third = await se.request_key(mail(2), "198.51.100.73")

    assert_error(third, 429, "rate_limited")


async def test_ac10_a_trap_is_still_limited_like_any_request(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_per_ip_per_day=1)
    ip = "198.51.100.74"
    await se.request_key(mail(0), ip, website="x")

    response = await se.request_key(mail(1), ip, website="x")

    assert_error(response, 429, "rate_limited")


async def test_ac10_the_trap_does_not_skip_the_pow_check(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    wrong = await se.request_key(
        mail(0), website="x", pow_={"challenge": "not-a-task", "nonce": "1"}
    )
    missing = await se.request_key(mail(1), website="x", pow_=None)

    assert_error(wrong, 400, "invalid_challenge")
    assert_error(missing, 422, "validation_error")


async def test_ac10_an_empty_trap_is_not_a_trap(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.request_key(mail(0), website="")

    assert response.status_code == 202
    assert await count(se.factory, "api_key_requests") == 1


# --- AC-11: the reserve for deletion requests ---


def day_start() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


async def test_ac11_the_last_places_of_the_day_are_for_deletion_requests(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_global_per_day=10, key_signup_delete_reserve=2
    )
    noon = day_start() + timedelta(hours=12)
    se.freeze_signup_clock(noon)
    for i in range(8):
        assert (await se.request_key(mail(i))).status_code == 202

    ninth_key = await se.request_key(mail(8))
    ninth = await se.request_deletion(mail(9))
    tenth = await se.request_deletion(mail(10))
    eleventh_key = await se.request_key(mail(11))
    eleventh_deletion = await se.request_deletion(mail(12))

    assert_error(ninth_key, 503, "mail_unavailable")
    assert retry_after_seconds(ninth_key) == 12 * 3600
    resets_at = (day_start() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert ninth_key.json()["error"]["details"] == {"resets_at": resets_at}
    assert ninth.status_code == 202 and ninth.json() == ACCEPTED
    assert tenth.status_code == 202
    assert_error(eleventh_key, 503, "mail_unavailable")
    assert_error(eleventh_deletion, 503, "mail_unavailable")
    assert await count(se.factory, "api_key_requests") == 10


async def test_ac11_the_default_reserve_is_5_of_50(make_keys_app: MakeApp) -> None:
    from tests._keysignup import insert_request

    se = await make_signup_app(make_keys_app)
    noon = day_start() + timedelta(hours=12)
    se.freeze_signup_clock(noon)
    for i in range(45):
        await insert_request(
            se.factory, mail(i), status="skipped", created_at=noon - timedelta(hours=1)
        )

    key = await se.request_key("late-key@example.org")
    deletion = await se.request_deletion("late-delete@example.org")

    assert_error(key, 503, "mail_unavailable")
    assert deletion.status_code == 202


async def test_ac11_a_zero_reserve_leaves_the_whole_limit_to_key_requests(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_global_per_day=3, key_signup_delete_reserve=0
    )
    codes = [(await se.request_key(mail(i))).status_code for i in range(4)]

    assert codes == [202, 202, 202, 503]


async def test_ac11_a_request_at_the_reserve_does_not_tell_whether_the_address_is_known(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_global_per_day=3, key_signup_delete_reserve=1
    )
    await account_with_key(se.factory, KNOWN)
    for i in range(2):
        await se.request_key(mail(i))

    known = await se.request_key(KNOWN)
    unknown = await se.request_key("unknown@example.org")

    assert comparable(known) == comparable(unknown)
    assert known.status_code == 503


async def test_ac11_requests_at_once_cannot_pass_the_limit(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(
        make_keys_app, key_signup_global_per_day=4, key_signup_delete_reserve=1
    )

    answers = await asyncio.gather(
        *(se.request_key(mail(i), fresh_ip()) for i in range(8)),
    )

    codes = sorted(r.status_code for r in answers)
    assert codes == [202] * 3 + [503] * 5
    assert await count(se.factory, "api_key_requests") == 3
