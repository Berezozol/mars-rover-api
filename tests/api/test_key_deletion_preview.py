"""`POST /api/v2/account/deletion-preview`: whose data a deletion link removes.

Contract: docs/API.md "Ключи API (этап 20B)" and docs/proposals/deletion-email-mask.md. The route
shows a masked address for a valid deletion token and changes nothing: the token is not used up,
its expiry is not moved, no row is touched. Errors are those of `/account/deletion-confirm`.
"""

import asyncio
import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import text

from tests._apikeys import account_with_key
from tests._keysignup import (
    ACCOUNT,
    CONFIRM,
    DELETION_CONFIRM,
    Collector,
    Signup,
    assert_error,
    assert_none_logged,
    count,
    dump_tables,
    fresh_ip,
    make_signup_app,
    request_rows,
)

DELETION_PREVIEW = "/api/v2/account/deletion-preview"

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
E = "known@example.org"
RANDOM_TOKEN = "B" * 43


async def prepared(make_keys_app: MakeApp, email: str = E) -> tuple[Signup, str]:
    """An app with an account for `email` and a delivered deletion token."""
    se = await make_signup_app(make_keys_app)
    await account_with_key(se.factory, email)
    return se, await se.token_for(email, "delete")


async def preview(se: Signup, token: Any, ip: str | None = None) -> Any:
    return await se.post(DELETION_PREVIEW, {"token": token}, ip)


@pytest.mark.parametrize(
    ("email", "masked"),
    [
        pytest.param("known@example.org", "k***@example.org", id="ordinary"),
        pytest.param("a@example.org", "a***@example.org", id="one-letter-local-part"),
        pytest.param("u.ser+tag@mail.example.org", "u***@mail.example.org", id="subdomain"),
        pytest.param("leaky.person@example.net", "l***@example.net", id="dotted-local-part"),
    ],
)
async def test_preview_valid_deletion_token_returns_masked_address(
    make_keys_app: MakeApp, email: str, masked: str
) -> None:
    se, token = await prepared(make_keys_app, email)

    response = await preview(se, token)

    assert response.status_code == 200, response.text
    assert response.json() == {"email_masked": masked}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/json")


async def test_preview_answer_does_not_contain_the_full_address(make_keys_app: MakeApp) -> None:
    email = "leaky.person@example.org"
    se, token = await prepared(make_keys_app, email)

    response = await preview(se, token)

    assert response.status_code == 200
    assert email not in response.text
    assert "leaky.person" not in response.text
    assert "leaky.person" not in str(dict(response.headers))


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


async def test_preview_logs_contain_neither_address_nor_token(
    make_keys_app: MakeApp, logs: Collector
) -> None:
    email = "leaky.person@example.org"
    se, token = await prepared(make_keys_app, email)
    # The app's logging setup drops existing handlers: attach after it is built.
    logging.getLogger().addHandler(logs)
    logging.getLogger().setLevel(logging.DEBUG)

    ok = await preview(se, token)
    bad = await preview(se, RANDOM_TOKEN)

    assert ok.status_code == 200
    assert bad.status_code == 400
    assert_none_logged(logs, email, "leaky.person", token, RANDOM_TOKEN)


async def test_preview_does_not_use_up_the_token_confirm_still_deletes(
    make_keys_app: MakeApp,
) -> None:
    se, token = await prepared(make_keys_app)

    assert (await preview(se, token)).status_code == 200
    confirm = await se.post(DELETION_CONFIRM, {"token": token})

    assert confirm.status_code == 204
    assert await count(se.factory, "api_accounts") == 0


async def test_preview_twice_gives_200_both_times_and_the_same_answer(
    make_keys_app: MakeApp,
) -> None:
    se, token = await prepared(make_keys_app)

    first = await preview(se, token)
    second = await preview(se, token)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json() == {"email_masked": "k***@example.org"}


async def test_preview_does_not_change_the_database(make_keys_app: MakeApp) -> None:
    se, token = await prepared(make_keys_app)
    before_rows = await request_rows(se.factory)
    before_dump = await dump_tables(se.factory)
    before_counts = {
        table: await count(se.factory, table)
        for table in ("api_accounts", "api_keys", "api_key_requests", "api_key_usage_daily")
    }

    await preview(se, token)
    await preview(se, token)
    await preview(se, RANDOM_TOKEN)

    assert await request_rows(se.factory) == before_rows
    assert await dump_tables(se.factory) == before_dump
    after_counts = {
        table: await count(se.factory, table)
        for table in ("api_accounts", "api_keys", "api_key_requests", "api_key_usage_daily")
    }
    assert after_counts == before_counts
    assert len(se.mailer.sent) == 1  # no new mail either


async def test_preview_does_not_extend_the_expiry_of_the_token(make_keys_app: MakeApp) -> None:
    se, token = await prepared(make_keys_app)
    async with se.factory() as session:
        # Fixed expiry, close enough to be moved if the route touched it.
        await session.execute(
            text("UPDATE api_key_requests SET expires_at = now() + interval '5 minutes'")
        )
        await session.commit()
    before = [r["expires_at"] for r in await request_rows(se.factory)]

    await preview(se, token)
    await preview(se, token)

    assert [r["expires_at"] for r in await request_rows(se.factory)] == before
    # The token still expires at the old moment: after it, the preview is invalid.
    async with se.factory() as session:
        await session.execute(
            text("UPDATE api_key_requests SET expires_at = now() - interval '1 second'")
        )
        await session.commit()
    assert_error(await preview(se, token), 400, "invalid_token")


