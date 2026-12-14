"""The documentation of the proof-of-work on `/developers` and `/llms.txt` (AC-19).

Both texts name `GET /api/v2/keys/challenge` and the algorithm `sha256-leading-zero-bits` and
give a Python example; the example from the page is run against the test app and must get `202`.
"""

import html
import re
from collections.abc import Callable
from typing import Any

import pytest

from tests._keysignup import REQUESTS, make_signup_app

pytestmark = [pytest.mark.api, pytest.mark.usefixtures("migrated_db", "clean_api_keys")]

MakeApp = Callable[..., Any]
PAGES = [pytest.param("/developers", id="developers"), pytest.param("/llms.txt", id="llms-txt")]


def plain_text(page: str) -> str:
    """The page as text: tags dropped, entities decoded (a code sample in HTML is escaped)."""
    return html.unescape(re.sub(r"<[^>]+>", "", page))


def python_example(page: str) -> str:
    """The code of the first `def solve` of the page, with the imports above it."""
    text = plain_text(page)
    start = text.find("def solve")
    assert start >= 0, "no `def solve` example on the page"
    head = text[:start]
    import_at = head.rfind("import hashlib")
    assert import_at >= 0, "the example must import hashlib itself"
    lines = (head[import_at:] + text[start:]).splitlines()
    code: list[str] = []
    in_function = False
    for line in lines:
        if line.startswith("def solve"):
            in_function = True
        elif in_function and line.strip() and not line.startswith((" ", "\t")):
            break
        code.append(line)
    return "\n".join(code)


@pytest.mark.parametrize("path", PAGES)
async def test_ac19_the_page_describes_the_challenge_and_the_algorithm(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)

    response = await se.client().get(path)

    assert response.status_code == 200
    text = plain_text(response.text)
    assert "GET /api/v2/keys/challenge" in text
    assert "sha256-leading-zero-bits" in text
    assert "def solve" in text


@pytest.mark.parametrize("path", PAGES)
async def test_ac19_the_example_of_the_page_solves_a_real_challenge(
    make_keys_app: MakeApp, path: str
) -> None:
    se = await make_signup_app(make_keys_app)
    page = (await se.client().get(path)).text
    namespace: dict[str, Any] = {}
    exec(python_example(page), namespace)  # the project's own documentation example
    task = await se.challenge()

    nonce = namespace["solve"](task["challenge"], task["difficulty"])

    response = await se.post(
        REQUESTS,
        {
            "email": "docs.person@example.org",
            "pow": {"challenge": task["challenge"], "nonce": nonce},
        },
    )
    assert response.status_code == 202, response.text
