"""Proof-of-work of mail requests: the task and its checks (stage 20B protection, AC-1 ... AC-5).

`GET /api/v2/keys/challenge` hands out a signed task; `POST /keys/requests` and
`POST /account/deletion-requests` need `pow = {"challenge", "nonce"}` with a solution: SHA-256
of `challenge:nonce` starts with `difficulty` zero bits (reference solver: `tests/helpers/pow.py`).
Specification: docs/proposals/stage-20-signup-protection.md, contract: docs/API.md ("Ключи API").
The difficulty of the test apps is 4 (`tests/_keysignup.py`).
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests._keysignup import (
    ACCEPTED,
    CHALLENGE,
    DELETION_REQUESTS,
    ISO_UTC_RE,
    REQUESTS,
    assert_error,
    count,
    fresh_ip,
    make_signup_app,
    recipients,
    set_clock,
)
from tests.helpers.pow import is_solution, non_solution, solve

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
E = "new.person@example.org"
PATHS = [pytest.param(REQUESTS, id="key"), pytest.param(DELETION_REQUESTS, id="deletion")]


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def solution(task: dict[str, Any]) -> dict[str, str]:
    return {"challenge": task["challenge"], "nonce": solve(task["challenge"], task["difficulty"])}


# --- AC-1: GET /keys/challenge ---


async def test_ac1_the_challenge_has_the_four_documented_fields(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=7)

    response = await se.client().get(CHALLENGE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert sorted(body) == ["algorithm", "challenge", "difficulty", "expires_at"]
    assert body["algorithm"] == "sha256-leading-zero-bits"
    assert body["difficulty"] == 7
    assert isinstance(body["challenge"], str)
    assert 0 < len(body["challenge"]) <= 128
    assert body["challenge"].isascii()
    assert ISO_UTC_RE.match(body["expires_at"]), body["expires_at"]


async def test_ac1_the_response_is_not_cacheable(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.client().get(CHALLENGE)

    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("ttl", [60, 600, 3600])
async def test_ac1_expires_at_is_the_issue_time_plus_the_ttl(
    make_keys_app: MakeApp, ttl: int
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_ttl_seconds=ttl)

    before = datetime.now(UTC)
    response = await se.client().get(CHALLENGE)
    after = datetime.now(UTC)

    expires = parse_utc(response.json()["expires_at"])
    # The issue time is cut to whole seconds, hence one second of slack on both sides.
    assert before + timedelta(seconds=ttl - 1) <= expires <= after + timedelta(seconds=ttl + 1)


async def test_ac1_two_calls_give_different_challenges(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    first = (await se.client().get(CHALLENGE)).json()
    second = (await se.client().get(CHALLENGE)).json()

    assert first["challenge"] != second["challenge"]


async def test_ac1_the_task_is_counted_in_the_ordinary_rate_limit(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)
    client = se.client("203.0.113.55")

    first = await client.get(CHALLENGE)
    second = await client.get(CHALLENGE)

    assert first.headers["x-ratelimit-limit"] == "60"
    assert int(first.headers["x-ratelimit-remaining"]) == 59
    assert int(second.headers["x-ratelimit-remaining"]) == 58


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"key_signup_enabled": False, "smtp_host": None}, id="signup-off"),
        pytest.param({"api_keys_enabled": False}, id="keys-off"),
    ],
)
async def test_ac1_without_sign_up_there_is_no_challenge_route(
    make_keys_app: MakeApp, overrides: dict[str, Any]
) -> None:
    se = await make_signup_app(make_keys_app, **overrides)

    response = await se.client().get(CHALLENGE)

    assert response.status_code == 404


# --- AC-2: a request with a valid pow ---


@pytest.mark.parametrize("path", PATHS)
async def test_ac2_a_request_with_a_solved_task_is_accepted(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)
    task = (await se.client().get(CHALLENGE)).json()

    response = await se.post(path, {"email": E, "pow": solution(task)})

    assert response.status_code == 202, response.text
    assert response.json() == ACCEPTED
    assert await count(se.factory, "api_key_requests") == 1


async def test_ac2_the_mail_goes_out_for_a_request_with_pow(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    await se.request_key(E)
    await se.run()

    assert recipients(se.mailer) == [E]


@pytest.mark.parametrize("path", PATHS)
async def test_ac2_a_request_without_pow_is_422(make_keys_app: MakeApp, path: str) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.post(path, {"email": E}, pow_=None)

    assert_error(response, 422, "validation_error")
    assert await count(se.factory, "api_key_requests") == 0


BAD_SHAPES = [
    pytest.param(lambda t: {**t, "nonce": "abc"}, id="nonce-letters"),
    pytest.param(lambda t: {**t, "nonce": "12a"}, id="nonce-digits-and-letter"),
    pytest.param(lambda t: {**t, "nonce": "-1"}, id="nonce-negative"),
    pytest.param(lambda t: {**t, "nonce": "1.5"}, id="nonce-decimal-point"),
    pytest.param(lambda t: {**t, "nonce": " 1"}, id="nonce-space"),
    pytest.param(lambda t: {**t, "nonce": ""}, id="nonce-empty"),
    pytest.param(lambda t: {**t, "nonce": "1" * 21}, id="nonce-21-digits"),
    pytest.param(lambda t: {**t, "challenge": "a" * 129}, id="challenge-129-chars"),
    pytest.param(lambda t: {"nonce": t["nonce"]}, id="challenge-missing"),
    pytest.param(lambda t: {"challenge": t["challenge"]}, id="nonce-missing"),
    pytest.param(lambda t: "not-an-object", id="pow-is-a-string"),
    pytest.param(lambda t: [t], id="pow-is-a-list"),
]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("shape", BAD_SHAPES)
async def test_ac2_a_malformed_pow_is_422_and_nothing_is_queued(
    make_keys_app: MakeApp, path: str, shape: Callable[[dict[str, str]], Any]
) -> None:
    se = await make_signup_app(make_keys_app)
    good = await se.solved_pow()

    response = await se.post(path, {"email": E, "pow": shape(good)}, pow_=None)

    assert_error(response, 422, "validation_error")
    assert await count(se.factory, "api_key_requests") == 0


async def test_ac2_task_fields_outside_of_pow_are_an_unknown_field_422(
    make_keys_app: MakeApp,
) -> None:
    """The body of a request is closed (`extra=forbid`): an unknown top-level field is 422."""
    se = await make_signup_app(make_keys_app)

    response = await se.post(REQUESTS, {"email": E, "challenge": "x", "nonce": "1"})

    assert_error(response, 422, "validation_error")


async def test_ac2_a_challenge_of_exactly_128_chars_passes_the_schema(
    make_keys_app: MakeApp,
) -> None:
    """The limit is 128: 128 characters are a well-formed (but unsigned) task: 400, not 422."""
    se = await make_signup_app(make_keys_app)

    response = await se.post(REQUESTS, {"email": E, "pow": {"challenge": "a" * 128, "nonce": "1"}})

    assert_error(response, 400, "invalid_challenge")


async def test_ac2_a_nonce_of_exactly_20_digits_passes_the_schema(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)
    task = await se.challenge()
    nonce = non_solution(task["challenge"], task["difficulty"], start=10**19)
    assert len(nonce) == 20

    response = await se.post(
        REQUESTS, {"email": E, "pow": {"challenge": task["challenge"], "nonce": nonce}}
    )

    assert_error(response, 400, "invalid_challenge")


async def test_ac2_a_nonce_with_leading_zeros_is_another_string_and_is_hashed_as_sent(
    make_keys_app: MakeApp,
) -> None:
    """`"007"` is not `"7"`: the hash is taken of the text of the nonce as sent."""
    se = await make_signup_app(make_keys_app)
    good = bad = None
    for _ in range(500):
        task = await se.challenge()
        c, d = task["challenge"], task["difficulty"]
        if good is None and is_solution(c, "007", d):
            good = c
        if bad is None and is_solution(c, "7", d) and not is_solution(c, "007", d):
            bad = c
        if good and bad:
            break
    assert good and bad, "no suitable task in 500 tries"

    accepted = await se.post(REQUESTS, {"email": E, "pow": {"challenge": good, "nonce": "007"}})
    rejected = await se.post(
        REQUESTS, {"email": "other@example.org", "pow": {"challenge": bad, "nonce": "007"}}
    )

    assert accepted.status_code == 202, accepted.text
    assert_error(rejected, 400, "invalid_challenge")


# --- AC-3: a task that does not fit ---


def change_char(value: str, index: int) -> str:
    replacement = "A" if value[index] != "A" else "B"
    return value[:index] + replacement + value[index + 1 :]


def parts_of(challenge: str) -> list[str]:
    parts = challenge.split(".")
    assert len(parts) == 5 and parts[0] == "v1", challenge
    return parts


BROKEN = [
    pytest.param(lambda c: change_char(c, len(c) - 1), id="mac-last-char"),
    pytest.param(lambda c: change_char(c, len(c) - 12), id="mac-middle-char"),
    pytest.param(
        lambda c: ".".join([*parts_of(c)[:3], change_char(parts_of(c)[3], 4), parts_of(c)[4]]),
        id="random-part",
    ),
    pytest.param(
        lambda c: ".".join([parts_of(c)[0], str(int(parts_of(c)[1]) + 3600), *parts_of(c)[2:]]),
        id="issue-time-moved-forward",
    ),
    pytest.param(
        lambda c: ".".join([*parts_of(c)[:2], "1", *parts_of(c)[3:]]),
        id="difficulty-lowered-to-1",
    ),
    pytest.param(lambda c: c + ".x", id="extra-dot-part"),
    pytest.param(lambda c: c[:-1], id="cut-short"),
    pytest.param(lambda c: "v2" + c[2:], id="other-version"),
    pytest.param(lambda c: "a" * 40, id="not-a-task-at-all"),
]


async def assert_counters_untouched(se: Any, ip: str, global_total: int = 0) -> None:
    """After a refused request nothing was written or counted: the same address (and its
    network) still has its whole budget (the tests set every budget to 1)."""
    assert await count(se.factory, "api_key_requests") == global_total
    valid = await se.request_key("valid.person@example.org", ip)
    assert valid.status_code == 202, valid.text
    assert await count(se.factory, "api_key_requests") == global_total + 1


STRICT = {
    "key_signup_per_ip_per_hour": 1,
    "key_signup_per_ip_per_day": 1,
    "key_signup_per_network_per_day": 1,
    "key_signup_global_per_day": 1,
}


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("break_it", BROKEN)
async def test_ac3_a_changed_task_is_400_invalid_challenge(
    make_keys_app: MakeApp, path: str, break_it: Callable[[str], str]
) -> None:
    se = await make_signup_app(make_keys_app, **STRICT)
    task = await se.challenge()
    broken = break_it(task["challenge"])
    ip = fresh_ip()

    response = await se.post(
        path, {"email": E, "pow": {"challenge": broken, "nonce": solve(broken, 1)}}, ip
    )

    assert_error(response, 400, "invalid_challenge")
    await assert_counters_untouched(se, ip)


async def test_ac3_a_wrong_nonce_is_400_and_the_task_stays_usable(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app, **STRICT)
    task = await se.challenge()
    ip = fresh_ip()
    wrong = non_solution(task["challenge"], task["difficulty"])

    response = await se.post(REQUESTS, {"email": E, "pow": {**task_pow(task), "nonce": wrong}}, ip)

    assert_error(response, 400, "invalid_challenge")
    assert await count(se.factory, "api_key_requests") == 0
    retry = await se.post(REQUESTS, {"email": E, "pow": solution(task)}, ip)
    assert retry.status_code == 202, "a wrong nonce must not spend the task or the budget"


def task_pow(task: dict[str, Any]) -> dict[str, str]:
    return {"challenge": task["challenge"], "nonce": "0"}


@pytest.mark.parametrize(
    ("shift", "ok"),
    [
        pytest.param(0, True, id="at-expires-at"),
        pytest.param(-1, True, id="one-second-before"),
        pytest.param(1, False, id="one-second-after"),
        pytest.param(3600, False, id="an-hour-after"),
    ],
)
async def test_ac3_a_task_is_valid_up_to_expires_at_and_not_a_second_longer(
    make_keys_app: MakeApp, shift: int, ok: bool
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_ttl_seconds=600, **STRICT)
    task = await se.challenge()
    ip = fresh_ip()
    set_clock(
        se.env.app.state.pow_guard,
        parse_utc(task["expires_at"]) + timedelta(seconds=shift),
    )

    response = await se.post(REQUESTS, {"email": E, "pow": solution(task)}, ip)

    if ok:
        assert response.status_code == 202, response.text
    else:
        assert_error(response, 400, "invalid_challenge")
        await assert_counters_untouched(se, ip)


async def test_ac3_a_task_from_another_process_run_is_400(make_keys_app: MakeApp) -> None:
    """Every start of the process has its own secret: a task of the previous run is refused."""
    old = await make_signup_app(make_keys_app, **STRICT)
    task = await old.solved_pow()
    new = await make_signup_app(make_keys_app, **STRICT)
    ip = fresh_ip()

    response = await new.post(REQUESTS, {"email": E, "pow": task}, ip)

    assert_error(response, 400, "invalid_challenge")
    await assert_counters_untouched(new, ip)


async def test_ac3_a_task_issued_for_a_higher_difficulty_than_the_setting_now_is_valid(
    make_keys_app: MakeApp,
) -> None:
    """The difficulty inside the task is signed; only a task BELOW the current setting is refused
    (see the next test). A harder one than needed stays valid."""
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=8)
    task = await se.challenge()
    lowered(se, 4)

    response = await se.post(REQUESTS, {"email": E, "pow": solution(task)})

    assert response.status_code == 202, response.text


async def test_ac3_a_task_below_the_current_difficulty_is_400(make_keys_app: MakeApp) -> None:
    """Edge case of the spec: the setting was raised after the task was issued."""
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=4, **STRICT)
    task = await se.challenge()
    ip = fresh_ip()
    lowered(se, 12)

    response = await se.post(REQUESTS, {"email": E, "pow": solution(task)}, ip)

    assert_error(response, 400, "invalid_challenge")
    assert await count(se.factory, "api_key_requests") == 0


def lowered(se: Any, difficulty: int) -> None:
    """Change the difficulty setting of a running app (no restart in the test)."""
    se.env.app.state.settings.key_signup_pow_difficulty = difficulty


# --- AC-4: one task - one request ---


@pytest.mark.parametrize("path", PATHS)
async def test_ac4_a_task_used_twice_gets_one_202_and_one_400(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)
    task = await se.challenge()

    first = await se.post(path, {"email": E, "pow": solution(task)})
    second = await se.post(path, {"email": "other@example.org", "pow": solution(task)})

    assert first.status_code == 202, first.text
    assert_error(second, 400, "invalid_challenge")
    assert await count(se.factory, "api_key_requests") == 1


async def test_ac4_two_requests_at_once_with_one_task_give_exactly_one_202(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app)
    task = await se.challenge()
    pow_ = solution(task)

    answers = await asyncio.gather(
        se.post(REQUESTS, {"email": "a@example.org", "pow": pow_}, fresh_ip()),
        se.post(REQUESTS, {"email": "b@example.org", "pow": pow_}, fresh_ip()),
        se.post(DELETION_REQUESTS, {"email": "c@example.org", "pow": pow_}, fresh_ip()),
    )

    codes = sorted(r.status_code for r in answers)
    assert codes == [202, 400, 400], [r.text for r in answers]
    for response in answers:
        if response.status_code == 400:
            assert_error(response, 400, "invalid_challenge")
    assert await count(se.factory, "api_key_requests") == 1


@pytest.mark.parametrize(
    ("limit", "second_ip"),
    [
        pytest.param({"key_signup_per_ip_per_day": 1}, "198.51.100.10", id="address-limit"),
        pytest.param({"key_signup_per_network_per_day": 1}, "198.51.100.11", id="network-limit"),
    ],
)
async def test_ac4_a_task_that_got_429_stays_usable(
    make_keys_app: MakeApp, limit: dict[str, int], second_ip: str
) -> None:
    se = await make_signup_app(make_keys_app, **limit)
    assert (await se.request_key("first@example.org", "198.51.100.10")).status_code == 202
    task = await se.challenge()

    refused = await se.post(REQUESTS, {"email": E, "pow": solution(task)}, second_ip)
    again = await se.post(REQUESTS, {"email": E, "pow": solution(task)}, "203.0.113.90")

    assert_error(refused, 429, "rate_limited")
    assert again.status_code == 202, again.text


# --- AC-5: difficulty 0 switches the proof off ---


async def test_ac5_difficulty_0_is_announced_by_the_challenge_route(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=0)

    response = await se.client().get(CHALLENGE)

    assert response.status_code == 200
    assert response.json()["difficulty"] == 0


@pytest.mark.parametrize("path", PATHS)
async def test_ac5_difficulty_0_needs_no_pow(make_keys_app: MakeApp, path: str) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=0)

    response = await se.post(path, {"email": E}, pow_=None)

    assert response.status_code == 202, response.text
    assert response.json() == ACCEPTED


@pytest.mark.parametrize(
    "pow_",
    [
        pytest.param({"challenge": "not-a-task", "nonce": "1"}, id="garbage"),
        pytest.param({"challenge": "v1.1.1.a.b", "nonce": "0"}, id="forged-looking"),
    ],
)
async def test_ac5_difficulty_0_does_not_check_a_pow_that_is_sent(
    make_keys_app: MakeApp, pow_: dict[str, str]
) -> None:
    se = await make_signup_app(make_keys_app, key_signup_pow_difficulty=0)

    response = await se.post(REQUESTS, {"email": E, "pow": pow_})

    assert response.status_code == 202, response.text