async def test_preview_unknown_token_is_invalid_token(make_keys_app: MakeApp) -> None:
    se, _ = await prepared(make_keys_app)

    response = await preview(se, RANDOM_TOKEN)

    assert_error(response, 400, "invalid_token")
    assert "email_masked" not in response.text


async def test_preview_used_token_is_invalid_token(make_keys_app: MakeApp) -> None:
    se, token = await prepared(make_keys_app)
    assert (await se.post(DELETION_CONFIRM, {"token": token})).status_code == 204

    response = await preview(se, token)

    assert_error(response, 400, "invalid_token")


async def test_preview_expired_token_is_invalid_token(make_keys_app: MakeApp) -> None:
    se, token = await prepared(make_keys_app)
    async with se.factory() as session:
        await session.execute(
            text("UPDATE api_key_requests SET expires_at = now() - interval '1 second'")
        )
        await session.commit()

    response = await preview(se, token)

    assert_error(response, 400, "invalid_token")
    assert await count(se.factory, "api_accounts") == 1


async def test_preview_key_confirmation_token_is_invalid_token(make_keys_app: MakeApp) -> None:
    se, _ = await prepared(make_keys_app)
    key_token = await se.token_for(E, "key")

    response = await preview(se, key_token)

    assert_error(response, 400, "invalid_token")
    # The key token is untouched: it still confirms a key.
    assert (await se.post(CONFIRM, {"token": key_token})).status_code in (200, 201)


async def test_preview_token_of_a_deleted_account_is_invalid_token(
    make_keys_app: MakeApp,
) -> None:
    se = await make_signup_app(make_keys_app)
    key = await account_with_key(se.factory, E)
    token = await se.token_for(E, "delete")
    # The account goes away by its key, not through the token: the token is still unused.
    deleted = await se.client(headers={"X-Api-Key": key.value}).delete(ACCOUNT)
    assert deleted.status_code == 204, deleted.text
    assert await count(se.factory, "api_accounts") == 0

    again = await preview(se, token)

    assert_error(again, 400, "invalid_token")
    assert "email_masked" not in again.text


@pytest.mark.parametrize(
    "token",
    [
        pytest.param("A" * 42, id="42-chars"),
        pytest.param("A" * 44, id="44-chars"),
        pytest.param("", id="empty"),
        pytest.param("A" * 42 + "+", id="plus"),
        pytest.param("A" * 42 + "/", id="slash"),
        pytest.param("A" * 42 + "=", id="padding"),
        pytest.param("A" * 42 + " ", id="space"),
        pytest.param("A" * 42 + "é", id="non-ascii"),
        pytest.param(12345, id="number"),
        pytest.param(None, id="null"),
        pytest.param(["A" * 43], id="list"),
    ],
)
async def test_preview_token_that_is_not_43_base64url_characters_is_422(
    make_keys_app: MakeApp, token: Any
) -> None:
    se = await make_signup_app(make_keys_app)

    response = await preview(se, token)

    assert_error(response, 422, "validation_error")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="no-token"),
        pytest.param({"token": RANDOM_TOKEN, "extra": 1}, id="extra-field"),
        pytest.param({"token": RANDOM_TOKEN, "revoke_existing": True}, id="foreign-field"),
        pytest.param([RANDOM_TOKEN], id="body-list"),
        pytest.param(None, id="body-null"),
    ],
)
async def test_preview_malformed_body_is_422(make_keys_app: MakeApp, body: Any) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.post(DELETION_PREVIEW, body)

    assert_error(response, 422, "validation_error")


async def test_preview_without_a_json_content_type_is_415(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.client().post(DELETION_PREVIEW, content=b'{"token": "%s"}' % (b"A" * 43))

    assert_error(response, 415, "unsupported_media_type")


async def test_preview_body_over_2_kib_is_413(make_keys_app: MakeApp) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.client().post(
        DELETION_PREVIEW,
        content=b'{"token": "' + b"A" * 3000 + b'"}',
        headers={"Content-Type": "application/json"},
    )

    assert_error(response, 413, "payload_too_large")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"key_signup_enabled": False}, id="signup-off"),
        pytest.param({"key_signup_enabled": False, "smtp_host": None}, id="signup-off-no-smtp"),
        pytest.param({"api_keys_enabled": False}, id="keys-off"),
    ],
)
async def test_preview_route_does_not_exist_when_signup_is_unavailable(
    make_keys_app: MakeApp, overrides: dict[str, Any]
) -> None:
    se = await make_signup_app(make_keys_app, **overrides)

    response = await se.post(DELETION_PREVIEW, {"token": RANDOM_TOKEN})

    assert response.status_code == 404, response.text
    assert await count(se.factory, "api_key_requests") == 0


async def test_preview_gets_no_cors_allow_origin_header(make_keys_app: MakeApp) -> None:
    se, token = await prepared(make_keys_app)

    response = await se.client(headers={"Origin": "https://evil.example"}).post(
        DELETION_PREVIEW, json={"token": token}
    )

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


async def test_preview_simultaneous_requests_with_confirm_end_cleanly(
    make_keys_app: MakeApp,
) -> None:
    se, token = await prepared(make_keys_app)

    responses = await asyncio.gather(
        se.post(DELETION_PREVIEW, {"token": token}, fresh_ip()),
        se.post(DELETION_CONFIRM, {"token": token}, fresh_ip()),
    )

    assert responses[1].status_code == 204
    assert responses[0].status_code in (200, 400)
    assert await count(se.factory, "api_accounts") == 0
