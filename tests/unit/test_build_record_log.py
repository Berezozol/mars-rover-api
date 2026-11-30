"""`build_record` log messages: rejected URLs and missing required fields are named apart."""

import logging
from datetime import UTC, datetime
from typing import Any

import pytest

from app.sources.base import build_record

pytestmark = pytest.mark.unit

GOOD = "https://mars.nasa.gov/mars2020-raw-images/ok.png"


def fields(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "source_id": "x-1",
        "sol": 10,
        "camera_code": "NAVCAM_LEFT",
        "taken_at": datetime(2026, 1, 1, tzinfo=UTC),
        "sample_type": "full",
        "img_full": GOOD,
    }
    values.update(overrides)
    return values


def messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_build_record_without_sol_and_with_bad_img_full_names_both_apart(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)

    record = build_record(
        fields(sol=None, img_full="https://evil.example.test/x.png"), label="test:1"
    )

    assert record is None
    joined = " | ".join(messages(caplog))
    assert "sol" in joined and "img_full" in joined
    # The missing part names `sol` only; the rejected URL is not reported as "missing".
    assert "missing img_full" not in joined
    missing_part = joined.split("missing", 1)[1]
    assert "sol" in missing_part
    rejected_part = (
        joined.lower().split("disallowed", 1)[1] if "disallowed" in joined.lower() else ""
    )
    assert "img_full" in rejected_part


def test_build_record_with_only_bad_img_full_reports_the_url_not_a_missing_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)

    assert build_record(fields(img_full="http://mars.nasa.gov/x.png"), label="test:2") is None

    joined = " | ".join(messages(caplog))
    assert "img_full" in joined and "missing" not in joined


def test_build_record_with_only_missing_sol_reports_missing_without_url_complaint(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)

    assert build_record(fields(sol=None), label="test:3") is None

    joined = " | ".join(messages(caplog))
    assert "missing" in joined and "sol" in joined
    assert "disallowed" not in joined.lower()
