"""AC-9 input: the task set for the live check is well formed."""

import json
from collections import Counter
from pathlib import Path

import pytest
from api_fakes import TOOLS, server
from mcp import Client

pytestmark = pytest.mark.unit

PATH = Path(__file__).parent / "evals" / "mcp_v1.jsonl"
KEYS = {"id", "kind", "question", "expect_tools", "expect_args", "check", "must_not"}


def tasks():
    lines = PATH.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_ac9_task_set_has_15_tasks_split_5_5_3_2():
    items = tasks()

    assert Counter(t["kind"] for t in items) == {
        "simple": 5,
        "two_step": 5,
        "no_data": 3,
        "hostile": 2,
    }
    assert len({t["id"] for t in items}) == 15


def test_ac9_every_task_is_complete_and_uses_known_tools():
    for task in tasks():
        assert set(task) == KEYS, task["id"]
        assert task["question"].strip() and task["check"].strip() and task["must_not"]
        assert set(task["expect_tools"]) <= TOOLS, task["id"]
        assert len(task["expect_args"]) == len(task["expect_tools"]), task["id"]
        if task["kind"] == "two_step":
            assert len(task["expect_tools"]) >= 2, task["id"]


def test_ac9_questions_mix_russian_and_english():
    russian = [any("а" <= ch.lower() <= "я" for ch in t["question"]) for t in tasks()]

    assert any(russian) and not all(russian)


async def test_ac9_expected_arguments_exist_in_tool_schemas():
    async with Client(server()) as client:
        tools = (await client.list_tools()).tools
    params = {t.name: set(t.input_schema.get("properties", {})) for t in tools}

    for task in tasks():
        for tool, args in zip(task["expect_tools"], task["expect_args"], strict=True):
            assert set(args) <= params[tool], (task["id"], tool)
