"""AC-25 (stage 23 part B): the in-memory buffer of `UsageCounter` is bounded.

What does not fit is dropped and counted: requests of a count key past `MAX_KEYS` in `dropped`,
a client hash past `MAX_HASHES` in `dropped_clients` (the request itself is still counted);
`take()` / `restore()` keep the same limits around the boundary.
"""

from datetime import UTC, datetime

import pytest

from app.services.usage import MAX_HASHES, MAX_KEYS, UsageCounter

pytestmark = pytest.mark.unit

NOW = datetime(2027, 6, 15, 12, 0, tzinfo=UTC)


def make_counter() -> UsageCounter:
    return UsageCounter(clock=lambda: NOW)


def fill_keys(counter: UsageCounter, count: int, prefix: str = "/r") -> None:
    for i in range(count):
        counter.add("v2", f"{prefix}{i}", "2xx", "client")


def test_ac25_limits_are_the_documented_ones() -> None:
    assert MAX_KEYS == 10_000


def test_ac25_keys_up_to_the_limit_are_all_kept() -> None:
    counter = make_counter()

    fill_keys(counter, MAX_KEYS)

    assert counter.pending == MAX_KEYS
    assert counter.dropped == 0


def test_ac25_a_new_key_past_the_limit_is_dropped_and_counted() -> None:
    counter = make_counter()
    fill_keys(counter, MAX_KEYS)

    counter.add("v2", "/one-too-many", "2xx", "client")
    counter.add("v2", "/another", "4xx", "client")

    assert counter.pending == MAX_KEYS
    assert counter.dropped == 2


def test_ac25_an_existing_key_still_counts_at_the_limit() -> None:
    counter = make_counter()
    fill_keys(counter, MAX_KEYS)

    counter.add("v2", "/r0", "2xx", "client")

    assert counter.pending == MAX_KEYS + 1
    assert counter.dropped == 0


def test_ac25_take_empties_the_buffer_and_makes_room_again() -> None:
    counter = make_counter()
    fill_keys(counter, MAX_KEYS)
    counter.add("v2", "/dropped", "2xx", "client")

    counts, _ = counter.take()
    counter.add("v2", "/fits-now", "2xx", "client")

    assert len(counts) == MAX_KEYS
    assert counter.pending == 1
    assert counter.dropped == 1, "the drop that happened before take() is not forgotten"


def test_ac25_restore_beyond_the_limit_drops_and_counts_the_rest() -> None:
    counter = make_counter()
    for route in ("/a", "/b", "/c"):
        for _ in range(5):
            counter.add("v2", route, "2xx", "client")
    counts, hashes = counter.take()
    fill_keys(counter, MAX_KEYS - 1, prefix="/new")  # one place left

    counter.restore(counts, hashes)

    assert counter.pending == (MAX_KEYS - 1) + 5, "one of the three keys fits"
    assert counter.dropped == 10, "the other two keys (5 requests each) are counted as dropped"


def test_ac25_restore_adds_to_existing_keys_even_at_the_limit() -> None:
    counter = make_counter()
    counter.add("v2", "/a", "2xx", "client")
    counts, hashes = counter.take()
    counter.add("v2", "/a", "2xx", "client")
    fill_keys(counter, MAX_KEYS - 1, prefix="/new")

    counter.restore(counts, hashes)

    assert counter.pending == MAX_KEYS + 1
    assert counter.dropped == 0


def test_ac25_client_hashes_past_the_limit_are_dropped_and_counted() -> None:
    counter = make_counter()
    for i in range(MAX_HASHES):
        counter.add("v2", "/r", "2xx", f"client-{i}")
    assert counter.dropped_clients == 0

    counter.add("v2", "/r", "2xx", "one-client-too-many")
    counter.add("v2", "/r", "2xx", "client-0")  # known client: no new hash, nothing dropped

    assert counter.dropped_clients == 1
    assert counter.dropped == 0, "a lost hash is not a lost request"
    assert counter.pending == MAX_HASHES + 2, "the request itself is still counted"
    _, hashes = counter.take()
    assert len(hashes) == MAX_HASHES


def test_ac25_losing_only_the_hash_still_counts_the_request() -> None:
    counter = make_counter()
    for i in range(MAX_HASHES):
        counter.add("v2", "/r", "2xx", f"client-{i}")

    counter.add("v2", "/r", "4xx", "new-client")

    counts, _ = counter.take()
    assert sum(counts.values()) == MAX_HASHES + 1
    assert counter.dropped == 0
    assert counter.dropped_clients == 1


def test_ac25_losing_only_the_key_still_keeps_the_client_hash() -> None:
    counter = make_counter()
    fill_keys(counter, MAX_KEYS)

    counter.add("v2", "/one-too-many", "2xx", "fresh-client")

    assert counter.dropped == 1
    assert counter.dropped_clients == 0
    _, hashes = counter.take()
    assert len(hashes) == 2, "'client' of fill_keys and 'fresh-client'"


def test_ac25_restore_of_hashes_beyond_the_limit_counts_the_dropped_ones() -> None:
    counter = make_counter()
    for i in range(5):
        counter.add("v2", "/r", "2xx", f"old-{i}")
    counts, hashes = counter.take()
    for i in range(MAX_HASHES - 2):
        counter.add("v2", "/r", "2xx", f"new-{i}")

    counter.restore(counts, hashes)

    assert counter.dropped_clients == 3, "two of the five restored hashes fit"
    assert counter.dropped == 0
    _, kept = counter.take()
    assert len(kept) == MAX_HASHES
