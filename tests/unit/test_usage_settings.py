"""AC-25 (stage 23 part B): defaults of the usage statistics settings (spec section 7)."""

import pytest

from app.core.config import Settings

pytestmark = pytest.mark.unit


def test_ac25_usage_stats_are_on_by_default() -> None:
    assert Settings.model_fields["usage_stats_enabled"].default is True


def test_ac25_flush_interval_defaults_to_60_seconds() -> None:
    assert Settings.model_fields["usage_flush_seconds"].default == 60


@pytest.mark.parametrize(
    ("env", "expected"), [("false", False), ("0", False), ("true", True)], ids=str
)
def test_ac25_usage_stats_enabled_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch, env: str, expected: bool
) -> None:
    monkeypatch.setenv("USAGE_STATS_ENABLED", env)

    assert Settings().usage_stats_enabled is expected
