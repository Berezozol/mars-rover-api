"""AC-17, AC-4, AC-5, AC-6: `resolve_head` against the examples shared with the interface.

`tests/fixtures/seo/cases.json` is read by the frontend tests too. Each case compares only the
keys present in its `expect` (the contract leaves the texts of a missing object open).
`facts` is a flat object keyed by the placeholder names of section 6, with raw values.
"""

from pathlib import Path
from typing import Any

import pytest

from tests._seo import BASE, CASES, NOINDEX, ROVERS, SEO

pytestmark = pytest.mark.unit


def resolve(path: str, query: str, facts: dict[str, Any]) -> Any:
    from app.api.page_head import resolve_head  # lazy: a missing module fails, not collection

    return resolve_head(SEO, path, query, dict(facts), BASE)


def plain_links(links: Any) -> list[tuple[str, str]]:
    return [
        (item["href"], item["text"]) if isinstance(item, dict) else (item.href, item.text)
        for item in links
    ]


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["name"] for c in CASES["cases"]])
def test_resolve_head_shared_example_matches_expected(case: dict[str, Any]) -> None:
    """AC-17 (rules of AC-4, AC-5, AC-6): the shared examples resolve to the expected head."""
    head = resolve(case["path"], case["query"], case["facts"])

    actual = {key: getattr(head, key) for key in case["expect"]}
    if actual.get("lead") is not None:
        actual["lead"] = list(actual["lead"]) or None
    assert actual == case["expect"]


def test_resolve_head_links_substitute_the_rover_in_href() -> None:
    """AC-1 / AC-17: links of a rover page point at that rover."""
    head = resolve("/rovers/Spirit", "", {"rover": "spirit", "rover_name": "Spirit"})

    assert plain_links(head.links) == [
        ("/rovers/spirit/timeline", "Timeline"),
        ("/rovers/spirit/map", "Route map"),
        ("/", "Home"),
    ]


@pytest.mark.parametrize(
    "case",
    [c for c in CASES["cases"] if c["expect"].get("robots") == NOINDEX],
    ids=lambda c: c["name"],
)
def test_resolve_head_noindex_page_has_no_canonical(case: dict[str, Any]) -> None:
    """AC-5 / AC-6: a noindex page never carries a canonical address."""
    head = resolve(case["path"], case["query"], case["facts"])

    assert (head.robots, head.canonical) == (NOINDEX, None)


REAL_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_SAMPLE_PARAMS = {"{sol}": "100", "{photo_id}": "1", "{data_set}": "samples"}
_SAMPLE_FACTS = {
    "photos": 1234,
    "photos_total": 1_728_301,
    "max_sol": 2000,
    "landing_date": "2012-08-06",
    "earth_date": "2020-01-01",
    "camera_name": "Mast Camera",
    "photo_title": "A photo",
    "credit": "NASA/JPL-Caltech",
    "sol": 100,
    "photo_id": 1,
}


@pytest.mark.skipif(not (REAL_DIST / "seo.json").is_file(), reason="frontend/dist is not built")
def test_resolve_head_real_build_seo_json_resolves_every_template() -> None:
    """The seo.json of the real build passes `load_seo` and fills every page it describes."""
    from app.api.page_head import load_seo, resolve_head

    seo, cacheable, error = load_seo(REAL_DIST)
    assert (error, cacheable) == (None, True)
    assert seo is not None

    pages: dict[str, dict[str, Any]] = seo["pages"]  # type: ignore[assignment]
    for key, page in pages.items():
        template = key.removesuffix("?sol")
        query = "sol=100" if key.endswith("?sol") else ""
        slugs = ROVERS if "{rover}" in template else ("curiosity",)
        for slug in slugs:
            path = template.replace("{rover}", slug)
            for placeholder, value in _SAMPLE_PARAMS.items():
                path = path.replace(placeholder, value)
            facts = {**_SAMPLE_FACTS, "rover": slug, "rover_name": slug.title()}

            head = resolve_head(seo, path, query, facts, BASE)

            where = (key, path)
            assert head.title and head.h1, where
            texts = [head.title, head.h1, head.description or "", *head.lead]
            texts += [item for link in head.links for item in link.values()]
            assert not [t for t in texts if "{" in t], where
            outside = "{rover}" in template and slug not in page.get("rovers", ROVERS)
            if outside or page.get("index", True) is False:
                assert (head.robots, head.canonical) == (NOINDEX, None), where
                if outside:
                    assert head.lead == [], where
            else:
                assert head.robots is None, where
                assert head.canonical == BASE + path + (f"?{query}" if query else ""), where
                assert head.description, where
