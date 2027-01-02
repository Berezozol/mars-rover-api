"""AC-4, AC-12: bad input is refused before any request, with allowed values in the message."""

import pytest
from api_fakes import TOOLS, call, text_of

pytestmark = pytest.mark.unit


async def refused(no_api, tool, args, *mentions):
    result = await call(tool, args)

    text = text_of(result)
    assert result.is_error, text
    for mention in mentions:
        assert mention.lower() in text.lower(), text
    assert "Traceback" not in text
    assert len(no_api.calls) == 0


@pytest.mark.parametrize(
    ("tool", "args", "mentions"),
    [
        ("search_photos", {"sol": 1, "earth_date": "2015-05-30"}, ["sol", "date"]),
        ("search_photos", {"sol": 1, "date_min": "2015-05-30"}, ["sol", "date"]),
        ("search_photos", {"sol_max": 5, "date_max": "2015-05-30"}, ["sol", "date"]),
        ("search_photos", {"sol": 1, "sol_min": 1}, ["sol_min"]),
        ("search_photos", {"earth_date": "2015-05-30", "date_max": "2015-06-01"}, ["date"]),
        ("photo_stats", {"sol_min": 1, "date_min": "2015-05-30"}, ["sol", "date"]),
    ],
    ids=["sol-date", "sol-datemin", "solmax-datemax", "sol-solmin", "date-datemax", "stats"],
)
async def test_ac4_conflicting_sol_and_date_is_refused(no_api, tool, args, mentions):
    await refused(no_api, tool, args, *mentions)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("list_rovers", {"rover": "sojourner"}),
        ("search_photos", {"rovers": ["sojourner"]}),
        ("search_photos", {"rovers": ["curiosity", "../admin"]}),
        ("sol_report", {"rover": "sojourner", "sol": 1}),
        ("sol_report", {"rover": "../admin", "sol": 1}),
        ("photo_stats", {"rovers": ["sojourner"]}),
    ],
    ids=["list", "search", "traversal-list", "report", "traversal", "stats"],
)
async def test_ac4_unknown_rover_lists_known_rovers(no_api, tool, args):
    await refused(no_api, tool, args, "curiosity", "perseverance")


@pytest.mark.parametrize("tool", ["search_photos", "photo_stats"])
async def test_ac4_unknown_camera_group_lists_groups(no_api, tool):
    await refused(no_api, tool, {"cameras": ["zoomcam"]}, "navcam", "mastcam")


@pytest.mark.parametrize("tool", ["search_photos", "photo_stats"])
async def test_ac4_group_absent_on_chosen_rover_is_refused(no_api, tool):
    await refused(no_api, tool, {"rovers": ["curiosity"], "cameras": ["pancam"]}, "pancam")


@pytest.mark.parametrize("tool", ["search_photos", "photo_stats"])
async def test_ac4_more_than_ten_camera_codes_is_refused(no_api, tool):
    await refused(no_api, tool, {"cameras": ["front_hazcam", "rear_hazcam"]}, "10")


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("search_photos", {"sol": -1}),
        ("search_photos", {"earth_date": "2023-02-30"}),
        ("search_photos", {"earth_date": "yesterday"}),
        ("search_photos", {"sol_min": 10, "sol_max": 1}),
        ("search_photos", {"sort": "random"}),
        ("search_photos", {"page": 0}),
        ("sol_report", {"rover": "curiosity", "sol": -1}),
        ("sol_report", {"rover": "curiosity"}),
        ("get_photo", {"photo_id": "../admin/usage"}),
        ("photo_stats", {"group_by": "sol"}),
    ],
    ids=[
        "negative-sol",
        "impossible-date",
        "word-date",
        "inverted-range",
        "sort",
        "page",
        "report-negative",
        "report-no-sol",
        "photo-path",
        "group-by",
    ],
)
async def test_ac4_invalid_value_is_refused_without_request(no_api, tool, args):
    await refused(no_api, tool, args)


VALID = {
    "list_rovers": ({}, "rover"),
    "search_photos": ({"sol": 1}, "earth_date"),
    "get_photo": ({"photo_id": 1}, "photo_id"),
    "sol_report": ({"rover": "curiosity", "sol": 1}, "sol"),
    "photo_stats": ({}, "group_by"),
}


@pytest.mark.parametrize("tool", sorted(TOOLS))
async def test_ac12_unknown_parameter_is_named_and_allowed_ones_listed(no_api, tool):
    args, allowed = VALID[tool]

    await refused(no_api, tool, args | {"bogus_param": 1}, "bogus_param", allowed)


async def test_ac12_date_instead_of_earth_date_is_refused(no_api):
    await refused(no_api, "search_photos", {"date": "2015-05-30"}, "date", "earth_date")


@pytest.mark.parametrize("tool", sorted(TOOLS))
@pytest.mark.parametrize("name", ["url", "base_url"])
async def test_ac8_tool_does_not_accept_address_parameter(no_api, tool, name):
    args, _ = VALID[tool]

    await refused(no_api, tool, args | {name: "https://evil.example"}, name)
