"""Proof-of-work guard, network key and settings of the sign-up protection (AC-17, AC-18).

Names of the specification (docs/proposals/stage-20-signup-protection.md, section 7):
`pow_leading_zero_bits`, `PowGuard(secret, settings, clock)` with `issue()`, `check(pow)`,
`spend(rand)` (module `app.services.signup_guard`), `signup_network_key(scope)`
(`app.api.apikeys`). A task is signed with a secret, so tests use two guards with one secret.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.api.apikeys import UNKNOWN_CLIENT, signup_network_key
from app.core.config import Settings
from app.core.errors import InvalidChallenge
from app.services.signup_guard import (
    PowGuard,
    PowSolution,
    make_challenge,
    pow_leading_zero_bits,
    verify_challenge,
)
from tests.helpers.pow import non_solution, solve

pytestmark = pytest.mark.unit

SECRET = bytes(range(32))
NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)


def settings_with(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


def make_guard(
    at: datetime, *, secret: bytes = SECRET, difficulty: int = 4, ttl: int = 600
) -> PowGuard:
    """A guard on a frozen clock. The clock gives a datetime or a UNIX time, depending on the
    implementation: the first one that works is used."""
    settings = settings_with(key_signup_pow_difficulty=difficulty, key_signup_pow_ttl_seconds=ttl)
    for value in (at, at.timestamp()):
        guard = PowGuard(secret, settings, lambda value=value: value)
        try:
            guard.issue()
        except (TypeError, AttributeError):
            continue
        return guard
    raise AssertionError("PowGuard accepts neither a datetime nor a UNIX time as its clock")


def solved(guard: PowGuard, difficulty: int = 4) -> PowSolution:
    task = guard.issue()
    return PowSolution(challenge=task.challenge, nonce=solve(task.challenge, difficulty))


# --- AC-17: the bit count ---


@pytest.mark.parametrize(
    ("digest", "bits"),
    [
        pytest.param(bytes.fromhex("007f") + b"\x11" * 30, 9, id="00-7f-is-9"),
        pytest.param(b"\xff" + b"\x00" * 31, 0, id="ff-is-0"),
        pytest.param(b"\x00" * 32, 256, id="all-zero-is-256"),
        pytest.param(b"\x80" + b"\x00" * 31, 0, id="top-bit-set"),
        pytest.param(b"\x40" + b"\x00" * 31, 1, id="second-bit-set"),
        pytest.param(b"\x01" + b"\x00" * 31, 7, id="last-bit-of-the-first-byte"),
        pytest.param(b"\x00\x01" + b"\x00" * 30, 15, id="last-bit-of-the-second-byte"),
        pytest.param(b"\x00" * 31 + b"\x01", 255, id="only-the-last-bit"),
    ],
)
def test_ac17_leading_zero_bits_of_a_digest(digest: bytes, bits: int) -> None:
    assert pow_leading_zero_bits(digest) == bits


# --- AC-17: check / spend on a fixed secret and time ---


def test_ac17_a_solved_task_is_valid_and_a_neighbouring_nonce_is_not() -> None:
    guard = make_guard(NOW)
    task = guard.issue()
    nonce = solve(task.challenge, 4)

    rand = guard.check(PowSolution(challenge=task.challenge, nonce=nonce))

    assert isinstance(rand, str) and rand
    wrong = non_solution(task.challenge, 4, start=int(nonce) + 1)
    with pytest.raises(InvalidChallenge):
        guard.check(PowSolution(challenge=task.challenge, nonce=wrong))


def test_ac17_check_has_no_side_effect_and_spend_works_once() -> None:
    guard = make_guard(NOW)
    pow_ = solved(guard)

    first = guard.check(pow_)
    second = guard.check(pow_)

    assert first == second
    assert guard.spend(first) is True
    assert guard.spend(first) is False


def test_ac17_every_task_has_its_own_identity() -> None:
    guard = make_guard(NOW)

    first, second = guard.check(solved(guard)), guard.check(solved(guard))

    assert first != second


def test_ac17_a_task_signed_with_another_secret_is_refused() -> None:
    other = make_guard(NOW, secret=bytes(reversed(range(32))))

    with pytest.raises(InvalidChallenge):
        make_guard(NOW).check(solved(other))


@pytest.mark.parametrize("index", [-1, -10, 4], ids=["last", "mac", "issue-time"])
def test_ac17_a_changed_character_is_refused(index: int) -> None:
    guard = make_guard(NOW)
    text = solved(guard).challenge
    at = index % len(text)
    changed = text[:at] + ("A" if text[at] != "A" else "B") + text[at + 1 :]

    with pytest.raises(InvalidChallenge):
        guard.check(PowSolution(challenge=changed, nonce=solve(changed, 1)))


@pytest.mark.parametrize(
    ("shift", "valid"),
    [
        pytest.param(0, True, id="issue-time"),
        pytest.param(600, True, id="exactly-ttl"),
        pytest.param(601, False, id="one-second-over-ttl"),
        pytest.param(86400, False, id="a-day-later"),
    ],
)
def test_ac17_a_task_lives_for_the_ttl(shift: int, valid: bool) -> None:
    pow_ = solved(make_guard(NOW))
    later = make_guard(NOW + timedelta(seconds=shift))

    if valid:
        assert later.check(pow_)
    else:
        with pytest.raises(InvalidChallenge):
            later.check(pow_)


@pytest.mark.parametrize(
    ("clock_behind", "valid"),
    [
        pytest.param(0, True, id="same-time"),
        pytest.param(5, True, id="5-seconds-in-the-future"),
        pytest.param(6, False, id="6-seconds-in-the-future"),
        pytest.param(3600, False, id="an-hour-in-the-future"),
    ],
)
def test_ac17_an_issue_time_in_the_future_is_valid_only_up_to_5_seconds(
    clock_behind: int, valid: bool
) -> None:
    pow_ = solved(make_guard(NOW))
    behind = make_guard(NOW - timedelta(seconds=clock_behind))

    if valid:
        assert behind.check(pow_)
    else:
        with pytest.raises(InvalidChallenge):
            behind.check(pow_)


def test_ac17_a_task_below_the_current_difficulty_is_refused() -> None:
    pow_ = solved(make_guard(NOW, difficulty=4))

    with pytest.raises(InvalidChallenge):
        make_guard(NOW, difficulty=10).check(pow_)


def test_ac17_a_harder_task_than_the_current_difficulty_is_valid() -> None:
    pow_ = solved(make_guard(NOW, difficulty=8), difficulty=8)

    assert make_guard(NOW, difficulty=4).check(pow_)


def test_ac17_with_difficulty_0_nothing_is_checked() -> None:
    guard = make_guard(NOW, difficulty=0)

    assert guard.check(None) is None
    assert guard.check(PowSolution(challenge="not-a-task", nonce="1")) is None


# --- AC-17: verify_challenge on a fixed secret, time and task ---

FIXED_RAND = bytes(range(100, 116))
ISSUED = int(NOW.timestamp())


def fixed_task(difficulty: int = 4) -> str:
    return make_challenge(SECRET, ISSUED, difficulty, FIXED_RAND)


def verify(pow_: PowSolution, now: datetime = NOW, difficulty: int = 4) -> str | None:
    return verify_challenge(SECRET, pow_, now, 600, difficulty)


def test_ac17_verify_challenge_accepts_the_known_nonce_and_refuses_a_wrong_one() -> None:
    task = fixed_task()
    nonce = solve(task, 4)

    assert verify(PowSolution(challenge=task, nonce=nonce)) is not None
    wrong = non_solution(task, 4, start=int(nonce) + 1)
    assert verify(PowSolution(challenge=task, nonce=wrong)) is None


def test_ac17_verify_challenge_is_deterministic() -> None:
    task = fixed_task()
    pow_ = PowSolution(challenge=task, nonce=solve(task, 4))

    assert verify(pow_) == verify(pow_)


@pytest.mark.parametrize(
    ("ahead", "valid"),
    [
        pytest.param(0, True, id="now"),
        pytest.param(5, True, id="5-seconds-ahead"),
        pytest.param(6, False, id="6-seconds-ahead"),
    ],
)
def test_ac17_verify_challenge_refuses_an_issue_time_more_than_5_seconds_ahead(
    ahead: int, valid: bool
) -> None:
    task = make_challenge(SECRET, ISSUED + ahead, 4, FIXED_RAND)
    pow_ = PowSolution(challenge=task, nonce=solve(task, 4))

    assert (verify(pow_) is not None) is valid


@pytest.mark.parametrize(
    ("age", "valid"),
    [
        pytest.param(600, True, id="exactly-ttl"),
        pytest.param(601, False, id="ttl-plus-1"),
    ],
)
def test_ac17_verify_challenge_refuses_a_task_older_than_the_ttl(age: int, valid: bool) -> None:
    task = fixed_task()
    pow_ = PowSolution(challenge=task, nonce=solve(task, 4))

    assert (verify(pow_, NOW + timedelta(seconds=age)) is not None) is valid


# --- the network key of the sign-up (names of section 7) ---


def scope(address: str) -> dict[str, Any]:
    return {"client": (address, 50000)}


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        pytest.param("198.51.100.1", "198.51.100.254", True, id="ipv4-same-24"),
        pytest.param("198.51.100.255", "198.51.101.0", False, id="ipv4-next-24"),
        pytest.param("2001:db8:1::1", "2001:db8:ff:abcd::1", True, id="ipv6-same-40"),
        pytest.param("2001:db8:ff::1", "2001:db8:100::1", False, id="ipv6-next-40"),
        pytest.param("::ffff:198.51.100.1", "198.51.100.77", True, id="mapped-is-ipv4"),
        pytest.param("::ffff:198.51.100.1", "198.51.101.1", False, id="mapped-other-24"),
    ],
)
def test_signup_network_key_groups_ipv4_by_24_and_ipv6_by_40(
    first: str, second: str, same: bool
) -> None:
    assert (signup_network_key(scope(first)) == signup_network_key(scope(second))) is same


@pytest.mark.parametrize("client", [None, ("not-an-address", 1)], ids=["no-client", "garbage"])
def test_signup_network_key_of_an_unknown_client_is_the_shared_placeholder(client: Any) -> None:
    assert signup_network_key({"client": client}) == UNKNOWN_CLIENT


# --- AC-18: the settings ---


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("KEY_SIGNUP_POW_DIFFICULTY", 29, id="difficulty-29"),
        pytest.param("KEY_SIGNUP_POW_DIFFICULTY", -1, id="difficulty-negative"),
        pytest.param("KEY_SIGNUP_POW_TTL_SECONDS", 59, id="ttl-59"),
        pytest.param("KEY_SIGNUP_POW_TTL_SECONDS", 3601, id="ttl-3601"),
        pytest.param("KEY_SIGNUP_PER_IP_PER_DAY", 0, id="ip-per-day-0"),
        pytest.param("KEY_SIGNUP_PER_NETWORK_PER_DAY", 0, id="network-per-day-0"),
        pytest.param("KEY_SIGNUP_DELETE_RESERVE", 50, id="reserve-equals-limit"),
        pytest.param("KEY_SIGNUP_DELETE_RESERVE", 51, id="reserve-over-limit"),
        pytest.param("KEY_SIGNUP_DELETE_RESERVE", -1, id="reserve-negative"),
        pytest.param("KEY_SIGNUP_ALERT_PERCENT", 0, id="percent-0"),
        pytest.param("KEY_SIGNUP_ALERT_PERCENT", 100, id="percent-100"),
    ],
)
def test_ac18_a_value_out_of_range_stops_the_start_and_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: int
) -> None:
    monkeypatch.setenv(name, str(value))

    with pytest.raises(ValueError, match=f"(?i){name}"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("KEY_SIGNUP_POW_DIFFICULTY", 0, id="difficulty-0"),
        pytest.param("KEY_SIGNUP_POW_DIFFICULTY", 28, id="difficulty-28"),
        pytest.param("KEY_SIGNUP_POW_TTL_SECONDS", 60, id="ttl-60"),
        pytest.param("KEY_SIGNUP_POW_TTL_SECONDS", 3600, id="ttl-3600"),
        pytest.param("KEY_SIGNUP_PER_IP_PER_DAY", 1, id="ip-per-day-1"),
        pytest.param("KEY_SIGNUP_PER_NETWORK_PER_DAY", 1, id="network-per-day-1"),
        pytest.param("KEY_SIGNUP_DELETE_RESERVE", 0, id="reserve-0"),
        pytest.param("KEY_SIGNUP_DELETE_RESERVE", 49, id="reserve-49"),
        pytest.param("KEY_SIGNUP_ALERT_PERCENT", 1, id="percent-1"),
        pytest.param("KEY_SIGNUP_ALERT_PERCENT", 99, id="percent-99"),
    ],
)
def test_ac18_the_edges_of_the_ranges_are_accepted(
    monkeypatch: pytest.MonkeyPatch, name: str, value: int
) -> None:
    monkeypatch.setenv(name, str(value))

    Settings(_env_file=None)


def test_ac18_the_reserve_is_checked_against_the_limit_that_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KEY_SIGNUP_GLOBAL_PER_DAY", "5")
    monkeypatch.setenv("KEY_SIGNUP_DELETE_RESERVE", "5")

    with pytest.raises(ValueError, match="(?i)KEY_SIGNUP_DELETE_RESERVE"):
        Settings(_env_file=None)


def test_ac18_the_defaults_are_the_documented_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "KEY_SIGNUP_PER_IP_PER_HOUR",
        "KEY_SIGNUP_PER_IP_PER_DAY",
        "KEY_SIGNUP_PER_NETWORK_PER_DAY",
        "KEY_SIGNUP_DELETE_RESERVE",
        "KEY_SIGNUP_POW_DIFFICULTY",
        "KEY_SIGNUP_POW_TTL_SECONDS",
        "KEY_SIGNUP_ALERT_PERCENT",
        "KEY_SIGNUP_GLOBAL_PER_DAY",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.key_signup_per_ip_per_hour == 3
    assert settings.key_signup_per_ip_per_day == 5
    assert settings.key_signup_per_network_per_day == 10
    assert settings.key_signup_delete_reserve == 5
    assert settings.key_signup_pow_difficulty == 18
    assert settings.key_signup_pow_ttl_seconds == 600
    assert settings.key_signup_alert_percent == 50
    assert settings.key_signup_global_per_day == 50
